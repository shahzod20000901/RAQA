"""YOLO modellari registry: yuklash, keshlash va per-camera inference."""

from __future__ import annotations

import gc
import json
import os
import threading
import time
import uuid
from typing import Any, Optional

import numpy as np
import torch
from ultralytics import YOLO

from config import (
    BASE_DIR,
    DEFAULT_CONF,
    DEVICE,
    INFER_IMGSZ,
    MAX_WEBHOOKS_PER_MODEL,
    MODEL_DIR,
    MODELS_FILE,
    TILE_NMS_IOU,
    TILE_OVERLAP,
    UPLOAD_MODEL_DIR,
    WEBHOOK_COOLDOWN,
    WEBHOOK_TIMEOUT,
    load_json,
    norm_class,
    rules_for_classes,
    safe_filename,
    save_json,
)

if torch.cuda.is_available():
    DETECT_DEVICE = "cuda"
    GPU_NAME = torch.cuda.get_device_name(0)
    torch.backends.cudnn.benchmark = True
else:
    DETECT_DEVICE = "cpu"
    GPU_NAME = "CPU"


BUILTIN_MODELS = [
    {
        "id": "fire_smoke",
        "name": "Yong'in va tutun",
        "file": "best.pt",
        "classes": ["fire", "other", "smoke"],
        "default_classes": ["fire", "smoke"],
        "description": "Olov va tutunni aniqlash modeli.",
    },
    {
        "id": "kaska",
        "name": "Kaska nazorati",
        "file": "kaska.pt",
        "classes": ["Kaskasiz", "kaska", "person"],
        "default_classes": ["Kaskasiz", "kaska", "person"],
        "description": "Kaska taqilgan / kaskasiz holat va odamni aniqlash.",
    },
    {
        "id": "person",
        "name": "Odam sanash",
        "file": "person.pt",
        "classes": ["person"],
        "default_classes": ["person"],
        "description": "Odamlarni aniqlash va ularning sonini hisoblash.",
    },
]


WEBHOOK_RULES = ("fire", "smoke", "no_helmet", "person_count")
_RULE_NAME_RE = None


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on", "ha", "yoqilgan"}


def _as_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(minimum, min(maximum, number))


def _valid_rule_name(rule: str) -> bool:
    if rule in WEBHOOK_RULES:
        return True
    if not rule or len(rule) > 64:
        return False
    return all(ch.isalnum() or ch == "_" for ch in rule)


def _clean_rules(value: Any, strict: bool = False, allowed: Optional[list[str]] = None) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple, set)):
        if strict:
            raise ValueError("Webhook rules ro'yxat bo'lishi kerak")
        return []
    allowed_set = {norm_class(item) for item in (allowed or [])}
    rules: list[str] = []
    for raw in value:
        rule = norm_class(raw)
        if not _valid_rule_name(rule) or rule in rules:
            continue
        if allowed_set and rule not in allowed_set:
            continue
        rules.append(rule)
    return rules


def _clean_webhooks(
    webhooks: Any, strict: bool = False, allowed_rules: Optional[list[str]] = None
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if webhooks is None:
        return result
    if not isinstance(webhooks, list):
        if strict:
            raise ValueError("webhooks ro'yxat bo'lishi kerak")
        return result
    used_ids: set[str] = set()
    for item in webhooks[:MAX_WEBHOOKS_PER_MODEL]:
        if not isinstance(item, dict):
            if strict:
                raise ValueError("Har bir webhook obyekt bo'lishi kerak")
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            if strict:
                raise ValueError("Webhook URL kiritilmagan")
            continue
        if not url.lower().startswith(("http://", "https://")):
            if strict:
                raise ValueError("Webhook URL http:// yoki https:// bilan boshlanishi kerak")
            continue
        base_url = str(item.get("base_url") or "").strip().rstrip("/")
        if base_url and not base_url.lower().startswith(("http://", "https://")):
            if strict:
                raise ValueError("Webhook base_url http:// yoki https:// bilan boshlanishi kerak")
            base_url = ""
        method = str(item.get("method") or "POST").upper()
        if method not in {"GET", "POST", "PUT", "PATCH"}:
            method = "POST"
        fields = item.get("fields")
        if fields is None:
            fields = {}
        if not isinstance(fields, dict):
            if strict:
                raise ValueError("Webhook fields JSON obyekt bo'lishi kerak")
            fields = {}
        headers = item.get("headers")
        if headers is None:
            headers = {}
        if not isinstance(headers, dict):
            if strict:
                raise ValueError("Webhook headers JSON obyekt bo'lishi kerak")
            headers = {}
        try:
            fields_size = len(json.dumps(fields, ensure_ascii=False))
            headers_size = len(json.dumps(headers, ensure_ascii=False))
        except (TypeError, ValueError):
            if strict:
                raise ValueError("Webhook fields/headers JSON bo'lishi kerak")
            fields, headers = {}, {}
            fields_size = headers_size = 0
        if fields_size > 65536:
            if strict:
                raise ValueError("Webhook fields juda katta")
            fields = {}
        if headers_size > 65536:
            if strict:
                raise ValueError("Webhook headers juda katta")
            headers = {}
        webhook_id = str(item.get("id") or "").strip() or f"wh_{uuid.uuid4().hex[:8]}"
        while webhook_id in used_ids:
            webhook_id = f"wh_{uuid.uuid4().hex[:8]}"
        used_ids.add(webhook_id)
        raw_status = item.get("status", 1)
        if isinstance(raw_status, bool):
            status: Any = int(raw_status)
        elif isinstance(raw_status, str):
            status = raw_status.strip() or 1
        else:
            try:
                status = int(_as_float(raw_status, 1, -1000, 100000))
            except Exception:
                status = 1
        result.append(
            {
                "id": webhook_id,
                "name": str(item.get("name") or "").strip(),
                "url": url,
                "method": method,
                "enabled": _as_bool(item.get("enabled"), True),
                "base_url": base_url,
                "message": str(item.get("message") or "").strip(),
                "status": status,
                "status_fire": (str(item.get("status_fire") or "").strip() or "olov")[:64],
                "status_crowd": (str(item.get("status_crowd") or "").strip() or "olomon")[:64],
                "timeout": _as_float(item.get("timeout"), WEBHOOK_TIMEOUT, 0.5, 120.0),
                "cooldown": _as_float(item.get("cooldown"), WEBHOOK_COOLDOWN, 0.0, 86400.0),
                "verify_ssl": _as_bool(item.get("verify_ssl"), False),
                "rules": _clean_rules(item.get("rules"), strict, allowed_rules),
                "fields": {str(k): v for k, v in fields.items()},
                "headers": {str(k): str(v) for k, v in headers.items()},
            }
        )
    return result


# ---------------------------------------------------------------------------
# Uzoq (kichik) obyektlar: kadrni bo'laklab (tiled) inference
# ---------------------------------------------------------------------------

class _SingleBox:
    """Bitta detection — ultralytics Box bilan bir xil minimal interfeys."""

    __slots__ = ("xyxy", "cls", "conf")

    def __init__(self, xyxy: torch.Tensor, cls: torch.Tensor, conf: torch.Tensor):
        self.xyxy = xyxy.reshape(1, 4)
        self.cls = cls.reshape(1)
        self.conf = conf.reshape(1)


class _MergedBoxes:
    """Bir nechta inference natijasidan birlashtirilgan boxlar."""

    def __init__(self, data: torch.Tensor):
        self._data = data

    def __len__(self) -> int:
        return int(self._data.shape[0])

    def __iter__(self):
        for row in self._data:
            yield _SingleBox(row[:4], row[5], row[4])


class _MergedResult:
    def __init__(self, data: torch.Tensor):
        self.boxes = _MergedBoxes(data)


def _nms(boxes: torch.Tensor, scores: torch.Tensor, iou_thres: float) -> torch.Tensor:
    """Oddiy greedy NMS (torchvision'ga bog'liq bo'lmaslik uchun)."""
    if boxes.numel() == 0:
        return torch.empty((0,), dtype=torch.long, device=boxes.device)
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = (x2 - x1).clamp(min=0) * (y2 - y1).clamp(min=0)
    order = scores.argsort(descending=True)
    keep: list[torch.Tensor] = []
    while order.numel() > 0:
        index = order[0]
        keep.append(index)
        if order.numel() == 1:
            break
        rest = order[1:]
        xx1 = torch.maximum(x1[index], x1[rest])
        yy1 = torch.maximum(y1[index], y1[rest])
        xx2 = torch.minimum(x2[index], x2[rest])
        yy2 = torch.minimum(y2[index], y2[rest])
        inter = (xx2 - xx1).clamp(min=0) * (yy2 - yy1).clamp(min=0)
        union = areas[index] + areas[rest] - inter
        iou = inter / union.clamp(min=1e-6)
        order = rest[iou <= iou_thres]
    return torch.stack(keep)


def tile_crops(frame: np.ndarray, grid: int) -> list[tuple[np.ndarray, tuple[int, int]]]:
    """Kadrni ustma-ust tushuvchi `grid x grid` bo'laklarga bo'ladi."""
    h, w = frame.shape[:2]
    tile_w = min(w, max(1, int(round(w / grid * (1.0 + TILE_OVERLAP)))))
    tile_h = min(h, max(1, int(round(h / grid * (1.0 + TILE_OVERLAP)))))
    span_x = max(w - tile_w, 0)
    span_y = max(h - tile_h, 0)
    crops: list[tuple[np.ndarray, tuple[int, int]]] = []
    for row in range(grid):
        y = int(round(span_y * row / max(grid - 1, 1)))
        for col in range(grid):
            x = int(round(span_x * col / max(grid - 1, 1)))
            crops.append((np.ascontiguousarray(frame[y:y + tile_h, x:x + tile_w]), (x, y)))
    return crops


class ModelRunner:
    def __init__(self, meta: dict[str, Any]):
        self.meta = meta
        self.id = meta["id"]
        self.name = meta.get("name") or self.id
        self.path = _resolve_path(meta.get("path", ""))
        self.selected_classes = list(meta.get("classes") or [])
        self.lock = threading.Lock()
        self._model: Optional[YOLO] = None
        self._names: dict[int, str] = {}
        self._by_norm: dict[str, int] = {}

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def _ensure(self):
        if self._model is not None:
            return
        if not self.path or not os.path.exists(self.path):
            raise FileNotFoundError(f"Model fayli topilmadi: {self.path}")
        print(f"[model] yuklanmoqda: {self.name} ({self.path}) -> {DETECT_DEVICE.upper()}")
        model = YOLO(self.path)
        model.to(DETECT_DEVICE)
        names = {int(k): str(v) for k, v in model.names.items()}
        self._names = names
        self._by_norm = {norm_class(v): k for k, v in names.items()}
        if not self.selected_classes:
            self.selected_classes = list(names.values())
        self._model = model
        print(f"[model] tayyor: {self.name} | classlar: {self.selected_classes}")

    @property
    def names(self) -> dict[int, str]:
        return self._names

    def name_for_id(self, class_id: int) -> str:
        return self._names.get(int(class_id), str(class_id))

    def class_ids(self, selected: list[str] | None) -> list[int]:
        self._ensure()
        wanted = selected if selected else self.selected_classes
        ids = []
        for name in wanted:
            idx = self._by_norm.get(norm_class(name))
            if idx is not None and idx not in ids:
                ids.append(idx)
        if not ids:
            for name in self.selected_classes:
                idx = self._by_norm.get(norm_class(name))
                if idx is not None:
                    ids.append(idx)
        return ids

    def predict(
        self,
        frame,
        conf: float,
        selected_classes: list[str] | None,
        imgsz: int | None = None,
        tiling: int = 0,
    ):
        """Inference.

        `tiling` >= 2 bo'lsa kadr `tiling x tiling` bo'laklarga bo'linadi va
        butun kadr bilan birga bitta batch'da tahlil qilinadi — uzoqdagi kichik
        obyektlar ham topiladi. Natijalar NMS bilan birlashtiriladi.
        """
        self._ensure()
        ids = self.class_ids(selected_classes)
        if not ids:
            return None
        size = int(imgsz or INFER_IMGSZ)
        grid = int(tiling or 0)
        with self.lock:
            with torch.inference_mode():
                if grid < 2:
                    results = self._model.predict(
                        frame,
                        conf=conf,
                        classes=ids,
                        verbose=False,
                        device=DETECT_DEVICE,
                        imgsz=size,
                    )
                    return results[0] if results else None

                crops = tile_crops(frame, grid)
                images = [frame] + [crop for crop, _ in crops]
                results = self._model.predict(
                    images,
                    conf=conf,
                    classes=ids,
                    verbose=False,
                    device=DETECT_DEVICE,
                    imgsz=size,
                    batch=len(images),
                )
                return self._merge_results(results or [], crops)

    def _merge_results(self, results, crops) -> _MergedResult:
        parts: list[torch.Tensor] = []
        for index, result in enumerate(results):
            boxes = getattr(result, "boxes", None)
            if boxes is None or len(boxes) == 0:
                continue
            xyxy = boxes.xyxy.detach().float()
            if index > 0:
                ox, oy = crops[index - 1][1]
                shift = torch.tensor(
                    [ox, oy, ox, oy], dtype=xyxy.dtype, device=xyxy.device
                )
                xyxy = xyxy + shift
            cls = boxes.cls.detach().float().reshape(-1, 1)
            score = boxes.conf.detach().float().reshape(-1, 1)
            parts.append(torch.cat([xyxy, score, cls], dim=1))

        if not parts:
            return _MergedResult(torch.zeros((0, 6)))
        data = torch.cat(parts, dim=0)

        keep: list[torch.Tensor] = []
        for cls_id in data[:, 5].unique():
            subset = torch.nonzero(data[:, 5] == cls_id, as_tuple=False).flatten()
            kept = _nms(data[subset, :4], data[subset, 4], TILE_NMS_IOU)
            keep.append(subset[kept])
        data = data[torch.cat(keep)]
        order = data[:, 4].argsort(descending=True)
        return _MergedResult(data[order])


_registry_lock = threading.RLock()


class ModelRegistry:
    def __init__(self, path: str):
        self.path = path
        self.models: dict[str, dict[str, Any]] = {}
        self.runners: dict[str, ModelRunner] = {}
        self._load()

    def _builtin_entry(self, spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": spec["id"],
            "name": spec["name"],
            "path": os.path.join("models", spec["file"]),
            "classes": list(spec["classes"]),
            "default_classes": list(spec["default_classes"]),
            "description": spec.get("description", ""),
            "builtin": True,
            "created_at": 0,
            "webhooks": [],
        }

    def _load(self):
        data = load_json(self.path, None)
        entries: list[dict[str, Any]] = []
        if isinstance(data, list):
            entries = [e for e in data if isinstance(e, dict) and e.get("id")]
        elif isinstance(data, dict) and isinstance(data.get("models"), list):
            entries = [e for e in data["models"] if isinstance(e, dict) and e.get("id")]

        for entry in entries:
            entry["id"] = str(entry["id"])
            entry["name"] = str(entry.get("name") or entry["id"])
            entry["path"] = str(entry.get("path") or "")
            entry["classes"] = [str(c) for c in (entry.get("classes") or [])]
            entry["default_classes"] = [
                str(c) for c in (entry.get("default_classes") or entry["classes"])
            ]
            entry["builtin"] = bool(entry.get("builtin"))
            entry["webhooks"] = _clean_webhooks(entry.get("webhooks"))
            self.models[entry["id"]] = entry

        # Built-in modellarni doim mavjud qilish
        changed = False
        for spec in BUILTIN_MODELS:
            model_path = os.path.join(MODEL_DIR, spec["file"])
            if not os.path.exists(model_path):
                continue
            if spec["id"] not in self.models:
                self.models[spec["id"]] = self._builtin_entry(spec)
                changed = True
            else:
                # Eski yozuvda classlar bo'lmasa, to'ldiramiz
                entry = self.models[spec["id"]]
                if not entry.get("classes"):
                    entry["classes"] = list(spec["classes"])
                    entry["default_classes"] = list(spec["default_classes"])
                    changed = True
                if "webhooks" not in entry:
                    entry["webhooks"] = []
                    changed = True
                entry["builtin"] = True
        if changed or not isinstance(data, list):
            self._save()

    def _save(self):
        save_json(self.path, list(self.models.values()), mode=0o600)

    def public_list(self) -> list[dict[str, Any]]:
        with _registry_lock:
            return [
                {
                    "id": m["id"],
                    "name": m["name"],
                    "classes": m["classes"],
                    "default_classes": m.get("default_classes") or m["classes"],
                    "description": m.get("description", ""),
                    "builtin": bool(m.get("builtin")),
                    "webhooks": m.get("webhooks") or [],
                    "alert_rules": rules_for_classes(m.get("classes") or []),
                    "exists": os.path.exists(_resolve_path(m.get("path", ""))),
                    "loaded": m["id"] in self.runners and self.runners[m["id"]].loaded,
                }
                for m in self.models.values()
            ]

    def get(self, model_id: str) -> ModelRunner:
        with _registry_lock:
            if model_id not in self.models:
                raise KeyError(f"Model topilmadi: {model_id}")
            runner = self.runners.get(model_id)
            if runner is None:
                runner = ModelRunner(self.models[model_id])
                self.runners[model_id] = runner
            return runner

    def meta(self, model_id: str) -> dict[str, Any]:
        with _registry_lock:
            if model_id not in self.models:
                raise KeyError(f"Model topilmadi: {model_id}")
            return dict(self.models[model_id])

    def set_webhooks(self, model_id: str, webhooks: list[dict[str, Any]]) -> dict[str, Any]:
        with _registry_lock:
            if model_id not in self.models:
                raise KeyError(f"Model topilmadi: {model_id}")
            allowed = rules_for_classes(self.models[model_id].get("classes") or [])
            cleaned = _clean_webhooks(webhooks, strict=True, allowed_rules=allowed)
            self.models[model_id]["webhooks"] = cleaned
            self._save()
            return dict(self.models[model_id])

    def default_model_id(self) -> str:
        for model_id in ("fire_smoke", "kaska", "person"):
            if model_id in self.models:
                return model_id
        if self.models:
            return next(iter(self.models))
        raise RuntimeError("Hech qanday model topilmadi")

    def exists(self, model_id: str) -> bool:
        return model_id in self.models

    def used_model_ids(self) -> set[str]:
        return set(self.models)

    def add_uploaded(self, filename: str, data: bytes, name: str, description: str = "") -> dict[str, Any]:
        original = safe_filename(filename, "model.pt")
        ext = os.path.splitext(original)[1].lower()
        if ext not in {".pt", ".onnx"}:
            raise ValueError("Faqat .pt yoki .onnx model fayli qabul qilinadi")
        if len(data) < 1024:
            raise ValueError("Model fayli juda kichik yoki bo'sh")

        model_id = f"model_{uuid.uuid4().hex[:8]}"
        target = os.path.join(UPLOAD_MODEL_DIR, f"{model_id}_{original}")
        os.makedirs(UPLOAD_MODEL_DIR, exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(data)

        try:
            names = self._inspect(target)
        except Exception as exc:
            try:
                os.unlink(target)
            except OSError:
                pass
            raise ValueError(f"Modelni o'qib bo'lmadi: {exc}")

        rel_path = os.path.relpath(target, BASE_DIR)
        entry = {
            "id": model_id,
            "name": name.strip() or original,
            "path": rel_path,
            "classes": names,
            "default_classes": names,
            "description": description.strip(),
            "builtin": False,
            "created_at": time.time(),
            "webhooks": [],
        }
        with _registry_lock:
            self.models[model_id] = entry
            self._save()
        return entry

    def _inspect(self, path: str) -> list[str]:
        model = YOLO(path)
        names = [str(v) for v in model.names.values()]
        del model
        gc.collect()
        return names

    def delete(self, model_id: str) -> bool:
        with _registry_lock:
            entry = self.models.get(model_id)
            if not entry:
                return False
            if entry.get("builtin"):
                raise ValueError("Built-in modelni o'chirib bo'lmaydi")
            self.models.pop(model_id, None)
            self.runners.pop(model_id, None)
            self._save()
        path = _resolve_path(entry.get("path", ""))
        if path.startswith(UPLOAD_MODEL_DIR) and os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass
        return True


def _resolve_path(path: str) -> str:
    if not path:
        return ""
    return path if os.path.isabs(path) else os.path.join(BASE_DIR, path)


MODELS = ModelRegistry(MODELS_FILE)

"""Kameralar: uzluksiz capture thread va alohida inference thread.

Capture thread har doim eng yangi kadrni o'qiydi, inference thread esa faqat
oxirgi kadrni oladi. Inference sekinlashsa eski kadrlar tashlab yuboriladi —
shu bilan kechikish, qotish va uxlab qolish holatlari oldini olinadi.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import threading
import time
import uuid
from typing import Any, Callable, Optional

import cv2
import numpy as np

from alerts import ALERTS
from config import (
    CAMERAS_FILE,
    DEFAULT_CONF,
    EVENT_VIDEO_DURATION,
    EVENT_VIDEO_FPS,
    INFER_IMGSZ,
    JPEG_QUALITY,
    STREAM_WIDTH,
    STREAM_WIDTH_FAR,
    VIDEO_DIR,
    build_hikvision_source,
    class_color,
    class_label,
    load_json,
    mask_source,
    norm_class,
    normalize_source,
    save_json,
    source_details,
    source_label,
)

try:
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
except Exception:
    pass

from model_registry import MODELS, ModelRunner

MAX_FAILED_READS = 3
STALL_SECONDS = 6.0
CAP_OPEN_TIMEOUT_MS = 5000
CAP_READ_TIMEOUT_MS = 5000
_UNSET = object()


def find_ffmpeg() -> Optional[str]:
    """ffmpeg yo'lini topadi: PATH, FFMPEG_BIN, imageio va lokal bundlelar."""
    candidates = [
        os.environ.get("FFMPEG_BIN"),
        shutil.which("ffmpeg"),
        "/usr/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        os.path.expanduser("~/.local/bin/ffmpeg"),
        os.path.expanduser("~/bin/ffmpeg"),
    ]
    try:
        import imageio_ffmpeg  # type: ignore

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    candidates.extend(
        glob.glob(os.path.expanduser("~/.hermes/tools/ffmpeg-*/bin/ffmpeg"))
    )
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def record_format() -> tuple[str, str, bool]:
    """Brauzerlarda ochiladigan video formati.

    ffmpeg bo'lsa mp4v yozib, keyin H.264 (mp4) ga o'giramiz. Aks holda
    to'g'ridan-to'g'ri VP8 (webm) yozamiz — u zamonaviy brauzerlarda ochiladi.
    """
    if find_ffmpeg():
        return "mp4", "mp4v", True
    return "webm", "VP80", False


def clean_imgsz(value) -> int:
    """Inference o'lchamini 32 ga karrali qilib, xavfsiz oraliqqa keltiradi."""
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return INFER_IMGSZ
    number = max(320, min(1600, number))
    return max(320, int(round(number / 32.0) * 32))


def clean_tiling(value) -> int:
    """Tiled inference grid'ini normallashtiradi: 0 (off), 2 yoki 3."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return 2 if value else 0
    if isinstance(value, (int, float)):
        grid = int(value)
        return grid if grid in (2, 3) else 0
    text = str(value).strip().lower().replace("×", "x")
    if text in {"2", "2x2", "2x", "on", "ha", "true", "auto", "uzoq"}:
        return 2
    if text in {"3", "3x3", "3x", "juda_uzoq", "max"}:
        return 3
    if text.startswith("3"):
        return 3
    if text.startswith("2"):
        return 2
    return 0


FFMPEG_RTSP_OPTIONS = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;300000"
_FFMPEG_ENV_LOCK = threading.Lock()


def _set_ffmpeg_options(options: Optional[str]):
    """OPENCV_FFMPEG_CAPTURE_OPTIONS faqat RTSP oqimlar uchun qo'llanadi.

    nobuffer/low_delay flaglari oddiy fayllarni o'qishni butunlay buzadi,
    shuning uchun fayl/webcam ochilishidan oldin muhit o'zgaruvchisi olib
    tashlanadi.
    """
    if options:
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = options
    else:
        os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)


# ---------------------------------------------------------------------------
# Placeholder kadr
# ---------------------------------------------------------------------------

_PLACEHOLDER_CACHE: dict[str, bytes] = {}
_PLACEHOLDER_LOCK = threading.Lock()


def placeholder_jpeg(title: str, message: str) -> bytes:
    key = f"{title}|{message}"
    with _PLACEHOLDER_LOCK:
        cached = _PLACEHOLDER_CACHE.get(key)
    if cached:
        return cached

    img = np.full((720, 1280, 3), 13, dtype=np.uint8)
    cv2.rectangle(img, (0, 0), (1279, 719), (36, 38, 46), 2)
    cv2.circle(img, (72, 330), 16, (0, 160, 255), -1, cv2.LINE_AA)
    cv2.putText(img, title[:52], (108, 342), cv2.FONT_HERSHEY_SIMPLEX, 1.1,
                (235, 235, 240), 3, cv2.LINE_AA)
    cv2.putText(img, message[:86], (108, 405), cv2.FONT_HERSHEY_SIMPLEX, 0.72,
                (150, 168, 196), 2, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
    data = buf.tobytes() if ok else b""
    with _PLACEHOLDER_LOCK:
        if len(_PLACEHOLDER_CACHE) > 64:
            _PLACEHOLDER_CACHE.clear()
        _PLACEHOLDER_CACHE[key] = data
    return data


# ---------------------------------------------------------------------------
# Camera worker
# ---------------------------------------------------------------------------

class CameraWorker:
    def __init__(
        self,
        cam_id: str,
        name: str,
        source: str,
        conf: float = DEFAULT_CONF,
        model_id: Optional[str] = None,
        classes: Optional[list[str]] = None,
        created_at: Optional[float] = None,
        imgsz: Optional[int] = None,
        tiling: Optional[int] = None,
        group_id: Optional[str] = None,
    ):
        self.id = cam_id
        self.source = source
        self.created_at = created_at or time.time()
        self.group_id: Optional[str] = str(group_id).strip() if group_id else None

        self._cfg_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._frame_lock = threading.Lock()

        self.name = name or f"Kamera {cam_id}"
        self.conf = float(conf)
        self.model_id = model_id or MODELS.default_model_id()
        self.classes = list(classes or MODELS.meta(self.model_id)["default_classes"])
        self.imgsz = clean_imgsz(imgsz if imgsz is not None else INFER_IMGSZ)
        self.tiling = clean_tiling(tiling)

        self.status = "connecting"
        self.message = "Kamera ochilmoqda..."
        self.fps = 0.0
        self.infer_fps = 0.0
        self.infer_ms = 0.0
        self.frame_width = 0
        self.frame_height = 0
        self.detections: list[dict[str, Any]] = []
        self.counts: dict[str, int] = {}
        self.max_conf = 0.0
        self.last_frame_at = 0.0
        self.last_infer_at = 0.0

        self._latest_frame: Optional[np.ndarray] = None
        self._frame_seq = 0
        self._frame_event = threading.Event()
        self._latest_jpeg: Optional[bytes] = None
        self._jpeg_seq = 0
        self._frame_cond = threading.Condition()
        self._overlay_lock = threading.Lock()
        self._overlay_dets: list[dict[str, Any]] = []
        self._overlay_counts: dict[str, int] = {}
        self._overlay_infer_ms = 0.0
        # Video recording for alert events
        self._recording = False
        self._recording_path: Optional[str] = None
        self._latest_annotated: Optional[np.ndarray] = None
        self._annotated_lock = threading.Lock()
        self._record_thread: Optional[threading.Thread] = None
        self._record_stop = threading.Event()
        self._record_lock = threading.RLock()
        self._video_writer: Optional[cv2.VideoWriter] = None
        self._video_fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        self._video_fps = EVENT_VIDEO_FPS
        self._video_size: tuple[int, int] = (int(self.frame_width or STREAM_WIDTH), int(self.frame_height or 720))
        self._record_id = 0
        self._cap: Optional[cv2.VideoCapture] = None
        self._stop = threading.Event()
        self._restart = threading.Event()

        self._capture_thread = threading.Thread(
            target=self._capture_loop, daemon=True, name=f"capture-{cam_id}"
        )
        self._infer_thread = threading.Thread(
            target=self._infer_loop, daemon=True, name=f"infer-{cam_id}"
        )
        self._stream_thread = threading.Thread(
            target=self._stream_loop, daemon=True, name=f"stream-{cam_id}"
        )

    # -- lifecycle ---------------------------------------------------------

    def start(self):
        if not self._capture_thread.is_alive():
            self._capture_thread.start()
        if not self._infer_thread.is_alive():
            self._infer_thread.start()
        if not self._stream_thread.is_alive():
            self._stream_thread.start()

    def signal_stop(self):
        self._stop.set()
        self._frame_event.set()
        self._restart.set()

    def is_stopped(self) -> bool:
        return self._stop.is_set()

    def stop(self):
        self.signal_stop()
        for thread in (self._capture_thread, self._infer_thread, self._stream_thread):
            if thread.is_alive():
                thread.join(timeout=3.0)
        if not self._capture_thread.is_alive():
            cap = self._cap
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
        self.stop_alert_recording()
        ALERTS.clear_camera(self.id)

    def reconnect(self):
        self._restart.set()
        self._frame_event.set()

    # -- configuration -----------------------------------------------------

    def update(
        self,
        name: Optional[str] = None,
        conf: Optional[float] = None,
        model_id: Optional[str] = None,
        classes: Optional[list[str]] = None,
        source: Optional[str] = None,
        imgsz: Optional[int] = None,
        tiling: Optional[int] = None,
        group_id: Any = _UNSET,
    ):
        source_changed = False
        with self._cfg_lock:
            if group_id is not _UNSET:
                self.group_id = str(group_id).strip() if group_id else None
            if name is not None and str(name).strip():
                self.name = str(name).strip()
            if conf is not None:
                self.conf = max(0.01, min(0.99, float(conf)))
            if model_id is not None and model_id != self.model_id:
                meta = MODELS.meta(model_id)
                self.model_id = model_id
                self.classes = list(meta["default_classes"])
            if classes is not None:
                self.classes = list(classes)
            if imgsz is not None:
                self.imgsz = clean_imgsz(imgsz)
            if tiling is not None:
                self.tiling = clean_tiling(tiling)
            if source is not None and str(source).strip() and str(source).strip() != self.source:
                self.source = str(source).strip()
                source_changed = True
        if source_changed:
            self.reconnect()

    def _snapshot_config(self) -> tuple[str, float, str, list[str]]:
        with self._cfg_lock:
            return self.name, self.conf, self.model_id, list(self.classes)

    def _detect_config(self) -> tuple[int, int]:
        with self._cfg_lock:
            return self.imgsz, self.tiling

    def _capture_width(self) -> int:
        """Uzoq obyekt rejimida kadr yuqori aniqlikda saqlanadi."""
        return STREAM_WIDTH_FAR if self._detect_config()[1] >= 2 else STREAM_WIDTH

    def _set_status(self, status: str, message: str):
        with self._state_lock:
            self.status = status
            self.message = message

    def _interruptible_wait(self, seconds: float):
        self._stop.wait(seconds)

    # -- capture -----------------------------------------------------------

    def _open_capture(self) -> cv2.VideoCapture:
        source = normalize_source(self.source)
        with _FFMPEG_ENV_LOCK:
            if isinstance(source, int):
                _set_ffmpeg_options(None)
                cap = cv2.VideoCapture(source, cv2.CAP_V4L2)
                if not cap.isOpened():
                    cap.release()
                    cap = cv2.VideoCapture(source)
            elif source.lower().startswith(("rtsp://", "rtmp://", "http://", "https://")):
                _set_ffmpeg_options(FFMPEG_RTSP_OPTIONS)
                params = [
                    cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, CAP_OPEN_TIMEOUT_MS,
                    cv2.CAP_PROP_READ_TIMEOUT_MSEC, CAP_READ_TIMEOUT_MS,
                ]
                try:
                    cap = cv2.VideoCapture(source, cv2.CAP_FFMPEG, params)
                except TypeError:
                    cap = cv2.VideoCapture(source, cv2.CAP_FFMPEG)
                for prop, value in (
                    (cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, CAP_OPEN_TIMEOUT_MS),
                    (cv2.CAP_PROP_READ_TIMEOUT_MSEC, CAP_READ_TIMEOUT_MS),
                ):
                    try:
                        cap.set(prop, value)
                    except Exception:
                        pass
            else:
                _set_ffmpeg_options(None)
                cap = cv2.VideoCapture(source)

            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
        return cap

    def _capture_loop(self):
        while not self._stop.is_set():
            self._restart.clear()
            self._set_status("connecting", "Kamera ochilmoqda...")
            cap = None
            try:
                cap = self._open_capture()
            except Exception as exc:
                print(f"[cam {self.id}] ochish xatosi: {exc}")

            self._cap = cap
            if cap is None or not cap.isOpened():
                try:
                    if cap is not None:
                        cap.release()
                except Exception:
                    pass
                self._cap = None
                if str(self.source).lower().startswith("rtsp://"):
                    self._set_status(
                        "error", "Kameraga ulanib bo'lmadi. IP, login va parolni tekshiring."
                    )
                else:
                    self._set_status(
                        "error", "Kameraga ulanib bo'lmadi. Manzil yoki tarmoqni tekshiring."
                    )
                self._interruptible_wait(3.0)
                continue

            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            with self._state_lock:
                self.frame_width = width
                self.frame_height = height
            self._set_status("connecting", "Kadr kutilmoqda...")
            print(f"[cam {self.id}] ulandi: {mask_source(self.source)} ({width}x{height})")

            failed = 0
            prev_t = 0.0
            last_size_log = 0.0
            source_value = normalize_source(self.source)
            is_file = not isinstance(source_value, int) and not str(source_value).lower().startswith(
                ("rtsp://", "rtmp://", "http://", "https://")
            )
            target_interval = 0.0
            if is_file:
                native_fps = cap.get(cv2.CAP_PROP_FPS) or 0
                if not native_fps or native_fps != native_fps or native_fps <= 0:
                    native_fps = 25.0
                target_interval = 1.0 / min(max(float(native_fps), 5.0), 60.0)

            while (
                not self._stop.is_set()
                and not self._restart.is_set()
            ):
                read_started = time.time()
                ok, frame = cap.read()
                if not ok or frame is None:
                    failed += 1
                    if failed >= MAX_FAILED_READS:
                        break
                    self._interruptible_wait(0.15)
                    continue

                failed = 0
                now = time.time()

                target_width = self._capture_width()
                if frame.shape[1] > target_width:
                    ratio = target_width / frame.shape[1]
                    frame = cv2.resize(
                        frame,
                        (target_width, max(1, int(frame.shape[0] * ratio))),
                        interpolation=cv2.INTER_AREA,
                    )

                with self._frame_lock:
                    self._latest_frame = frame
                    self._frame_seq += 1
                    last_seq = self._frame_seq
                self._frame_event.set()

                with self._state_lock:
                    if self.status != "online":
                        self.status = "online"
                        self.message = "Jonli efir"
                    self.last_frame_at = now
                    if prev_t:
                        inst = 1.0 / max(now - prev_t, 1e-6)
                        self.fps = inst if not self.fps else self.fps * 0.85 + inst * 0.15
                    prev_t = now
                    if now - last_size_log > 10:
                        last_size_log = now
                        self.frame_width, self.frame_height = frame.shape[1], frame.shape[0]

                if target_interval:
                    elapsed = time.time() - read_started
                    if elapsed < target_interval:
                        self._interruptible_wait(target_interval - elapsed)

            try:
                cap.release()
            except Exception:
                pass
            self._cap = None
            if not self._stop.is_set():
                self._set_status("offline", "Ulanish uzildi, qayta urinilmoqda...")
                self._interruptible_wait(1.2)

    # -- inference ---------------------------------------------------------

    def _infer_loop(self):
        last_seq = -1
        last_frame_time = 0.0
        while not self._stop.is_set():
            if not self._frame_event.wait(0.5):
                self._check_stall()
                continue
            self._frame_event.clear()

            with self._frame_lock:
                if self._latest_frame is None or self._frame_seq == last_seq:
                    continue
                frame = self._latest_frame.copy()
                seq = self._frame_seq
                last_seq = seq
                last_frame_time = time.time()

            name, conf, model_id, classes = self._snapshot_config()
            imgsz, tiling = self._detect_config()
            started = time.perf_counter()
            try:
                runner: ModelRunner = MODELS.get(model_id)
                result = runner.predict(
                    frame,
                    conf=conf,
                    selected_classes=classes,
                    imgsz=imgsz,
                    tiling=tiling,
                )
            except Exception as exc:
                print(f"[cam {self.id}] inference xatosi: {exc}")
                self._set_status("error", f"Inference xatosi: {exc}")
                self._interruptible_wait(0.6)
                continue

            infer_ms = (time.perf_counter() - started) * 1000.0
            now = time.time()

            detections, counts = self._parse_result(result, runner, frame)
            annotated = frame
            self._draw(annotated, counts, infer_ms, detections)

            with self._annotated_lock:
                self._latest_annotated = annotated
            with self._overlay_lock:
                self._overlay_dets = detections
                self._overlay_counts = counts
                self._overlay_infer_ms = infer_ms

            with self._state_lock:
                if self.status != "online":
                    self.status = "online"
                    self.message = "Jonli efir"
                self.detections = detections
                self.counts = counts
                self.max_conf = max(
                    [d["conf"] for d in detections], default=0.0
                )
                self.infer_ms = (
                    infer_ms if not self.infer_ms else self.infer_ms * 0.8 + infer_ms * 0.2
                )
                if self.last_infer_at:
                    inst = 1.0 / max(now - self.last_infer_at, 1e-6)
                    self.infer_fps = (
                        inst if not self.infer_fps else self.infer_fps * 0.9 + inst * 0.1
                    )
                self.last_infer_at = now
                self.frame_width = annotated.shape[1]
                self.frame_height = annotated.shape[0]

            ALERTS.observe(
                {
                    "id": self.id,
                    "name": name,
                    "ip": source_details(self.source).get("host", ""),
                    "model_id": model_id,
                    "classes": classes,
                    "counts": counts,
                    "detections": detections,
                    "max_conf": self.max_conf,
                },
                self.get_jpeg(),
            )

            if now - last_frame_time > STALL_SECONDS:
                self._check_stall()

    def _stream_loop(self):
        last_seq = -1
        min_interval = 1.0 / 18.0
        last_encode = 0.0
        while not self._stop.is_set():
            with self._frame_lock:
                seq = self._frame_seq
                frame = None
                if self._latest_frame is not None and seq != last_seq:
                    frame = self._latest_frame.copy()
                    last_seq = seq
            if frame is None:
                self._stop.wait(0.02)
                continue
            elapsed = time.time() - last_encode
            if elapsed < min_interval:
                self._stop.wait(min_interval - elapsed)
            with self._overlay_lock:
                dets = list(self._overlay_dets)
                counts = dict(self._overlay_counts)
                infer_ms = self._overlay_infer_ms
            try:
                self._draw(frame, counts, infer_ms, dets)
            except Exception:
                pass
            ok_jpeg, jpeg_buf = cv2.imencode(
                ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY]
            )
            if ok_jpeg:
                with self._frame_cond:
                    self._latest_jpeg = jpeg_buf.tobytes()
                    self._jpeg_seq += 1
                    self._frame_cond.notify_all()
            last_encode = time.time()

    def _check_stall(self):
        with self._state_lock:
            last = self.last_frame_at
            status = self.status
        if status == "online" and last and time.time() - last > STALL_SECONDS:
            self._set_status("offline", "Kadr kelmayapti, qayta ulanmoqda...")
            self.reconnect()

    def _parse_result(
        self, result, runner: ModelRunner, frame: np.ndarray
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        detections: list[dict[str, Any]] = []
        counts: dict[str, int] = {}
        if result is None or result.boxes is None:
            return detections, counts

        h, w = frame.shape[:2]
        for box in result.boxes:
            xyxy = box.xyxy[0].tolist()
            x1, y1, x2, y2 = [int(v) for v in xyxy]
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w - 1, x2), min(h - 1, y2)
            if x2 <= x1 or y2 <= y1:
                continue
            cls_id = int(box.cls[0].item())
            conf = float(box.conf[0].item())
            raw_name = runner.name_for_id(cls_id)
            key = norm_class(raw_name)
            counts[key] = counts.get(key, 0) + 1
            detections.append(
                {
                    "class": key,
                    "raw_class": raw_name,
                    "label": class_label(raw_name),
                    "conf": round(conf, 4),
                    "box": [x1, y1, x2, y2],
                }
            )
        return detections, counts

    def _draw(self, frame: np.ndarray, counts, infer_ms, detections):
        h, w = frame.shape[:2]
        name, _, model_id, _ = self._snapshot_config()

        thickness = max(2, int(round(min(w, h) / 420)))
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = max(0.42, min(w, h) / 1150.0)

        for det in detections:
            x1, y1, x2, y2 = det["box"]
            color = class_color(det["raw_class"])
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, thickness)
            text = f"{det['label']} {det['conf'] * 100:.0f}%"
            (tw, th), base = cv2.getTextSize(text, font, font_scale, 2)
            top = max(0, y1 - th - base - 8)
            cv2.rectangle(frame, (x1, top), (x1 + tw + 14, y1), color, -1)
            cv2.putText(frame, text, (x1 + 7, y1 - base - 4), font, font_scale,
                        (255, 255, 255), 2, cv2.LINE_AA)

        bar_h = max(42, int(h * 0.08))
        overlay = frame.copy()
        cv2.rectangle(overlay, (0, 0), (w, bar_h), (7, 9, 14), -1)
        cv2.addWeighted(overlay, 0.74, frame, 0.26, 0, frame)

        scale = max(0.48, min(w, h) / 1150.0)
        status_color = (0, 220, 120)
        cv2.circle(frame, (int(20 * scale + 8), bar_h // 2), int(6 * scale + 2),
                   status_color, -1, cv2.LINE_AA)
        model_name = MODELS.meta(model_id).get("name", model_id) if MODELS.exists(model_id) else model_id
        cv2.putText(frame, name[:30], (int(40 * scale + 8), int(bar_h * 0.64)),
                    font, scale, (240, 242, 248), 2, cv2.LINE_AA)
        right = f"{model_name[:22]} | {infer_ms:4.0f} ms"
        (tw, _), _ = cv2.getTextSize(right, font, scale * 0.78, 1)
        cv2.putText(frame, right, (max(10, w - tw - 18), int(bar_h * 0.64)),
                    font, scale * 0.78, (170, 186, 210), 1, cv2.LINE_AA)

        danger = any(
            counts.get(key, 0) > 0
            for key in ("fire", "smoke", "kaskasiz", "no_helmet")
        )
        if danger:
            cv2.rectangle(frame, (0, 0), (w - 1, h - 1), (0, 0, 255), max(4, w // 260))
            badges = []
            if counts.get("fire"):
                badges.append((f"OLOV x{counts['fire']}", (0, 0, 235)))
            if counts.get("smoke"):
                badges.append((f"TUTUN x{counts['smoke']}", (0, 145, 255)))
            no_helmet = counts.get("kaskasiz", 0) + counts.get("no_helmet", 0)
            if no_helmet:
                badges.append((f"KASKASIZ x{no_helmet}", (0, 0, 235)))
            y = bar_h + int(30 * scale + 12)
            for badge, color in badges:
                (bw, bh), _ = cv2.getTextSize(badge, font, scale, 2)
                cv2.rectangle(frame, (14, y - bh - 10), (14 + bw + 22, y + 10), color, -1)
                cv2.putText(frame, badge, (24, y), font, scale, (255, 255, 255), 2, cv2.LINE_AA)
                y += bh + int(20 * scale + 12)

    # -- public API --------------------------------------------------------

    def get_jpeg(self) -> Optional[bytes]:
        with self._frame_cond:
            return self._latest_jpeg

    def try_get_jpeg(self, last_seq: int) -> tuple[int, Optional[bytes]]:
        with self._frame_cond:
            if self._jpeg_seq != last_seq and self._latest_jpeg is not None:
                return self._jpeg_seq, self._latest_jpeg
            return self._jpeg_seq, None

    def state(self) -> dict[str, Any]:
        with self._state_lock:
            now = time.time()
            online = self.status == "online" and now - (self.last_frame_at or 0) < STALL_SECONDS
            status = "online" if online else self.status
            message = self.message if online else (
                "Kadr kelmayapti..." if self.status == "online" else self.message
            )
            name, conf, model_id, classes = self._snapshot_config()
            imgsz, tiling = self._detect_config()
            return {
                "id": self.id,
                "name": name,
                "group_id": self.group_id,
                "model_id": model_id,
                "classes": classes,
                "conf": round(conf, 3),
                "imgsz": imgsz,
                "tiling": tiling,
                "status": status,
                "message": message,
                "fps": round(self.fps, 1),
                "infer_fps": round(self.infer_fps, 1),
                "infer_ms": round(self.infer_ms, 1),
                "frame_width": self.frame_width,
                "frame_height": self.frame_height,
                "detections": list(self.detections),
                "counts": dict(self.counts),
                "max_conf": round(self.max_conf, 4),
                "last_frame_at": self.last_frame_at,
                "created_at": self.created_at,
            }

    def start_alert_recording(
        self,
        rule: str,
        cam_name: str,
        model_id: str,
        count: int,
        on_complete: Optional[Callable[[str], None]] = None,
    ) -> str:
        with self._record_lock:
            if self._recording:
                # Allaqachon yozilmoqda, bloklamaymiz
                return os.path.basename(self._recording_path or "")

        os.makedirs(VIDEO_DIR, exist_ok=True)
        ext, fourcc_tag, needs_transcode = record_format()
        name = f"{int(time.time())}_{self.id}_{rule}_{uuid.uuid4().hex[:6]}.{ext}"
        path = os.path.join(VIDEO_DIR, name)
        size = (
            int(self.frame_width or STREAM_WIDTH),
            int(self.frame_height or 720),
        )
        try:
            fourcc = cv2.VideoWriter_fourcc(*fourcc_tag)
            writer = cv2.VideoWriter(path, fourcc, self._video_fps, size)
        except Exception as exc:
            print(f"[cam {self.id}] video writer xatosi: {exc}")
            return ""

        if writer is None or not writer.isOpened():
            if writer is not None:
                writer.release()
            print(f"[cam {self.id}] video writer ochilmadi: {path}")
            return ""

        with self._record_lock:
            self._record_id += 1
            token = self._record_id
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._record_loop,
                args=(token, stop_event, writer, size, name, on_complete),
                daemon=True,
                name=f"record-{self.id}",
            )
            self._video_size = size
            self._video_writer = writer
            self._recording_path = path
            self._record_stop = stop_event
            self._record_thread = thread
            self._recording = True
        thread.start()
        mode = "H.264 ga o'giriladi" if needs_transcode else "VP8 webm"
        print(f"[cam {self.id}] video yozish boshlandi: {name} ({mode})")
        return name

    def stop_alert_recording(self) -> Optional[str]:
        with self._record_lock:
            if not self._recording:
                return None
            self._recording = False
            self._record_id += 1
            stop_event = self._record_stop
            path = self._recording_path
            self._video_writer = None
            self._record_thread = None
            self._recording_path = None
        if stop_event is not None:
            stop_event.set()
        print(f"[cam {self.id}] video to'xtatildi: {path}")
        return path

    def _finish_recording(self, token: int, writer: cv2.VideoWriter) -> None:
        with self._record_lock:
            current = self._recording and token == self._record_id
            if current:
                self._recording = False
                self._record_id += 1
                self._video_writer = None
                self._record_thread = None
                self._recording_path = None
        try:
            writer.release()
        except Exception:
            pass

    def _record_loop(
        self,
        token: int,
        stop_event: threading.Event,
        writer: cv2.VideoWriter,
        size: tuple[int, int],
        name: str,
        on_complete: Optional[Callable[[str], None]] = None,
    ) -> None:
        end_time = time.time() + EVENT_VIDEO_DURATION + 0.8
        interval = 1.0 / max(1.0, self._video_fps)
        while not stop_event.is_set() and time.time() < end_time:
            with self._annotated_lock:
                frame = self._latest_annotated.copy() if self._latest_annotated is not None else None
            if frame is not None:
                if frame.shape[1] != size[0] or frame.shape[0] != size[1]:
                    frame = cv2.resize(frame, size)
                try:
                    writer.write(frame)
                except Exception:
                    pass
            stop_event.wait(interval)
        self._finish_recording(token, writer)

        # Transkodlashni alohida fonda bajaramiz — inference va stream hech qachon qotmasin
        full_path = os.path.join(VIDEO_DIR, name)
        def _bg_transcode():
            if full_path.lower().endswith(".mp4"):
                self._transcode_h264(full_path)
            if on_complete is not None:
                try:
                    on_complete(name)
                except Exception as exc:
                    print(f"[cam {self.id}] video callback xatosi: {exc}")

        threading.Thread(target=_bg_transcode, daemon=True, name=f"xcode-{self.id}").start()

    def _transcode_h264(self, path: str) -> None:
        if not path or not os.path.isfile(path):
            return
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            print("[video] ffmpeg topilmadi, video H.264 ga o'girilmadi")
            return
        tmp = f"{path}.h264.mp4"
        cmd = [
            ffmpeg, "-y", "-i", path,
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
            "-threads", "2",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an",
            tmp,
        ]
        try:
            subprocess.run(
                cmd,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
            os.replace(tmp, path)
        except Exception as exc:
            print(f"[cam {self.id}] video transcode: {exc}")
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def snapshot(self, base_url: str = "") -> dict[str, Any]:
        details = source_details(self.source)
        with self._state_lock:
            name, conf, model_id, classes = self._snapshot_config()
            data = self.state()
        detection_stream_url = f"{base_url}/api/cameras/{self.id}/stream"
        data.update(
            {
                "stream_url": str(self.source),
                "source": mask_source(self.source),
                "source_raw": str(self.source),
                "masked_source": mask_source(self.source),
                "source_type": source_label(self.source),
                "detection_stream_url": detection_stream_url,
                "ip": details.get("host", ""),
                "host": details.get("host", ""),
                "port": details.get("port", 554),
                "username": details.get("username", ""),
                "password": details.get("password", ""),
                "channel": details.get("channel", "101"),
                "model_name": (
                    MODELS.meta(model_id).get("name", model_id)
                    if MODELS.exists(model_id)
                    else model_id
                ),
                "name": name,
                "conf": round(conf, 3),
                "model_id": model_id,
                "classes": classes,
            }
        )
        return data


# ---------------------------------------------------------------------------
# Camera manager
# ---------------------------------------------------------------------------

class CameraManager:
    def __init__(self, path: str = CAMERAS_FILE):
        self.path = path
        self.lock = threading.RLock()
        self.cameras: dict[str, CameraWorker] = {}

    # -- persistence -------------------------------------------------------

    def _entry(self, cam: CameraWorker) -> dict[str, Any]:
        name, conf, model_id, classes = cam._snapshot_config()
        imgsz, tiling = cam._detect_config()
        return {
            "id": cam.id,
            "name": name,
            "group_id": cam.group_id,
            "source": cam.source,
            "conf": conf,
            "model_id": model_id,
            "classes": classes,
            "imgsz": imgsz,
            "tiling": tiling,
            "created_at": cam.created_at,
        }

    def save(self):
        with self.lock:
            items = [self._entry(cam) for cam in self.cameras.values()]
        save_json(self.path, items, mode=0o600)

    def load(self):
        data = load_json(self.path, [])
        if not isinstance(data, list):
            return
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                model_id = item.get("model_id") or MODELS.default_model_id()
                if not MODELS.exists(model_id):
                    model_id = MODELS.default_model_id()
                classes = item.get("classes") or MODELS.meta(model_id)["default_classes"]
                self.add(
                    name=str(item.get("name") or "Kamera"),
                    source=str(item.get("source") or ""),
                    conf=float(item.get("conf") or DEFAULT_CONF),
                    model_id=model_id,
                    classes=classes,
                    cam_id=str(item.get("id") or uuid.uuid4().hex[:8]),
                    created_at=float(item.get("created_at") or time.time()),
                    imgsz=item.get("imgsz"),
                    tiling=item.get("tiling"),
                    group_id=item.get("group_id"),
                    persist=False,
                )
            except Exception as exc:
                print(f"[cameras] yuklash xatosi: {exc}")
        self.save()

    # -- helpers -----------------------------------------------------------

    def _clean_classes(self, model_id: str, classes: Optional[list[str]]) -> list[str]:
        meta = MODELS.meta(model_id)
        available = list(meta["classes"])
        if not classes:
            return list(meta["default_classes"])
        by_norm = {norm_class(c): c for c in available}
        cleaned: list[str] = []
        for cls in classes:
            canonical = by_norm.get(norm_class(cls))
            if canonical and canonical not in cleaned:
                cleaned.append(canonical)
        return cleaned or list(meta["default_classes"])

    def _duplicate(self, source: str, exclude: Optional[str] = None) -> bool:
        for cam in self.cameras.values():
            if cam.id == exclude:
                continue
            if cam.source.strip().lower() == source.strip().lower():
                return True
        return False

    # -- CRUD --------------------------------------------------------------

    def add(
        self,
        name: str,
        source: str = "",
        conf: float = DEFAULT_CONF,
        model_id: Optional[str] = None,
        classes: Optional[list[str]] = None,
        cam_id: Optional[str] = None,
        created_at: Optional[float] = None,
        persist: bool = True,
        ip: str = "",
        username: str = "",
        password: str = "",
        channel: str = "101",
        port: int = 554,
        imgsz: Optional[int] = None,
        tiling: Optional[int] = None,
        group_id: Optional[str] = None,
    ) -> CameraWorker:
        if not source:
            source = build_hikvision_source(ip, username, password, channel, port)

        model_id = model_id or MODELS.default_model_id()
        if not MODELS.exists(model_id):
            raise ValueError("Tanlangan model topilmadi")
        classes = self._clean_classes(model_id, classes)
        conf = max(0.01, min(0.99, float(conf)))
        imgsz = clean_imgsz(imgsz if imgsz is not None else INFER_IMGSZ)
        tiling = clean_tiling(tiling)

        with self.lock:
            if self._duplicate(source):
                raise ValueError("Bu kamera allaqachon qo'shilgan")
            cam_id = cam_id or uuid.uuid4().hex[:8]
            if cam_id in self.cameras:
                cam_id = uuid.uuid4().hex[:8]
            name = (name or "").strip() or f"Kamera {source_label(source)}"
            worker = CameraWorker(
                cam_id=cam_id,
                name=name,
                source=source,
                conf=conf,
                model_id=model_id,
                classes=classes,
                created_at=created_at,
                imgsz=imgsz,
                tiling=tiling,
                group_id=group_id,
            )
            self.cameras[cam_id] = worker
        worker.start()
        if persist:
            self.save()
        print(f"[cameras] qo'shildi: {cam_id} {name} -> {mask_source(source)}")
        return worker

    def update(
        self,
        cam_id: str,
        name: Optional[str] = None,
        source: Optional[str] = None,
        ip: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        channel: Optional[str] = None,
        port: Optional[int] = None,
        conf: Optional[float] = None,
        model_id: Optional[str] = None,
        classes: Optional[list[str]] = None,
        imgsz: Optional[int] = None,
        tiling: Optional[int] = None,
        group_id: Any = _UNSET,
    ) -> CameraWorker:
        cam = self.get(cam_id)
        if model_id is not None and not MODELS.exists(model_id):
            raise ValueError("Tanlangan model topilmadi")

        target_source: Optional[str] = None
        if source is not None and str(source).strip():
            target_source = str(source).strip()
        elif any(x is not None for x in (ip, username, password, channel, port)):
            curr = source_details(cam.source)
            target_ip = (ip if ip is not None else curr.get("host", "")).strip()
            target_user = (username if username is not None else curr.get("username", "admin")).strip()
            target_pwd = password if password is not None else curr.get("password", "")
            target_channel = (channel if channel is not None else curr.get("channel", "101")).strip() or "101"
            target_port = int(port) if port is not None else int(curr.get("port") or 554)
            if target_ip:
                target_source = build_hikvision_source(
                    ip=target_ip,
                    username=target_user,
                    password=target_pwd,
                    channel=target_channel,
                    port=target_port,
                )

        if target_source and target_source != cam.source:
            if self._duplicate(target_source, exclude=cam_id):
                raise ValueError("Bu kamera allaqachon mavjud")

        classes_to_set = self._clean_classes(model_id, classes) if model_id is not None else (
            self._clean_classes(cam.model_id, classes) if classes is not None else None
        )
        cam.update(
            name=name,
            conf=conf,
            model_id=model_id,
            classes=classes_to_set,
            source=target_source,
            imgsz=imgsz,
            tiling=tiling,
            group_id=group_id,
        )
        self.save()
        return cam

    def delete(self, cam_id: str) -> bool:
        with self.lock:
            cam = self.cameras.pop(cam_id, None)
        if not cam:
            return False
        threading.Thread(
            target=cam.stop, daemon=True, name=f"stop-{cam_id}"
        ).start()
        self.save()
        print(f"[cameras] o'chirildi: {cam_id}")
        return True

    def get(self, cam_id: str) -> CameraWorker:
        with self.lock:
            cam = self.cameras.get(cam_id)
        if not cam:
            raise KeyError(cam_id)
        return cam

    def list(self, base_url: str = "") -> list[dict[str, Any]]:
        with self.lock:
            workers = list(self.cameras.values())
        return [worker.snapshot(base_url=base_url) for worker in workers]

    def sanitize_groups(self, valid_ids: set[str]) -> int:
        """Mavjud bo'lmagan guruhga bog'langan kameralarni guruhsiz qoldiradi."""
        valid = {str(gid) for gid in valid_ids if gid}
        with self.lock:
            workers = [
                cam
                for cam in self.cameras.values()
                if cam.group_id and str(cam.group_id) not in valid
            ]
        for cam in workers:
            cam.update(group_id=None)
        if workers:
            self.save()
        return len(workers)

    def assign_ungrouped(self, group_id: str) -> int:
        """Guruhsiz (eski) kameralarni standart guruhga biriktiradi."""
        if not group_id:
            return 0
        with self.lock:
            workers = [cam for cam in self.cameras.values() if not cam.group_id]
        for cam in workers:
            cam.update(group_id=group_id)
        if workers:
            self.save()
        return len(workers)

    def move_group(self, group_id: str, new_group_id: Optional[str] = None) -> int:
        """Guruh o'chirilganda kameralarni yangi (ota) guruhga o'tkazadi."""
        gid = str(group_id)
        with self.lock:
            workers = [cam for cam in self.cameras.values() if cam.group_id == gid]
        for cam in workers:
            cam.update(group_id=new_group_id)
        if workers:
            self.save()
        return len(workers)

    def group_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        with self.lock:
            for cam in self.cameras.values():
                key = cam.group_id or ""
                counts[key] = counts.get(key, 0) + 1
        return counts

    def stop_all(self):
        with self.lock:
            workers = list(self.cameras.values())
        for worker in workers:
            worker.signal_stop()
        for worker in workers:
            worker.stop()


CAMERAS = CameraManager(CAMERAS_FILE)

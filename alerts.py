"""Detection ogohlantirishlari: davomiylik, hodisalar, snapshot va audio."""

from __future__ import annotations

import os
import threading
import time
import uuid
from typing import Any, Optional

from audio_store import AUDIO
from config import (
    ALERT_GRACE,
    EVENTS_FILE,
    EVENT_VIDEO_RETENTION_DAYS,
    FIRE_ALIASES,
    MAX_EVENTS,
    NO_HELMET_ALIASES,
    PERSON_ALIASES,
    SNAPSHOT_DIR,
    SMOKE_ALIASES,
    VIDEO_CLEANUP_INTERVAL,
    VIDEO_DIR,
    VIDEO_RULES,
    label_for_rule,
    load_json,
    rules_for_classes,
    save_json,
)
from settings_store import SETTINGS
from webhooks import notify_event

PRIORITY_ORDER = {"fire": 100, "smoke": 90, "no_helmet": 80, "person_count": 70}
EVENT_COOLDOWN = 8.0
OBSERVE_TIMEOUT = 5.0


def _get_camera_worker(cam_id: str):
    import cameras as _cameras  # lazy import to avoid circular import

    return _cameras.CAMERAS.get(cam_id)


def _count_any(counts: dict[str, int], aliases: set[str]) -> int:
    total = 0
    for key, value in counts.items():
        if str(key).strip().lower() in aliases:
            total += int(value)
    return total


# ---------------------------------------------------------------------------
# Event store
# ---------------------------------------------------------------------------

class EventStore:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.events: list[dict[str, Any]] = []
        self._last: dict[tuple[str, str], float] = {}
        self._load()

    def _load(self):
        data = load_json(self.path, [])
        if isinstance(data, list):
            self.events = [e for e in data if isinstance(e, dict)][:MAX_EVENTS]

    def _save(self):
        try:
            save_json(self.path, self.events, mode=0o600)
        except Exception as exc:
            print(f"[events] saqlash xatosi: {exc}")

    def add(
        self,
        cam_id: str,
        cam_name: str,
        rule: str,
        label: str,
        conf: float,
        model_id: str,
        count: int = 0,
        snapshot: Optional[str] = None,
        video: Optional[str] = None,
        cam_ip: str = "",
    ) -> Optional[dict[str, Any]]:
        now = time.time()
        key = (cam_id, rule)
        with self.lock:
            if now - self._last.get(key, 0.0) < EVENT_COOLDOWN:
                return None
            self._last[key] = now
            event = {
                "id": uuid.uuid4().hex[:12],
                "timestamp": now,
                "time": time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(now)),
                "cam_id": cam_id,
                "cam_name": cam_name,
                "cam_ip": str(cam_ip or ""),
                "model_id": model_id,
                "type": rule,
                "label": label,
                "conf": round(float(conf or 0.0), 4),
                "count": int(count or 0),
                "snapshot": snapshot,
                "video": video,
            }
            self.events.insert(0, event)
            self.events = self.events[:MAX_EVENTS]
            self._save()
            return event

    def update(self, event_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        with self.lock:
            for event in self.events:
                if event.get("id") == event_id:
                    event.update(fields)
                    self._save()
                    return dict(event)
        return None

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.events[:limit])

    def get(self, event_id: str) -> Optional[dict[str, Any]]:
        with self.lock:
            for event in self.events:
                if event.get("id") == event_id:
                    return dict(event)
        return None

    def clear_videos(self, names: set[str]):
        if not names:
            return
        with self.lock:
            changed = False
            for event in self.events:
                if event.get("video") in names:
                    event["video"] = None
                    changed = True
            if changed:
                self._save()

    def purge_older_than(self, cutoff: float) -> int:
        with self.lock:
            initial = len(self.events)
            self.events = [e for e in self.events if float(e.get("timestamp") or 0) >= cutoff]
            purged = initial - len(self.events)
            if purged > 0:
                self._save()
            return purged

    def clear(self):
        with self.lock:
            self.events = []
            self._last = {}
            self._save()


EVENTS = EventStore(EVENTS_FILE)


# ---------------------------------------------------------------------------
# Alert engine
# ---------------------------------------------------------------------------

class AlertEngine:
    def __init__(self):
        self.lock = threading.RLock()
        self.rules: dict[str, dict[str, Any]] = SETTINGS.get()
        self._state: dict[tuple[str, str], dict[str, Any]] = {}
        self._cameras: dict[str, dict[str, Any]] = {}

    def refresh(self):
        with self.lock:
            self.rules = SETTINGS.get()

    def clear_camera(self, cam_id: str):
        with self.lock:
            for key in [k for k in self._state if k[0] == cam_id]:
                self._state.pop(key, None)
            self._cameras.pop(cam_id, None)

    def _save_snapshot(self, cam_id: str, rule: str, jpeg: Optional[bytes]) -> Optional[str]:
        if not jpeg:
            return None
        try:
            os.makedirs(SNAPSHOT_DIR, exist_ok=True)
            name = f"{int(time.time())}_{cam_id}_{rule}.jpg"
            path = os.path.join(SNAPSHOT_DIR, name)
            with open(path, "wb") as fh:
                fh.write(jpeg)
            return name
        except Exception as exc:
            print(f"[alerts] snapshot xatosi: {exc}")
            return None

    def _audio_for(self, rule: dict[str, Any], model_id: str) -> Optional[dict[str, Any]]:
        audio_ids = rule.get("audio_ids") or {}
        audio_id = audio_ids.get(model_id) if isinstance(audio_ids, dict) else None
        audio_id = audio_id or rule.get("audio_id")
        if not audio_id:
            return None
        item = AUDIO.get(str(audio_id))
        if not item:
            return None
        return {
            "id": item["id"],
            "name": item["name"],
            "url": item["url"],
            "mime": item["mime"],
        }

    def observe(self, cam: dict[str, Any], jpeg: Optional[bytes] = None):
        cam_id = str(cam.get("id"))
        cam_name = str(cam.get("name") or cam_id)
        model_id = str(cam.get("model_id") or "")
        counts = cam.get("counts") or {}
        detections = cam.get("detections") or []
        classes = cam.get("classes") or []
        now = time.time()
        allowed = rules_for_classes(classes)
        if not allowed:
            try:
                from model_registry import MODELS

                meta = MODELS.meta(model_id) if model_id else {}
                allowed = rules_for_classes(meta.get("classes") or [])
            except Exception:
                allowed = []

        with self.lock:
            self._cameras[cam_id] = {"name": cam_name, "last": now, "model_id": model_id}
            rules = self.rules

            present: dict[str, bool] = {}
            for rule_name in allowed:
                if rule_name == "fire":
                    present[rule_name] = _count_any(counts, FIRE_ALIASES) > 0
                elif rule_name == "smoke":
                    present[rule_name] = _count_any(counts, SMOKE_ALIASES) > 0
                elif rule_name == "no_helmet":
                    present[rule_name] = _count_any(counts, NO_HELMET_ALIASES) > 0
                elif rule_name == "person_count":
                    present[rule_name] = _count_any(counts, PERSON_ALIASES) > int(
                        rules.get("person_count", {}).get("threshold", 5)
                    )
                else:
                    present[rule_name] = int(counts.get(rule_name, 0) or 0) > 0

            for rule_name, is_present in present.items():
                rule = rules.get(rule_name) or {
                    "enabled": True,
                    "sustain": 1.0,
                    "label": label_for_rule(rule_name),
                    "priority": PRIORITY_ORDER.get(rule_name, 40),
                    "audio_id": None,
                    "audio_ids": {},
                }
                key = (cam_id, rule_name)
                st = self._state.get(key)
                if st is None:
                    st = {"first": None, "last": 0.0, "active": False, "since": 0.0}
                    self._state[key] = st

                if is_present:
                    if st["first"] is None or now - st["last"] > ALERT_GRACE:
                        st["first"] = now
                    st["last"] = now
                    if not rule.get("enabled", True):
                        st["active"] = False
                        continue
                    sustain = float(rule.get("sustain", 3.0))
                    if not st["active"] and now - float(st["first"]) >= sustain:
                        st["active"] = True
                        st["since"] = float(st["first"])
                        if rule_name == "person_count":
                            aliases = PERSON_ALIASES
                        elif rule_name == "no_helmet":
                            aliases = NO_HELMET_ALIASES
                        elif rule_name == "fire":
                            aliases = FIRE_ALIASES
                        elif rule_name == "smoke":
                            aliases = SMOKE_ALIASES
                        else:
                            aliases = {str(rule_name).lower()}
                        count = _count_any(counts, aliases)
                        snapshot = self._save_snapshot(cam_id, rule_name, jpeg)
                        conf = 0.0
                        for det in detections:
                            if str(det.get("class", "")).lower() in aliases:
                                conf = max(conf, float(det.get("conf", 0.0)))
                        holder: dict[str, Any] = {"event": None, "ready": threading.Event()}

                        def _on_video_done(clip_name: str, _holder=holder) -> None:
                            _holder["ready"].wait(5.0)
                            event = _holder["event"]
                            if not event:
                                return
                            if clip_name:
                                updated = EVENTS.update(
                                    event["id"], video=clip_name, video_pending=False
                                )
                                if updated:
                                    event = updated
                            else:
                                EVENTS.update(event["id"], video_pending=False)
                            try:
                                notify_event(cam, event, clip_name or None)
                            except Exception as exc:
                                print(f"[webhook] xatosi: {exc}")

                        want_video = VIDEO_RULES is None or rule_name in VIDEO_RULES
                        started = ""
                        if want_video:
                            try:
                                worker = _get_camera_worker(cam_id)
                                started = worker.start_alert_recording(
                                    rule_name,
                                    cam_name,
                                    model_id,
                                    count,
                                    on_complete=_on_video_done,
                                ) or ""
                            except Exception as exc:
                                print(f"[alerts] video yozish boshlanmadi: {exc}")
                        event = EVENTS.add(
                            cam_id,
                            cam_name,
                            rule_name,
                            label_for_rule(rule_name),
                            conf,
                            model_id,
                            count=count,
                            snapshot=snapshot,
                            video=None,
                            cam_ip=str(cam.get("ip") or ""),
                        )
                        if event is not None and started:
                            EVENTS.update(event["id"], video_pending=True)
                            event["video_pending"] = True
                        holder["event"] = event
                        holder["ready"].set()
                        if event is not None and not started:
                            try:
                                notify_event(cam, event, None)
                            except Exception as exc:
                                print(f"[webhook] xatosi: {exc}")
                else:
                    if now - float(st["last"]) > ALERT_GRACE:
                        st["first"] = None
                        st["active"] = False

    def active(self) -> list[dict[str, Any]]:
        now = time.time()
        result: list[dict[str, Any]] = []
        with self.lock:
            # Uzoq vaqt kuzatilmagan kameralar (o'chirilgan / to'xtagan) alertlarini tozalash
            stale = [
                cam_id
                for cam_id, info in self._cameras.items()
                if now - float(info.get("last", 0)) > OBSERVE_TIMEOUT
            ]
            for cam_id in stale:
                for key in [k for k in self._state if k[0] == cam_id]:
                    self._state[key]["active"] = False
                    self._state[key]["first"] = None
                self._cameras.pop(cam_id, None)

            for (cam_id, rule_name), st in self._state.items():
                # Detection bor, lekin hali sustain vaqti to'lmagan (pending)
                is_pending = (
                    not st.get("active")
                    and st.get("first") is not None
                    and now - float(st["last"]) < ALERT_GRACE
                )
                if not st.get("active") and not is_pending:
                    continue
                rule = self.rules.get(rule_name, {})
                if not rule.get("enabled", True):
                    continue
                cam_info = self._cameras.get(cam_id) or {}
                model_id = str(cam_info.get("model_id") or "")
                since = st.get("since") or st.get("first") or now
                result.append(
                    {
                        "id": f"{cam_id}:{rule_name}",
                        "rule": rule_name,
                        "label": rule.get("label") or label_for_rule(rule_name),
                        "priority": int(
                            rule.get("priority", PRIORITY_ORDER.get(rule_name, 0))
                        ),
                        "cam_id": cam_id,
                        "cam_name": cam_info.get("name") or cam_id,
                        "model_id": model_id,
                        "since": since,
                        "duration": round(now - float(since), 1),
                        "pending": is_pending,
                        "audio": self._audio_for(rule, model_id),
                    }
                )
        result.sort(key=lambda item: (-item["priority"], item["since"]))
        return result


ALERTS = AlertEngine()


# ---------------------------------------------------------------------------
# Video retention (10 kun)
# ---------------------------------------------------------------------------

_video_cleanup_stop = threading.Event()


def cleanup_expired_videos() -> list[str]:
    os.makedirs(VIDEO_DIR, exist_ok=True)
    os.makedirs(SNAPSHOT_DIR, exist_ok=True)
    cutoff = time.time() - EVENT_VIDEO_RETENTION_DAYS * 86400.0
    removed: list[str] = []
    try:
        names = os.listdir(VIDEO_DIR)
    except OSError as exc:
        print(f"[video] papkani o'qish xatosi: {exc}")
        names = []
    for name in names:
        path = os.path.join(VIDEO_DIR, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.unlink(path)
                removed.append(name)
        except OSError as exc:
            print(f"[video] o'chirish xatosi ({name}): {exc}")
    if removed:
        EVENTS.clear_videos(set(removed))
        print(f"[video] {len(removed)} ta eski video o'chirildi (>{EVENT_VIDEO_RETENTION_DAYS:g} kun)")

    # 10 kundan oshgan eski snapshotlarni tozalash
    try:
        snap_names = os.listdir(SNAPSHOT_DIR)
        for name in snap_names:
            path = os.path.join(SNAPSHOT_DIR, name)
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    except OSError as exc:
        print(f"[alerts] snapshot tozalash xatosi: {exc}")

    # 10 kundan oshgan hodisalarni tozalash
    purged_events = EVENTS.purge_older_than(cutoff)
    if purged_events:
        print(f"[events] {purged_events} ta eski hodisa tozalandi (>{EVENT_VIDEO_RETENTION_DAYS:g} kun)")

    return removed


def _video_cleanup_loop():
    while not _video_cleanup_stop.is_set():
        try:
            cleanup_expired_videos()
        except Exception as exc:
            print(f"[video] tozalash xatosi: {exc}")
        if _video_cleanup_stop.wait(VIDEO_CLEANUP_INTERVAL):
            break


def start_video_cleanup():
    _video_cleanup_stop.clear()
    thread = threading.Thread(target=_video_cleanup_loop, daemon=True, name="video-cleanup")
    thread.start()
    return thread


def stop_video_cleanup():
    _video_cleanup_stop.set()

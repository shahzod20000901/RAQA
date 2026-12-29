"""Umumiy sozlamalar, fayl yo'llari va yordamchi funksiyalar."""

from __future__ import annotations

import json
import os
import re
import tempfile
from typing import Any
from urllib.parse import quote, unquote, urlsplit

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

MODEL_DIR = os.path.join(BASE_DIR, "models")
UPLOAD_MODEL_DIR = os.path.join(MODEL_DIR, "uploads")
UPLOAD_AUDIO_DIR = os.path.join(BASE_DIR, "uploads", "audio")
HISTORY_DIR = os.path.join(BASE_DIR, "history")
SNAPSHOT_DIR = os.path.join(HISTORY_DIR, "snapshots")
STATIC_DIR = os.path.join(BASE_DIR, "static")

CAMERAS_FILE = os.path.join(BASE_DIR, "cameras.json")
GROUPS_FILE = os.path.join(BASE_DIR, "groups.json")
MODELS_FILE = os.path.join(BASE_DIR, "models.json")
USERS_FILE = os.path.join(BASE_DIR, "users.json")
AUDIO_FILE = os.path.join(BASE_DIR, "audio.json")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
EVENTS_FILE = os.path.join(HISTORY_DIR, "events.json")

# Video recording
VIDEO_DIR = os.path.join(HISTORY_DIR, "videos")
EVENT_VIDEO_DURATION = float(os.environ.get("EVENT_VIDEO_DURATION", "7"))
EVENT_VIDEO_FPS = float(os.environ.get("EVENT_VIDEO_FPS", "25"))
EVENT_VIDEO_RETENTION_DAYS = float(os.environ.get("EVENT_VIDEO_RETENTION_DAYS", "10"))
VIDEO_CLEANUP_INTERVAL = float(os.environ.get("VIDEO_CLEANUP_INTERVAL", "3600"))
VIDEO_RULES = None  # None = barcha alert turlari uchun video yoziladi

# Webhooks (tashqi tizimlarga xabar berish)
WEBHOOK_COOLDOWN = float(os.environ.get("WEBHOOK_COOLDOWN", "30"))
WEBHOOK_TIMEOUT = float(os.environ.get("WEBHOOK_TIMEOUT", "5"))
MAX_WEBHOOKS_PER_MODEL = 30

# Tashqi tizim ko'radigan manzillar (klip va jonli oqim)
SERVER_PORT = int(os.environ.get("PORT", "8000"))
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip()
PUBLIC_MEDIA_TOKEN = os.environ.get("PUBLIC_MEDIA_TOKEN", "").strip()

for _directory in (
    MODEL_DIR,
    UPLOAD_MODEL_DIR,
    UPLOAD_AUDIO_DIR,
    HISTORY_DIR,
    SNAPSHOT_DIR,
    STATIC_DIR,
    VIDEO_DIR,
):
    os.makedirs(_directory, exist_ok=True)

# --- detection / stream ---
DEVICE = None  # model_registry tomonidan aniqlanadi
STREAM_WIDTH = int(os.environ.get("STREAM_WIDTH", "1280"))
# Uzoq obyekt rejimi yoqilganda kadr shu kenglikkacha saqlanadi (downscale kamroq
# bo'ladi), shunda tiled inference kichik obyektlarni ham topa oladi.
STREAM_WIDTH_FAR = int(os.environ.get("STREAM_WIDTH_FAR", "1920"))
JPEG_QUALITY = int(os.environ.get("JPEG_QUALITY", "82"))
DEFAULT_CONF = float(os.environ.get("DEFAULT_CONF", "0.25"))
INFER_IMGSZ = int(os.environ.get("INFER_IMGSZ", "640"))

# --- uzoq (kichik) obyektlarni aniqlash ---
# Kadr grid bo'laklarga bo'linadi (2x2 yoki 3x3) va har bir bo'lak alohida
# tahlil qilinadi. Bu uzoqdagi kichik obyektlarni ham aniqlash imkonini beradi.
TILE_OVERLAP = float(os.environ.get("TILE_OVERLAP", "0.15"))
TILE_NMS_IOU = float(os.environ.get("TILE_NMS_IOU", "0.5"))
IMG_SIZE_OPTIONS = (640, 960, 1280)
TILING_GRID_OPTIONS = (0, 2, 3)

# --- Hikvision ---
HIKVISION_CHANNEL = os.environ.get("HIKVISION_CHANNEL", "101")
HIKVISION_PORT = int(os.environ.get("HIKVISION_PORT", "554"))

# --- auth ---
SESSION_COOKIE = "raqa_session"
SESSION_TTL = int(os.environ.get("SESSION_TTL", str(12 * 3600)))
DEFAULT_ADMIN_USER = os.environ.get("SUPERADMIN_USERNAME", "admin")
DEFAULT_ADMIN_PASSWORD = os.environ.get("SUPERADMIN_PASSWORD", "admin123")
DEFAULT_VIEWER_USER = os.environ.get("VIEWER_USERNAME", "viewer")
DEFAULT_VIEWER_PASSWORD = os.environ.get("VIEWER_PASSWORD", "viewer123")

# --- alerts ---
MAX_EVENTS = 500
ALERT_GRACE = 0.9  # class shu vaqt ichida ko'rilsa, uzluksiz hisoblanadi
ALERT_TICK = 0.4
MAX_AUDIO_BYTES = 15 * 1024 * 1024
ALLOWED_AUDIO_EXT = {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".webm"}

# RTSP ffmpeg opsiyalari cameras.py _open_capture ichida faqat RTSP ochilishda
# qo'llanadi (fayllar uchun nobuffer/low_delay o'qishni buzadi).


# ---------------------------------------------------------------------------
# JSON helpers
# ---------------------------------------------------------------------------

def load_json(path: str, default: Any):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def save_json(path: str, data: Any, mode: int = 0o600):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory or None, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Class helpers
# ---------------------------------------------------------------------------

CLASS_LABELS = {
    "fire": "OLOV",
    "smoke": "TUTUN",
    "other": "BOSHQA",
    "kaskasiz": "KASKASIZ",
    "kaska": "KASKA",
    "person": "ODAM",
    "odam": "ODAM",
    "helmet": "KASKA",
    "no_helmet": "KASKASIZ",
    "hardhat": "KASKA",
}

CLASS_COLORS = {
    "fire": (0, 0, 255),
    "smoke": (0, 165, 255),
    "other": (150, 150, 150),
    "kaskasiz": (0, 0, 255),
    "kaska": (0, 210, 120),
    "person": (56, 225, 255),
    "odam": (56, 225, 255),
    "no_helmet": (0, 0, 255),
    "helmet": (0, 210, 120),
}

NO_HELMET_ALIASES = {
    "kaskasiz",
    "no_helmet",
    "nohelmet",
    "no-helmet",
    "without_helmet",
    "helmet_off",
    "no_hardhat",
    "hardhat_off",
    "kaska_yoq",
}

PERSON_ALIASES = {"person", "odam", "people", "human", "insan"}
FIRE_ALIASES = {"fire", "olov", "flame", "yongin", "yong'in"}
SMOKE_ALIASES = {"smoke", "tutun", "duman"}
HELMET_ON_ALIASES = {"kaska", "helmet", "hardhat"}
SKIP_ALERT_CLASSES = {"other", "boshqa"} | HELMET_ON_ALIASES

RULE_ALIAS_MAP = (
    ("fire", FIRE_ALIASES),
    ("smoke", SMOKE_ALIASES),
    ("no_helmet", NO_HELMET_ALIASES),
    ("person_count", PERSON_ALIASES),
)


def norm_class(name: str) -> str:
    return str(name).strip().lower().replace("-", "_").replace(" ", "_")


def class_label(name: str) -> str:
    key = norm_class(name)
    return CLASS_LABELS.get(key, str(name).upper())


def class_color(name: str):
    key = norm_class(name)
    return CLASS_COLORS.get(key, (0, 255, 0))


def label_for_rule(rule: str) -> str:
    return {
        "fire": "Yong'in",
        "smoke": "Tutun",
        "no_helmet": "Kaskasiz",
        "person_count": "Odam soni",
    }.get(rule, class_label(rule))


def rules_for_classes(classes: list[str] | tuple[str, ...] | None) -> list[str]:
    """Model classlaridan shu model yuborishi mumkin bo'lgan alert qoidalari."""
    norms = {norm_class(item) for item in (classes or []) if str(item).strip()}
    rules: list[str] = []
    mapped: set[str] = set()
    for rule, aliases in RULE_ALIAS_MAP:
        if norms & aliases:
            rules.append(rule)
            mapped |= set(aliases)
    for name in sorted(norms):
        if name in mapped or name in SKIP_ALERT_CLASSES:
            continue
        rules.append(name)
    return rules


# ---------------------------------------------------------------------------
# Source helpers
# ---------------------------------------------------------------------------

def mask_source(source: str) -> str:
    if not isinstance(source, str):
        return str(source)
    return re.sub(r"^(\w+://[^:/@\s]+:)([^@\s]+)(@)", r"\1••••\3", source, count=1)


def source_details(source: str) -> dict[str, Any]:
    if not isinstance(source, str) or not source.lower().startswith(("rtsp://", "rtmp://", "http://", "https://")):
        return {}
    try:
        parts = urlsplit(source)
        channel = parts.path.rstrip("/").split("/")[-1] if parts.path else ""
        return {
            "host": parts.hostname or "",
            "port": parts.port or (HIKVISION_PORT if source.lower().startswith("rtsp://") else 80),
            "username": unquote(parts.username or "") if parts.username else "",
            "channel": channel if channel.isdigit() else "101",
            "password": unquote(parts.password or "") if parts.password else "",
            "path": parts.path or "",
        }
    except Exception:
        return {}


def source_label(source: str) -> str:
    src = str(source).strip()
    if src.isdigit():
        return f"USB kamera #{src}"
    low = src.lower()
    if low.startswith("rtsp://"):
        if "/streaming/channels/" in low:
            return "Hikvision"
        return "RTSP kamera"
    if low.startswith("http://") or low.startswith("https://"):
        return "HTTP stream"
    return "Video / fayl"


def normalize_source(source: str):
    source = str(source).strip()
    if source.isdigit():
        return int(source)
    return source


def build_hikvision_source(
    ip: str,
    username: str,
    password: str,
    channel: str = HIKVISION_CHANNEL,
    port: int = HIKVISION_PORT,
) -> str:
    raw = (ip or "").strip()
    if not raw:
        raise ValueError("IP manzil kiritilmagan")

    if "://" in raw:
        raw = raw.split("://", 1)[1]
    raw = raw.split("/", 1)[0].strip()
    if "@" in raw:
        raw = raw.rsplit("@", 1)[1]

    host = raw
    final_port = port
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            raise ValueError("IP manzil noto'g'ri")
        host = raw[1:end]
        rest = raw[end + 1:]
        if rest.startswith(":") and rest[1:].isdigit():
            final_port = int(rest[1:])
    elif ":" in raw:
        maybe_host, maybe_port = raw.rsplit(":", 1)
        if maybe_port.isdigit():
            host, final_port = maybe_host, int(maybe_port)
        else:
            raise ValueError("IP manzil noto'g'ri")

    host = host.strip()
    if not host or any(ch in host for ch in " /\\"):
        raise ValueError("IP manzil noto'g'ri")

    user = (username or "").strip() or "admin"
    pwd = password or ""
    if not pwd:
        raise ValueError("Parol kiritilmagan")
    if not (1 <= final_port <= 65535):
        raise ValueError("Port noto'g'ri")

    return (
        f"rtsp://{quote(user, safe='')}:{quote(pwd, safe='')}"
        f"@{host}:{final_port}/Streaming/Channels/{channel}"
    )


def safe_filename(name: str, fallback: str = "file") -> str:
    base = os.path.basename(name or "").strip()
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base)
    return base or fallback

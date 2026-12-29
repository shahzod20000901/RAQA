"""Foydalanuvchi yuklagan ovozli signallar."""

from __future__ import annotations

import os
import time
import uuid
from typing import Any, Optional

from config import (
    ALLOWED_AUDIO_EXT,
    AUDIO_FILE,
    MAX_AUDIO_BYTES,
    UPLOAD_AUDIO_DIR,
    load_json,
    safe_filename,
    save_json,
)

MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".webm": "audio/webm",
}


class AudioStore:
    def __init__(self, path: str):
        self.path = path
        self.items: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self):
        data = load_json(self.path, [])
        if isinstance(data, dict):
            data = data.get("audio")
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("id") and item.get("filename"):
                    self.items[str(item["id"])] = item

    def _save(self):
        save_json(self.path, list(self.items.values()), mode=0o600)

    def list(self) -> list[dict[str, Any]]:
        return [
            {
                "id": item["id"],
                "name": item.get("name") or item.get("filename"),
                "filename": item.get("filename"),
                "mime": item.get("mime") or "audio/mpeg",
                "size": item.get("size", 0),
                "url": f"/api/audio/{item['id']}/file",
                "created_at": item.get("created_at"),
            }
            for item in self.items.values()
        ]

    def get(self, audio_id: str) -> Optional[dict[str, Any]]:
        item = self.items.get(audio_id)
        if not item:
            return None
        return {
            "id": item["id"],
            "name": item.get("name") or item.get("filename"),
            "filename": item.get("filename"),
            "path": os.path.join(UPLOAD_AUDIO_DIR, item["filename"]),
            "mime": item.get("mime") or "audio/mpeg",
            "url": f"/api/audio/{item['id']}/file",
            "size": item.get("size", 0),
            "created_at": item.get("created_at"),
        }

    def add(self, filename: str, data: bytes, name: str = "") -> dict[str, Any]:
        original = safe_filename(filename, "audio.mp3")
        ext = os.path.splitext(original)[1].lower()
        if ext not in ALLOWED_AUDIO_EXT:
            allowed = ", ".join(sorted(ALLOWED_AUDIO_EXT))
            raise ValueError(f"Qo'llab-quvvatlanadigan formatlar: {allowed}")
        if not data:
            raise ValueError("Audio fayl bo'sh")
        if len(data) > MAX_AUDIO_BYTES:
            raise ValueError("Audio fayl 15 MB dan oshmasligi kerak")

        audio_id = uuid.uuid4().hex[:12]
        stored = f"{audio_id}{ext}"
        os.makedirs(UPLOAD_AUDIO_DIR, exist_ok=True)
        target = os.path.join(UPLOAD_AUDIO_DIR, stored)
        with open(target, "wb") as fh:
            fh.write(data)

        item = {
            "id": audio_id,
            "name": (name or original).strip()[:120],
            "filename": stored,
            "original_name": original,
            "mime": MIME_TYPES.get(ext, "audio/mpeg"),
            "size": len(data),
            "created_at": time.time(),
        }
        self.items[audio_id] = item
        self._save()
        return self.get(audio_id)

    def delete(self, audio_id: str) -> bool:
        item = self.items.pop(audio_id, None)
        if not item:
            return False
        self._save()
        path = os.path.join(UPLOAD_AUDIO_DIR, item["filename"])
        if os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass
        return True


AUDIO = AudioStore(AUDIO_FILE)

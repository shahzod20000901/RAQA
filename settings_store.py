"""Detection ogohlantirish qoidalari (ovoz, davomiylik, threshold)."""

from __future__ import annotations

import threading
from typing import Any

from config import SETTINGS_FILE, class_label, label_for_rule, load_json, save_json

DEFAULT_RULES: dict[str, dict[str, Any]] = {
    "fire": {
        "label": "Yong'in",
        "enabled": True,
        "sustain": 3.0,
        "threshold": 0,
        "audio_id": None,
        "audio_ids": {},
        "priority": 100,
    },
    "smoke": {
        "label": "Tutun",
        "enabled": True,
        "sustain": 3.0,
        "threshold": 0,
        "audio_id": None,
        "audio_ids": {},
        "priority": 90,
    },
    "no_helmet": {
        "label": "Kaskasiz",
        "enabled": True,
        "sustain": 1.0,
        "threshold": 0,
        "audio_id": None,
        "audio_ids": {},
        "priority": 80,
    },
    "person_count": {
        "label": "Odam soni",
        "enabled": True,
        "sustain": 1.0,
        "threshold": 5,
        "audio_id": None,
        "audio_ids": {},
        "priority": 70,
    },
}


def _blank_rule(key: str) -> dict[str, Any]:
    if key in DEFAULT_RULES:
        return dict(DEFAULT_RULES[key])
    return {
        "label": label_for_rule(key) if key else class_label(key),
        "enabled": True,
        "sustain": 1.0,
        "threshold": 0,
        "audio_id": None,
        "audio_ids": {},
        "priority": 50,
    }


class AlertSettings:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.rules: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self):
        data = load_json(self.path, {})
        stored = data.get("rules") if isinstance(data, dict) else None
        keys = list(DEFAULT_RULES)
        if isinstance(stored, dict):
            for key in stored:
                if key not in keys:
                    keys.append(str(key))
        for rule in keys:
            default = _blank_rule(rule)
            item = dict(default)
            if isinstance(stored, dict) and isinstance(stored.get(rule), dict):
                item.update(stored[rule])
            item["label"] = default["label"]
            if "audio_ids" not in item or not isinstance(item.get("audio_ids"), dict):
                item["audio_ids"] = {}
            self.rules[rule] = item

    def _save(self):
        save_json(self.path, {"rules": self.rules}, mode=0o600)

    def get(self) -> dict[str, dict[str, Any]]:
        with self.lock:
            return {rule: dict(value) for rule, value in self.rules.items()}

    def set_rules(self, incoming: dict[str, Any]) -> dict[str, dict[str, Any]]:
        if not isinstance(incoming, dict):
            raise ValueError("rules obyekt bo'lishi kerak")
        with self.lock:
            for rule, values in incoming.items():
                if not isinstance(values, dict) or not str(rule).strip():
                    continue
                rule_key = str(rule).strip()
                if rule_key not in self.rules:
                    self.rules[rule_key] = _blank_rule(rule_key)
                current = self.rules[rule_key]
                if "enabled" in values:
                    current["enabled"] = bool(values["enabled"])
                if "sustain" in values:
                    current["sustain"] = max(0.0, min(60.0, float(values["sustain"])))
                if "threshold" in values:
                    current["threshold"] = max(1, min(1000, int(values["threshold"])))
                if "priority" in values:
                    current["priority"] = max(0, min(1000, int(values["priority"])))
                if "audio_id" in values:
                    audio_id = values["audio_id"]
                    current["audio_id"] = str(audio_id) if audio_id else None
                if "audio_ids" in values and isinstance(values["audio_ids"], dict):
                    cleaned: dict[str, str] = {}
                    for model_id, audio_id in values["audio_ids"].items():
                        if audio_id:
                            cleaned[str(model_id)] = str(audio_id)
                    current["audio_ids"] = cleaned
            self._save()
            return self.get()


SETTINGS = AlertSettings(SETTINGS_FILE)

"""Kamera guruhlari: ierarxik daraxt, saqlash va tekshiruv."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Optional

from config import GROUPS_FILE, load_json, save_json

_UNSET = object()
MAX_GROUP_NAME = 80
DEFAULT_GROUP_NAME = "Asosiy"


class GroupStore:
    """Guruhlar `groups.json` faylida saqlanadi.

    Har bir guruhda `parent_id` bo'lishi mumkin — shu bilan
    ``Bosh sahifa -> ota guruh -> guruh -> kameralar`` ierarxiyasi yasaladi.
    """

    def __init__(self, path: str = GROUPS_FILE):
        self.path = path
        self.lock = threading.RLock()
        self.groups: dict[str, dict[str, Any]] = {}
        self.load()

    # -- persistence -------------------------------------------------------

    def load(self) -> list[dict[str, Any]]:
        data = load_json(self.path, [])
        groups: dict[str, dict[str, Any]] = {}
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                gid = str(item.get("id") or uuid.uuid4().hex[:8])
                name = " ".join(str(item.get("name") or "").split())
                if not name:
                    continue
                parent = str(item.get("parent_id") or "").strip() or None
                groups[gid] = {
                    "id": gid,
                    "name": name[:MAX_GROUP_NAME],
                    "parent_id": parent,
                    "created_at": float(item.get("created_at") or time.time()),
                }
        # Ota guruhi topilmagan guruhlarni ildizga chiqaramiz.
        for group in groups.values():
            if group.get("parent_id") and group["parent_id"] not in groups:
                group["parent_id"] = None
        with self.lock:
            self.groups = groups
        self._break_cycles()
        return self.list()

    def _break_cycles(self) -> None:
        with self.lock:
            for gid, group in self.groups.items():
                seen = {gid}
                parent = group.get("parent_id")
                while parent:
                    if parent in seen:
                        group["parent_id"] = None
                        break
                    seen.add(parent)
                    parent = self.groups.get(parent, {}).get("parent_id")

    def save(self) -> None:
        with self.lock:
            items = sorted(
                self.groups.values(),
                key=lambda item: (
                    float(item.get("created_at") or 0),
                    str(item.get("name") or "").casefold(),
                ),
            )
            payload = [dict(item) for item in items]
        save_json(self.path, payload, mode=0o600)

    # -- reading -----------------------------------------------------------

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            items = sorted(
                self.groups.values(),
                key=lambda item: (
                    float(item.get("created_at") or 0),
                    str(item.get("name") or "").casefold(),
                ),
            )
            return [dict(item) for item in items]

    def get(self, group_id: str) -> dict[str, Any]:
        gid = str(group_id)
        with self.lock:
            item = self.groups.get(gid)
        if not item:
            raise KeyError(group_id)
        return dict(item)

    def exists(self, group_id: Optional[str]) -> bool:
        if not group_id:
            return False
        with self.lock:
            return str(group_id) in self.groups

    def default_id(self) -> Optional[str]:
        groups = self.list()
        return groups[0]["id"] if groups else None

    def ensure_default(self, name: str = DEFAULT_GROUP_NAME) -> Optional[dict[str, Any]]:
        with self.lock:
            if self.groups:
                return None
        return self.add(name)

    def descendant_ids(self, group_id: str) -> list[str]:
        gid = str(group_id)
        with self.lock:
            items = list(self.groups.values())
        children: dict[Optional[str], list[str]] = {}
        for item in items:
            children.setdefault(item.get("parent_id"), []).append(item["id"])
        result: list[str] = []
        stack = list(children.get(gid, []))
        while stack:
            current = stack.pop()
            if current in result:
                continue
            result.append(current)
            stack.extend(children.get(current, []))
        return result

    # -- validation --------------------------------------------------------

    def _clean_name(self, name: Any) -> str:
        value = " ".join(str(name or "").split())
        if not value:
            raise ValueError("Guruh nomi kiritilmagan")
        if len(value) > MAX_GROUP_NAME:
            raise ValueError(f"Guruh nomi {MAX_GROUP_NAME} belgidan oshmasligi kerak")
        return value

    def _clean_parent(
        self, parent_id: Optional[str], group_id: Optional[str] = None
    ) -> Optional[str]:
        parent = str(parent_id or "").strip() or None
        if parent is None:
            return None
        if not self.exists(parent):
            raise ValueError("Ota guruh topilmadi")
        if group_id and parent == str(group_id):
            raise ValueError("Guruhni o'zini ota guruh qilib bo'lmaydi")
        if group_id and parent in self.descendant_ids(str(group_id)):
            raise ValueError("Guruhni o'z avlodiga biriktirib bo'lmaydi")
        return parent

    def _name_taken(self, name: str, exclude: Optional[str] = None) -> bool:
        with self.lock:
            return any(
                item["id"] != exclude
                and str(item.get("name") or "").casefold() == name.casefold()
                for item in self.groups.values()
            )

    # -- CRUD --------------------------------------------------------------

    def add(self, name: Any, parent_id: Optional[str] = None) -> dict[str, Any]:
        clean = self._clean_name(name)
        parent = self._clean_parent(parent_id)
        if self._name_taken(clean):
            raise ValueError("Bunday nomli guruh allaqachon mavjud")
        group = {
            "id": uuid.uuid4().hex[:8],
            "name": clean,
            "parent_id": parent,
            "created_at": time.time(),
        }
        with self.lock:
            self.groups[group["id"]] = group
        self.save()
        return dict(group)

    def update(
        self,
        group_id: str,
        name: Any = _UNSET,
        parent_id: Any = _UNSET,
    ) -> dict[str, Any]:
        gid = str(group_id)
        with self.lock:
            group = self.groups.get(gid)
        if not group:
            raise KeyError(group_id)

        new_name = group["name"] if name is _UNSET else self._clean_name(name)
        new_parent = (
            group.get("parent_id")
            if parent_id is _UNSET
            else self._clean_parent(parent_id, gid)
        )
        if self._name_taken(new_name, exclude=gid):
            raise ValueError("Bunday nomli guruh allaqachon mavjud")

        with self.lock:
            updated = dict(group)
            updated["name"] = new_name
            updated["parent_id"] = new_parent
            self.groups[gid] = updated
        self.save()
        return dict(updated)

    def delete(self, group_id: str) -> Optional[dict[str, Any]]:
        """Guruhni o'chiradi. Bolalari ota guruhga, kameralari ham shu joyga o'tadi."""
        gid = str(group_id)
        with self.lock:
            group = self.groups.get(gid)
            if not group:
                return None
            parent = group.get("parent_id")
            self.groups.pop(gid, None)
            for item in self.groups.values():
                if item.get("parent_id") == gid:
                    item["parent_id"] = parent
        self.save()
        result = dict(group)
        result["fallback_parent_id"] = parent
        return result


GROUPS = GroupStore()

"""Foydalanuvchilar, sessiyalar va rol asosidagi ruxsatlar."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import Any, Optional

from fastapi import Depends, HTTPException, Request

from config import (
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_ADMIN_USER,
    DEFAULT_VIEWER_PASSWORD,
    DEFAULT_VIEWER_USER,
    SESSION_COOKIE,
    SESSION_TTL,
    USERS_FILE,
    load_json,
    save_json,
)

PBKDF2_ITERATIONS = 220_000


def _hash_password(password: str, salt_hex: Optional[str] = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return salt.hex(), digest.hex()


def _verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    _, candidate = _hash_password(password, salt_hex)
    return hmac.compare_digest(candidate, hash_hex)


class UserStore:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.users: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self):
        data = load_json(self.path, None)
        if isinstance(data, dict) and isinstance(data.get("users"), list):
            for user in data["users"]:
                username = str(user.get("username", "")).strip()
                if username and user.get("salt") and user.get("hash"):
                    self.users[username] = {
                        "username": username,
                        "name": str(user.get("name") or username),
                        "role": user.get("role")
                        if user.get("role") in ("superadmin", "viewer")
                        else "viewer",
                        "salt": str(user["salt"]),
                        "hash": str(user["hash"]),
                        "created_at": float(user.get("created_at") or time.time()),
                    }
        if not self.users:
            self._create_defaults()
        else:
            self._ensure_defaults()

    def _create_defaults(self):
        self._add_locked(
            DEFAULT_ADMIN_USER,
            DEFAULT_ADMIN_PASSWORD,
            "superadmin",
            "Superadmin",
        )
        self._add_locked(
            DEFAULT_VIEWER_USER,
            DEFAULT_VIEWER_PASSWORD,
            "viewer",
            "Kuzatuvchi",
        )
        self._save()

    def _ensure_defaults(self):
        # Default superadmin o'chirib yuborilgan bo'lsa, kirish imkoni qolmasin
        if not any(u["role"] == "superadmin" for u in self.users.values()):
            self._add_locked(
                DEFAULT_ADMIN_USER,
                DEFAULT_ADMIN_PASSWORD,
                "superadmin",
                "Superadmin",
            )
            self._save()

    def _save(self):
        payload = {"users": list(self.users.values())}
        save_json(self.path, payload, mode=0o600)

    def _add_locked(self, username: str, password: str, role: str, name: str):
        salt, digest = _hash_password(password)
        self.users[username] = {
            "username": username,
            "name": name,
            "role": role,
            "salt": salt,
            "hash": digest,
            "created_at": time.time(),
        }

    def _public(self, user: dict[str, Any]) -> dict[str, Any]:
        return {
            "username": user["username"],
            "name": user.get("name") or user["username"],
            "role": user["role"],
            "created_at": user.get("created_at"),
        }

    def authenticate(self, username: str, password: str) -> Optional[dict[str, Any]]:
        with self.lock:
            user = self.users.get(username.strip())
            if not user:
                return None
            if not _verify_password(password, user["salt"], user["hash"]):
                return None
            return self._public(user)

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            return [self._public(u) for u in self.users.values()]

    def get(self, username: str) -> Optional[dict[str, Any]]:
        with self.lock:
            user = self.users.get(username)
            return self._public(user) if user else None

    def add(self, username: str, password: str, role: str, name: str = "") -> dict[str, Any]:
        username = username.strip()
        if not username:
            raise ValueError("Login bo'sh bo'lmasligi kerak")
        if len(password) < 4:
            raise ValueError("Parol kamida 4 belgidan iborat bo'lsin")
        if role not in ("superadmin", "viewer"):
            raise ValueError("Rol noto'g'ri")
        with self.lock:
            if username in self.users:
                raise ValueError("Bu login allaqachon mavjud")
            self._add_locked(username, password, role, name.strip() or username)
            self._save()
            return self._public(self.users[username])

    def delete(self, username: str) -> bool:
        with self.lock:
            if username not in self.users:
                return False
            if self.users[username]["role"] == "superadmin":
                admins = [u for u in self.users.values() if u["role"] == "superadmin"]
                if len(admins) <= 1:
                    raise ValueError("Oxirgi superadminni o'chirib bo'lmaydi")
            self.users.pop(username, None)
            self._save()
            return True

    def change_password(self, username: str, new_password: str) -> bool:
        if len(new_password) < 4:
            raise ValueError("Yangi parol kamida 4 belgidan iborat bo'lsin")
        with self.lock:
            user = self.users.get(username)
            if not user:
                return False
            salt, digest = _hash_password(new_password)
            user["salt"] = salt
            user["hash"] = digest
            self._save()
            return True


class SessionStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.sessions: dict[str, dict[str, Any]] = {}

    def _purge(self):
        now = time.time()
        expired = [token for token, data in self.sessions.items() if data["expires"] < now]
        for token in expired:
            self.sessions.pop(token, None)

    def create(self, user: dict[str, Any]) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            self._purge()
            self.sessions[token] = {
                "username": user["username"],
                "role": user["role"],
                "name": user.get("name") or user["username"],
                "expires": time.time() + SESSION_TTL,
            }
        return token

    def get(self, token: Optional[str]) -> Optional[dict[str, Any]]:
        if not token:
            return None
        with self.lock:
            self._purge()
            data = self.sessions.get(token)
            if not data:
                return None
            return {
                "username": data["username"],
                "role": data["role"],
                "name": data.get("name") or data["username"],
            }

    def delete(self, token: Optional[str]):
        if not token:
            return
        with self.lock:
            self.sessions.pop(token, None)

    def delete_user_sessions(self, username: str):
        with self.lock:
            for token in [t for t, s in self.sessions.items() if s["username"] == username]:
                self.sessions.pop(token, None)


USERS = UserStore(USERS_FILE)
SESSIONS = SessionStore()


def get_current_user(request: Request) -> dict[str, Any]:
    user = SESSIONS.get(request.cookies.get(SESSION_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail="Avtorizatsiya talab qilinadi")
    return user


def require_admin(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if user.get("role") != "superadmin":
        raise HTTPException(status_code=403, detail="Bu amal uchun superadmin huquqi kerak")
    return user


def set_session_cookie(response, token: str):
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_TTL,
        httponly=True,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response):
    response.delete_cookie(SESSION_COOKIE, path="/")

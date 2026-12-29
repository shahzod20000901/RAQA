"""Hodisalarni tashqi tizimlarga (crowded_people uslubidagi webhook) yuborish.

Payload tashqi tizim kutadigan ko'rinishda:
    {"url": "<7 soniyalik klip URL>", "message": "<kamera IP>",
     "cameraId": "<jonli oqim URL>", "status": "<olov|olomon>"}

Olov/tutun hodisasida status "olov", odam to'planishi chegaradan oshsa
"olomon" yuboriladi. Har bir model uchun URL, bazaviy manzil, status
qiymatlari, cooldown, timeout, message va qo'shimcha fieldlar frontenddan
dinamik sozlanadi.
"""

from __future__ import annotations

import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import (
    PUBLIC_BASE_URL,
    PUBLIC_MEDIA_TOKEN,
    SERVER_PORT,
    WEBHOOK_COOLDOWN,
    WEBHOOK_TIMEOUT,
)
from model_registry import MODELS

_throttle: dict[tuple[str, str], float] = {}
_throttle_lock = threading.Lock()


def _local_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except OSError:
        return "127.0.0.1"


def _public_base(webhook: dict[str, Any]) -> str:
    base = str(webhook.get("base_url") or "").strip().rstrip("/")
    if not base:
        base = PUBLIC_BASE_URL.rstrip("/")
    if not base:
        base = f"http://{_local_ip()}:{SERVER_PORT}"
    if "://" not in base:
        base = "http://" + base
    return base.rstrip("/")


def _with_media_token(url: str) -> str:
    if not PUBLIC_MEDIA_TOKEN:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}token={urllib.parse.quote(PUBLIC_MEDIA_TOKEN, safe='')}"


def _media_url(webhook: dict[str, Any], path: str) -> str:
    return _with_media_token(f"{_public_base(webhook)}{path}")


def _clip_url(webhook: dict[str, Any], filename: str) -> str:
    if not filename:
        return ""
    return _media_url(webhook, f"/clips/{urllib.parse.quote(str(filename), safe='')}")


def _camera_url(webhook: dict[str, Any], cam_id: str) -> str:
    if not cam_id:
        return ""
    return _media_url(webhook, f"/stream/{urllib.parse.quote(str(cam_id), safe='')}")


def _fill(template: str, values: dict[str, Any]) -> str:
    text = str(template)
    for key, value in values.items():
        text = text.replace("{" + key + "}", str(value))
    return text


FIRE_RULES = {"fire", "smoke"}


def _status_value(webhook: dict[str, Any], rule: str) -> Any:
    if rule in FIRE_RULES:
        return str(webhook.get("status_fire") or "").strip() or "olov"
    if rule == "person_count":
        return str(webhook.get("status_crowd") or "").strip() or "olomon"
    status = webhook.get("status", 1)
    if isinstance(status, bool):
        return int(status)
    return status if isinstance(status, (int, float)) else (str(status).strip() or 1)


def _build_payload(
    webhook: dict[str, Any],
    cam: dict[str, Any],
    event: dict[str, Any],
    clip_name: str | None,
    rule: str,
) -> dict[str, Any]:
    cam_id = str(event.get("cam_id") or cam.get("id") or "")
    values = {
        "ip": str(cam.get("ip") or ""),
        "name": str(event.get("cam_name") or cam.get("name") or cam_id),
        "cam_id": cam_id,
        "model_id": str(event.get("model_id") or cam.get("model_id") or ""),
        "rule": str(event.get("type") or ""),
        "count": int(event.get("count") or 0),
    }
    message_template = str(webhook.get("message") or "").strip()
    if message_template:
        message = _fill(message_template, values)
    else:
        message = values["ip"] or values["name"]

    payload = {
        "url": _clip_url(webhook, clip_name or str(event.get("video") or "")),
        "message": message,
        "cameraId": _camera_url(webhook, cam_id),
        "status": _status_value(webhook, rule),
    }
    payload.update(webhook.get("fields") or {})
    return payload


def _send(webhook: dict[str, Any], payload: dict[str, Any]) -> None:
    url = str(webhook.get("url") or "").strip()
    if not url:
        return
    method = str(webhook.get("method") or "POST").upper()
    headers = {"User-Agent": "RAQA/2.0"}
    headers.update({str(k): str(v) for k, v in (webhook.get("headers") or {}).items()})
    data: bytes | None = None
    if method == "GET":
        query = urllib.parse.urlencode(
            {
                key: value
                if isinstance(value, (str, int, float, bool))
                else json.dumps(value, ensure_ascii=False)
                for key, value in payload.items()
            }
        )
        url = f"{url}{'&' if '?' in url else '?'}{query}"
    else:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")

    context = None
    if not webhook.get("verify_ssl", False):
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    timeout = float(webhook.get("timeout") or WEBHOOK_TIMEOUT)
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            response.read(1024)
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(4096).decode("utf-8", "replace").strip()
        except Exception:
            detail = ""
        print(f"[webhook] HTTP {exc.code} ({url}): {detail or exc.reason}")
        print(f"[webhook] yuborilgan payload: {json.dumps(payload, ensure_ascii=False)}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        print(f"[webhook] yuborish xatosi ({url}): {exc}")
        print(f"[webhook] yuborilgan payload: {json.dumps(payload, ensure_ascii=False)}")


def notify_event(
    cam: dict[str, Any],
    event: dict[str, Any],
    clip_name: str | None = None,
) -> None:
    """Tasdiqlangan hodisani modelning webhooklariga yuborish."""
    model_id = str(event.get("model_id") or cam.get("model_id") or "")
    if not model_id or not MODELS.exists(model_id):
        return
    webhooks = [
        webhook
        for webhook in (MODELS.meta(model_id).get("webhooks") or [])
        if webhook.get("enabled", True) and webhook.get("url")
    ]
    if not webhooks:
        return

    cam_id = str(event.get("cam_id") or cam.get("id") or "")
    rule = str(event.get("type") or "")
    now = time.time()
    for webhook in webhooks:
        rules = webhook.get("rules") or []
        if rules and rule not in rules:
            continue
        key = (str(webhook.get("id") or ""), cam_id)
        cooldown = float(webhook.get("cooldown") if webhook.get("cooldown") is not None else WEBHOOK_COOLDOWN)
        with _throttle_lock:
            if now - _throttle.get(key, 0.0) < cooldown:
                continue
            _throttle[key] = now
            if len(_throttle) > 2000:
                cutoff = now - 86400.0
                for old_key in [k for k, sent_at in _throttle.items() if sent_at < cutoff]:
                    _throttle.pop(old_key, None)

        payload = _build_payload(webhook, cam, event, clip_name, rule)
        threading.Thread(
            target=_send,
            args=(dict(webhook), payload),
            daemon=True,
            name=f"webhook-{webhook.get('id', '')}",
        ).start()

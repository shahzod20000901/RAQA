"""RAQA — realtime yong'in, tutun, kaska va odam aniqlash platformasi."""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from contextlib import asynccontextmanager
from typing import Any, Optional, Union

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from alerts import ALERTS, EVENTS, start_video_cleanup, stop_video_cleanup
from audio_store import AUDIO
from auth import (
    SESSIONS,
    USERS,
    clear_session_cookie,
    get_current_user,
    require_admin,
    set_session_cookie,
)
from cameras import CAMERAS, placeholder_jpeg
from groups import GROUPS
from config import (
    BASE_DIR,
    DEFAULT_CONF,
    HIKVISION_CHANNEL,
    HIKVISION_PORT,
    MAX_EVENTS,
    PUBLIC_MEDIA_TOKEN,
    SESSION_COOKIE,
    SNAPSHOT_DIR,
    STATIC_DIR,
    VIDEO_DIR,
    build_hikvision_source,
    mask_source,
    source_details,
)
from model_registry import MODELS
from resources import RESOURCES
from settings_store import SETTINGS

INDEX_FILE = os.path.join(STATIC_DIR, "index.html")
LOGIN_FILE = os.path.join(STATIC_DIR, "login.html")


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("[app] ishga tushmoqda...")
    RESOURCES.start()
    CAMERAS.load()
    GROUPS.ensure_default()
    groups = GROUPS.list()
    if groups:
        # O'chirilgan guruhlarga bog'langan kameralar guruhsiz qoladi,
        # so'ng eski (guruhsiz) kameralar birinchi guruhga biriktiriladi.
        CAMERAS.sanitize_groups({group["id"] for group in groups})
        CAMERAS.assign_ungrouped(groups[0]["id"])
    start_video_cleanup()
    yield
    print("[app] to'xtatilmoqda...")
    stop_video_cleanup()
    CAMERAS.stop_all()
    RESOURCES.stop()


app = FastAPI(
    title="RAQA API",
    description=(
        "Hikvision kameralari uchun realtime yong'in, tutun, kaska va odam "
        "aniqlash platformasi. Barcha detection, kamera, model, audio, "
        "sozlama va resurs endpointlari shu yerda hujjatlashtirilgan."
    ),
    version="2.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

@app.middleware("http")
async def no_cache_api(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith(("/api/", "/static/")):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if path.startswith(("/stream/", "/clips/")):
        # Tashqi tizimlar klip/jonli oqimni o'z frontendida (iframe) ko'rsata olishi uchun
        if "x-frame-options" in response.headers:
            del response.headers["x-frame-options"]
        response.headers["Content-Security-Policy"] = "frame-ancestors *"
    else:
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
    return response


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class LoginPayload(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class CameraCreate(BaseModel):
    name: str = ""
    ip: str = ""
    username: str = ""
    password: str = ""
    channel: str = HIKVISION_CHANNEL
    port: int = HIKVISION_PORT
    source: Optional[str] = None
    conf: float = DEFAULT_CONF
    model_id: Optional[str] = None
    classes: Optional[list[str]] = None
    imgsz: Optional[int] = None
    tiling: Optional[Union[int, str]] = None
    group_id: Optional[str] = None


class CameraUpdate(BaseModel):
    name: Optional[str] = None
    ip: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    channel: Optional[str] = None
    port: Optional[int] = None
    source: Optional[str] = None
    conf: Optional[float] = None
    model_id: Optional[str] = None
    classes: Optional[list[str]] = None
    imgsz: Optional[int] = None
    tiling: Optional[Union[int, str]] = None
    group_id: Optional[str] = None


class GroupCreate(BaseModel):
    name: str = Field(..., min_length=1)
    parent_id: Optional[str] = None


class GroupUpdate(BaseModel):
    name: Optional[str] = None
    parent_id: Optional[str] = None


class ModelWebhookPayload(BaseModel):
    id: Optional[str] = None
    name: str = ""
    url: str
    method: str = "POST"
    enabled: bool = True
    base_url: str = ""
    message: str = ""
    status: Union[int, str] = 1
    status_fire: str = "olov"
    status_crowd: str = "olomon"
    timeout: float = 5.0
    cooldown: float = 30.0
    verify_ssl: bool = False
    rules: list[str] = Field(default_factory=list)
    fields: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, Any] = Field(default_factory=dict)


class ModelUpdate(BaseModel):
    webhooks: list[ModelWebhookPayload] = Field(default_factory=list)


class SettingsPayload(BaseModel):
    rules: dict[str, Any] = Field(default_factory=dict)


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "viewer"
    name: str = ""


class PasswordPayload(BaseModel):
    current_password: str
    new_password: str


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
async def index_page(request: Request):
    if not SESSIONS.get(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/login", status_code=302)
    return FileResponse(INDEX_FILE, headers={"Cache-Control": "no-store"})


@app.get("/login", include_in_schema=False)
async def login_page(request: Request):
    if SESSIONS.get(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/", status_code=302)
    return FileResponse(LOGIN_FILE, headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------------------------------------------------------------------
# Auth API
# ---------------------------------------------------------------------------

@app.post("/api/auth/login", tags=["Auth"], summary="Tizimga kirish")
def login(payload: LoginPayload, response: Response):
    user = USERS.authenticate(payload.username, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Login yoki parol noto'g'ri")
    token = SESSIONS.create(user)
    set_session_cookie(response, token)
    return {"ok": True, "user": user}


@app.post("/api/auth/logout", tags=["Auth"], summary="Tizimdan chiqish")
def logout(request: Request, response: Response):
    SESSIONS.delete(request.cookies.get(SESSION_COOKIE))
    clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/auth/me", tags=["Auth"], summary="Joriy foydalanuvchi")
def me(user: dict[str, Any] = Depends(get_current_user)):
    return {"user": user}


@app.post("/api/auth/password", tags=["Auth"], summary="O'z parolini o'zgartirish")
def change_own_password(
    payload: PasswordPayload,
    user: dict[str, Any] = Depends(get_current_user),
):
    if not USERS.authenticate(user["username"], payload.current_password):
        raise HTTPException(status_code=400, detail="Joriy parol noto'g'ri")
    try:
        USERS.change_password(user["username"], payload.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Cameras API
# ---------------------------------------------------------------------------

@app.get("/api/cameras", tags=["Kameralar"], summary="Kamera ro'yxati")
def list_cameras(request: Request, user: dict[str, Any] = Depends(get_current_user)):
    base_url = str(request.base_url).rstrip("/")
    cameras = CAMERAS.list(base_url=base_url)
    cameras.sort(key=lambda c: c.get("created_at") or 0)
    group_names = {group["id"]: group["name"] for group in GROUPS.list()}
    for camera in cameras:
        camera["group_name"] = group_names.get(camera.get("group_id") or "", "")
    online = sum(1 for c in cameras if c.get("status") == "online")
    return {
        "cameras": cameras,
        "summary": {
            "total": len(cameras),
            "online": online,
            "offline": len(cameras) - online,
        },
    }

@app.post("/api/cameras", tags=["Kameralar"], summary="Hikvision kamera qo'shish", status_code=201)
def add_camera(payload: CameraCreate, request: Request, user: dict[str, Any] = Depends(require_admin)):
    base_url = str(request.base_url).rstrip("/")
    group_id = payload.group_id or GROUPS.default_id()
    if group_id and not GROUPS.exists(group_id):
        raise HTTPException(status_code=400, detail="Tanlangan guruh topilmadi")
    try:
        source = payload.source or build_hikvision_source(
            payload.ip,
            payload.username,
            payload.password,
            payload.channel or HIKVISION_CHANNEL,
            payload.port or HIKVISION_PORT,
        )
        worker = CAMERAS.add(
            name=payload.name,
            source=source,
            conf=payload.conf,
            model_id=payload.model_id,
            classes=payload.classes,
            imgsz=payload.imgsz,
            tiling=payload.tiling,
            group_id=group_id,
        )
    except ValueError as exc:
        status = 409 if "allaqachon" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return worker.snapshot(base_url=base_url)


@app.patch("/api/cameras/{cam_id}", tags=["Kameralar"], summary="Kamera sozlamalarini tahrirlash")
def update_camera(
    cam_id: str,
    payload: CameraUpdate,
    request: Request,
    user: dict[str, Any] = Depends(require_admin),
):
    base_url = str(request.base_url).rstrip("/")
    update_kwargs: dict[str, Any] = {
        "name": payload.name,
        "source": payload.source,
        "ip": payload.ip,
        "username": payload.username,
        "password": payload.password,
        "channel": payload.channel,
        "port": payload.port,
        "conf": payload.conf,
        "model_id": payload.model_id,
        "classes": payload.classes,
        "imgsz": payload.imgsz,
        "tiling": payload.tiling,
    }
    if "group_id" in payload.model_fields_set:
        group_id = payload.group_id or None
        if group_id and not GROUPS.exists(group_id):
            raise HTTPException(status_code=400, detail="Tanlangan guruh topilmadi")
        update_kwargs["group_id"] = group_id
    try:
        worker = CAMERAS.update(cam_id, **update_kwargs)
    except KeyError:
        raise HTTPException(status_code=404, detail="Kamera topilmadi")
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return worker.snapshot(base_url=base_url)


@app.delete("/api/cameras/{cam_id}", tags=["Kameralar"], summary="Kamerani o'chirish", status_code=204)
def delete_camera(cam_id: str, user: dict[str, Any] = Depends(require_admin)):
    if not CAMERAS.delete(cam_id):
        raise HTTPException(status_code=404, detail="Kamera topilmadi")
    return None


@app.post("/api/cameras/{cam_id}/reconnect", tags=["Kameralar"], summary="Kamerani qayta ulash")
def reconnect_camera(cam_id: str, user: dict[str, Any] = Depends(require_admin)):
    try:
        worker = CAMERAS.get(cam_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Kamera topilmadi")
    worker.reconnect()
    return {"ok": True, "id": cam_id}


async def mjpeg_generator(worker):
    last_seq = -1
    last_sent = 0.0
    while not worker.is_stopped():
        seq, jpeg = worker.try_get_jpeg(last_seq)
        if jpeg is not None:
            last_seq = seq
            last_sent = time.time()
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
            continue
        if time.time() - last_sent >= 0.5:
            last_sent = time.time()
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                + placeholder_jpeg(worker.name, worker.message)
                + b"\r\n"
            )
            continue
        await asyncio.sleep(0.03)


@app.get("/api/cameras/{cam_id}/stream", tags=["Kameralar"], summary="Jonli MJPEG oqim")
def camera_stream(cam_id: str, user: dict[str, Any] = Depends(get_current_user)):
    try:
        worker = CAMERAS.get(cam_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Kamera topilmadi")
    return StreamingResponse(
        mjpeg_generator(worker),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Connection": "close",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/cameras/{cam_id}/snapshot", tags=["Kameralar"], summary="Kamera snapshot (JPEG)")
def camera_snapshot(cam_id: str, user: dict[str, Any] = Depends(get_current_user)):
    try:
        worker = CAMERAS.get(cam_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Kamera topilmadi")
    jpeg = worker.get_jpeg() or placeholder_jpeg(worker.name, worker.message)
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Camera groups API
# ---------------------------------------------------------------------------

def _group_payload(group: dict[str, Any]) -> dict[str, Any]:
    data = dict(group)
    data["camera_count"] = CAMERAS.group_counts().get(group["id"], 0)
    return data


@app.get("/api/groups", tags=["Guruhlar"], summary="Kamera guruhlari ro'yxati")
def list_groups(user: dict[str, Any] = Depends(get_current_user)):
    counts = CAMERAS.group_counts()
    groups = GROUPS.list()
    for group in groups:
        group["camera_count"] = counts.get(group["id"], 0)
    return {"groups": groups}


@app.post("/api/groups", tags=["Guruhlar"], summary="Yangi kamera guruhi", status_code=201)
def add_group(payload: GroupCreate, user: dict[str, Any] = Depends(require_admin)):
    try:
        group = GROUPS.add(payload.name, payload.parent_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _group_payload(group)


@app.patch("/api/groups/{group_id}", tags=["Guruhlar"], summary="Guruhni tahrirlash")
def update_group(
    group_id: str,
    payload: GroupUpdate,
    user: dict[str, Any] = Depends(require_admin),
):
    kwargs: dict[str, Any] = {}
    if "name" in payload.model_fields_set:
        kwargs["name"] = payload.name or ""
    if "parent_id" in payload.model_fields_set:
        kwargs["parent_id"] = payload.parent_id
    try:
        group = GROUPS.update(group_id, **kwargs)
    except KeyError:
        raise HTTPException(status_code=404, detail="Guruh topilmadi")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _group_payload(group)


@app.delete("/api/groups/{group_id}", tags=["Guruhlar"], summary="Guruhni o'chirish")
def delete_group(group_id: str, user: dict[str, Any] = Depends(require_admin)):
    group = GROUPS.delete(group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Guruh topilmadi")
    # Kameralar ota guruhga o'tadi. Ildiz guruh o'chirilganda ular ko'rinmay
    # qolmasligi uchun mavjud birinchi guruhga (yoki yangi standart guruhga)
    # biriktiriladi.
    fallback = group.get("fallback_parent_id") or GROUPS.default_id()
    if not fallback:
        fallback_group = GROUPS.ensure_default()
        fallback = fallback_group["id"] if fallback_group else None
    moved = CAMERAS.move_group(group_id, fallback)
    return {"ok": True, "moved_cameras": moved, "fallback_parent_id": fallback}


# ---------------------------------------------------------------------------
# Models API
# ---------------------------------------------------------------------------

@app.get("/api/models", tags=["Modellar"], summary="Model ro'yxati va classlari")
def list_models(user: dict[str, Any] = Depends(get_current_user)):
    return {"models": MODELS.public_list()}


@app.post("/api/models", tags=["Modellar"], summary="Yangi YOLO model yuklash", status_code=201)
async def upload_model(
    file: UploadFile = File(...),
    name: str = Form(""),
    description: str = Form(""),
    user: dict[str, Any] = Depends(require_admin),
):
    data = await file.read()
    if len(data) > 1024 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Model fayli 1 GB dan oshmasligi kerak")
    try:
        entry = await run_in_threadpool(
            MODELS.add_uploaded,
            file.filename or "model.pt",
            data,
            name,
            description,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "id": entry["id"],
        "name": entry["name"],
        "classes": entry["classes"],
        "default_classes": entry["default_classes"],
        "builtin": entry["builtin"],
    }


@app.patch("/api/models/{model_id}", tags=["Modellar"], summary="Model webhooklarini saqlash")
def update_model(
    model_id: str,
    payload: ModelUpdate,
    user: dict[str, Any] = Depends(require_admin),
):
    try:
        entry = MODELS.set_webhooks(
            model_id, [webhook.model_dump() for webhook in payload.webhooks]
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Model topilmadi")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "id": entry["id"],
        "name": entry["name"],
        "webhooks": entry.get("webhooks") or [],
    }


@app.delete("/api/models/{model_id}", tags=["Modellar"], summary="Yuklangan modelni o'chirish")
def delete_model(model_id: str, user: dict[str, Any] = Depends(require_admin)):
    try:
        deleted = MODELS.delete(model_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="Model topilmadi")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Audio API
# ---------------------------------------------------------------------------

@app.get("/api/audio", tags=["Audio signallar"], summary="Yuklangan audio ro'yxati")
def list_audio(user: dict[str, Any] = Depends(require_admin)):
    return {"audio": AUDIO.list()}


@app.post("/api/audio", tags=["Audio signallar"], summary="Audio signal yuklash", status_code=201)
async def upload_audio(
    file: UploadFile = File(...),
    name: str = Form(""),
    user: dict[str, Any] = Depends(require_admin),
):
    data = await file.read()
    try:
        item = await run_in_threadpool(AUDIO.add, file.filename or "audio.mp3", data, name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return item


@app.delete("/api/audio/{audio_id}", tags=["Audio signallar"], summary="Audio signalni o'chirish")
def delete_audio(audio_id: str, user: dict[str, Any] = Depends(require_admin)):
    if not AUDIO.delete(audio_id):
        raise HTTPException(status_code=404, detail="Audio topilmadi")
    return {"ok": True}


@app.get("/api/audio/{audio_id}/file", tags=["Audio signallar"], summary="Audio faylni eshitish")
def audio_file(audio_id: str, user: dict[str, Any] = Depends(get_current_user)):
    item = AUDIO.get(audio_id)
    if not item or not os.path.exists(item["path"]):
        raise HTTPException(status_code=404, detail="Audio fayl topilmadi")
    return FileResponse(item["path"], media_type=item["mime"], filename=item["name"])


# ---------------------------------------------------------------------------
# Settings / Alerts / Events API
# ---------------------------------------------------------------------------

@app.get("/api/settings", tags=["Sozlamalar"], summary="Alert qoidalari")
def get_settings(user: dict[str, Any] = Depends(require_admin)):
    return {"rules": SETTINGS.get(), "models": MODELS.public_list()}


@app.put("/api/settings", tags=["Sozlamalar"], summary="Alert qoidalarini saqlash")
def put_settings(payload: SettingsPayload, user: dict[str, Any] = Depends(require_admin)):
    try:
        rules = SETTINGS.set_rules(payload.rules)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    ALERTS.refresh()
    return {"rules": rules}


@app.get("/api/alerts/active", tags=["Ogohlantirishlar"], summary="Faol alertlar va audio")
def active_alerts(user: dict[str, Any] = Depends(get_current_user)):
    return {"alerts": ALERTS.active(), "server_time": time.time()}


@app.get("/api/events", tags=["Ogohlantirishlar"], summary="Hodisalar tarixi")
def list_events(
    limit: int = 100,
    q: str = "",
    event_type: str = "",
    cam_id: str = "",
    start: Optional[float] = None,
    end: Optional[float] = None,
    has_video: bool = False,
    user: dict[str, Any] = Depends(get_current_user),
):
    limit = max(1, min(500, limit))
    events = EVENTS.list(MAX_EVENTS)
    for event in events:
        if not event.get("cam_ip") and event.get("cam_id"):
            try:
                worker = CAMERAS.get(str(event["cam_id"]))
                event["cam_ip"] = source_details(worker.source).get("host", "")
            except Exception:
                event["cam_ip"] = ""

    query = q.strip().casefold()
    event_type = event_type.strip().casefold()
    cam_id = cam_id.strip()
    filtered: list[dict[str, Any]] = []
    for event in events:
        timestamp = float(event.get("timestamp") or 0)
        if start is not None and timestamp < start:
            continue
        if end is not None and timestamp >= end:
            continue
        if event_type and str(event.get("type") or "").casefold() != event_type:
            continue
        if cam_id and str(event.get("cam_id") or "") != cam_id:
            continue
        if has_video and not event.get("video"):
            continue
        if query:
            dt_str = time.strftime("%d.%m.%Y %d-%m-%Y %Y-%m-%d %H:%M:%S", time.localtime(timestamp))
            haystack = (
                " ".join(
                    str(event.get(key) or "")
                    for key in ("id", "cam_name", "cam_ip", "type", "label", "model_id", "time")
                )
                + " "
                + dt_str
            ).casefold()
            if query not in haystack:
                continue
        filtered.append(event)

    return {"events": filtered[:limit], "total": len(filtered)}


@app.delete("/api/events", tags=["Ogohlantirishlar"], summary="Hodisalar tarixini tozalash", status_code=204)
def clear_events(user: dict[str, Any] = Depends(require_admin)):
    EVENTS.clear()
    return None


def _video_media_type(filename: str) -> str:
    return "video/webm" if str(filename or "").lower().endswith(".webm") else "video/mp4"


@app.get("/api/events/{event_id}/video", tags=["Ogohlantirishlar"], summary="Hodisa 7-soniyali video")
async def event_video(event_id: str, user: dict[str, Any] = Depends(get_current_user)):
    event = EVENTS.get(event_id)
    if not event:
        raise HTTPException(status_code=404, detail="Hodisa topilmadi")
    if not event.get("video") and event.get("video_pending"):
        for _ in range(30):
            event = EVENTS.get(event_id) or {}
            if event.get("video"):
                break
            await asyncio.sleep(0.2)
    if not event.get("video"):
        raise HTTPException(status_code=404, detail="Video topilmadi yoki hali tayyor emas")
    path = os.path.join(VIDEO_DIR, event["video"])
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Video fayl topilmadi")
    return FileResponse(
        path,
        media_type=_video_media_type(event["video"]),
        headers={
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=30",
            "Content-Disposition": f'inline; filename="{event["video"]}"',
        },
    )


@app.get("/api/events/{event_id}/snapshot", tags=["Ogohlantirishlar"], summary="Hodisa snapshoti")
def event_snapshot(event_id: str, user: dict[str, Any] = Depends(get_current_user)):
    event = EVENTS.get(event_id)
    if not event or not event.get("snapshot"):
        raise HTTPException(status_code=404, detail="Snapshot topilmadi")
    path = os.path.join(SNAPSHOT_DIR, event["snapshot"])
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Snapshot topilmadi")
    return FileResponse(path, media_type="image/jpeg")


def _check_media_token(request: Request) -> None:
    if not PUBLIC_MEDIA_TOKEN:
        return
    token = request.query_params.get("token") or ""
    if not secrets.compare_digest(token, PUBLIC_MEDIA_TOKEN):
        raise HTTPException(status_code=403, detail="Media token noto'g'ri")


@app.get("/clips/{filename}", include_in_schema=False)
def public_clip(filename: str, request: Request):
    """Tashqi tizim uchun klip (webhook payloadidagi `url`)."""
    _check_media_token(request)
    safe = os.path.basename(filename)
    if not safe or safe != filename:
        raise HTTPException(status_code=404, detail="Video topilmadi")
    path = os.path.join(VIDEO_DIR, safe)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Video topilmadi")
    return FileResponse(path, media_type=_video_media_type(safe))


@app.get("/stream/{cam_id}", include_in_schema=False)
def public_stream(cam_id: str, request: Request):
    """Tashqi tizim uchun jonli oqim (webhook payloadidagi `cameraId`)."""
    _check_media_token(request)
    try:
        worker = CAMERAS.get(cam_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Kamera topilmadi")
    return StreamingResponse(
        mjpeg_generator(worker),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Connection": "close",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Resources / System API
# ---------------------------------------------------------------------------

@app.get("/api/resources", tags=["Resurslar"], summary="CPU, GPU, RAM realtime yuklamasi")
def resources(user: dict[str, Any] = Depends(require_admin)):
    cameras = CAMERAS.list()
    online = sum(1 for c in cameras if c.get("status") == "online")
    stats = {
        "total": len(cameras),
        "online": online,
        "infer_fps": round(sum(float(c.get("infer_fps") or 0) for c in cameras), 1),
        "avg_infer_ms": round(
            sum(float(c.get("infer_ms") or 0) for c in cameras) / max(1, len(cameras)), 1
        ),
    }
    return RESOURCES.snapshot(stats)


@app.get("/api/system/info", tags=["Resurslar"], summary="Tizim va model ma'lumotlari")
def system_info(user: dict[str, Any] = Depends(require_admin)):
    import platform

    gpu = RESOURCES.snapshot().get("gpu", {})
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "gpu": gpu,
        "models": MODELS.public_list(),
        "cameras": len(CAMERAS.cameras),
        "users": len(USERS.list()),
    }


# ---------------------------------------------------------------------------
# Users API
# ---------------------------------------------------------------------------

@app.get("/api/users", tags=["Foydalanuvchilar"], summary="Foydalanuvchilar ro'yxati")
def list_users(user: dict[str, Any] = Depends(require_admin)):
    return {"users": USERS.list()}


@app.post("/api/users", tags=["Foydalanuvchilar"], summary="Foydalanuvchi qo'shish", status_code=201)
def add_user(payload: UserCreate, user: dict[str, Any] = Depends(require_admin)):
    try:
        created = USERS.add(
            payload.username, payload.password, payload.role, payload.name
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return created


@app.delete("/api/users/{username}", tags=["Foydalanuvchilar"], summary="Foydalanuvchini o'chirish")
def delete_user(username: str, user: dict[str, Any] = Depends(require_admin)):
    if username == user["username"]:
        raise HTTPException(status_code=400, detail="O'zingizni o'chira olmaysiz")
    try:
        deleted = USERS.delete(username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="Foydalanuvchi topilmadi")
    SESSIONS.delete_user_sessions(username)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Swagger (superadmin uchun)
# ---------------------------------------------------------------------------

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    components = schema.setdefault("components", {})
    components.setdefault("securitySchemes", {})["sessionCookie"] = {
        "type": "apiKey",
        "in": "cookie",
        "name": SESSION_COOKIE,
        "description": "Login orqali olingan sessiya cookie",
    }
    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = custom_openapi


@app.get("/openapi.json", include_in_schema=False)
def openapi_json(request: Request):
    user = SESSIONS.get(request.cookies.get(SESSION_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail="Avtorizatsiya talab qilinadi")
    if user.get("role") != "superadmin":
        raise HTTPException(status_code=403, detail="Faqat superadmin uchun ruxsat etilgan")
    return JSONResponse(app.openapi())


@app.get("/docs", include_in_schema=False)
def swagger_docs(request: Request):
    user = SESSIONS.get(request.cookies.get(SESSION_COOKIE))
    if not user:
        return RedirectResponse("/login", status_code=302)
    if user.get("role") != "superadmin":
        raise HTTPException(status_code=403, detail="Faqat superadmin uchun ruxsat etilgan")
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="RAQA — API hujjati (Swagger)",
        swagger_js_url="/static/swagger/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger/swagger-ui.css",
        swagger_favicon_url="",
    )


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/health", tags=["Tizim"], summary="Servis holati")
def health():
    cameras = CAMERAS.list()
    return {
        "status": "ok",
        "cameras": len(cameras),
        "online": sum(1 for c in cameras if c.get("status") == "online"),
        "time": time.time(),
    }


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    print(f"[app] http://0.0.0.0:{port}")
    uvicorn.run(app, host="0.0.0.0", port=port, reload=False)

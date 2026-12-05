import asyncio
import logging
import os
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles

from app.auth import (
    DUMMY_PASSWORD_HASH,
    hash_password,
    hash_session_token,
    new_session_token,
    verify_password,
)
from app.database import Database
from app.models import (
    ConnectionConfig,
    CredentialsInput,
    ProfileInput,
    PublishRequest,
    SubscriptionRequest,
    TopicRequest,
    UserCreate,
    UserPasswordUpdate,
    UserRoleUpdate,
)
from app.mqtt_manager import MqttManager
from app.ws_manager import WebSocketManager, utc_timestamp

BASE_DIR = Path(__file__).resolve().parent
database = Database(os.getenv("DATABASE_PATH", "data/monitor.db"))
websockets = WebSocketManager(lambda token_hash: database.get_session_user(token_hash) is not None)
mqtt_manager = MqttManager(websockets, database)
SESSION_COOKIE = "mqtt_monitor_session"
SESSION_DURATION = 12 * 60 * 60
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() in {"1", "true", "yes"}
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    database.initialize()
    yield
    await mqtt_manager.disconnect()
    await websockets.close_all()
    database.close()


app = FastAPI(title="Mosquitto MQTT Monitor", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

@app.exception_handler(RequestValidationError)
async def log_mqtt_validation(request: Request, error: RequestValidationError):
    if request.url.path in {"/api/connect", "/api/profiles"}:
        fields = {
            "host", "port", "username", "password", "client_id", "protocol_version",
            "subscribe_sys", "use_tls", "tls_insecure", "name", "clear_password",
        }
        reasons = {
            "Value error, Se requiere usuario cuando se proporciona una contraseña.": "password_requires_username",
            "Value error, La opción de TLS sin verificación requiere TLS habilitado.": "tls_requires_enabled",
            "Value error, El valor no puede estar vacío ni contener espacios externos o NUL.": "invalid_text",
        }
        details = [
            {
                "field": next((part for part in item["loc"] if part in fields), "configuration"),
                "reason": reasons.get(item["msg"], item["type"]),
            }
            for item in error.errors()
        ]
        logger.warning("MQTT configuration validation failed: %s", details)
    return await request_validation_exception_handler(request, error)


def _session_cookie(response: Response, user_id: int) -> None:
    token = new_session_token()
    database.create_session(
        hash_session_token(token), user_id, int(time.time()) + SESSION_DURATION
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_DURATION,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, secure=COOKIE_SECURE, samesite="strict", path="/"
    )


async def require_user(request: Request) -> dict:
    token = request.cookies.get(SESSION_COOKIE)
    user = database.get_session_user(hash_session_token(token)) if token else None
    if user is None:
        raise HTTPException(status_code=401, detail="Inicia sesión para continuar.")
    return user


async def require_admin(user: dict = Depends(require_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Se requiere una cuenta administradora.")
    return user


@app.middleware("http")
async def enforce_same_origin(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.method not in {
        "GET", "HEAD", "OPTIONS"
    }:
        origin = request.headers.get("origin")
        parsed_origin = urlsplit(origin) if origin else None
        if (
            parsed_origin is None
            or parsed_origin.netloc.lower() != request.headers.get("host", "").lower()
            or parsed_origin.scheme != request.url.scheme
        ):
            return Response("Origen no permitido.", status_code=403)
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
async def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/auth/setup-status")
async def setup_status():
    return {"setup_required": not database.has_users()}


@app.post("/api/auth/setup")
async def setup_admin(credentials: CredentialsInput, response: Response):
    if database.has_users():
        raise HTTPException(status_code=409, detail="La configuración inicial ya fue completada.")
    user = database.create_initial_admin(credentials.username, credentials.password)
    if user is None:
        raise HTTPException(status_code=409, detail="La configuración inicial ya fue completada.")
    _session_cookie(response, user["id"])
    return {"user": user}


@app.post("/api/auth/login")
async def login(credentials: CredentialsInput, response: Response):
    user = database.get_user_by_username(credentials.username)
    password_hash = user["password_hash"] if user else DUMMY_PASSWORD_HASH
    if not verify_password(credentials.password, password_hash) or user is None:
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")
    _session_cookie(response, user["id"])
    return {"user": {"id": user["id"], "username": user["username"], "role": user["role"]}}


@app.get("/api/auth/me")
async def current_user(user: dict = Depends(require_user)):
    return user


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response, _: dict = Depends(require_user)):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        token_hash = hash_session_token(token)
        database.delete_session(token_hash)
        await websockets.close_matching(token_hash=token_hash)
    _clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/auth/users")
async def list_users(_: dict = Depends(require_admin)):
    return database.list_users()


@app.post("/api/auth/users")
async def create_user(user_input: UserCreate, _: dict = Depends(require_admin)):
    try:
        return database.create_user(
            user_input.username, hash_password(user_input.password), user_input.role
        )
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="Ese nombre de usuario ya existe.") from error


@app.patch("/api/auth/users/{user_id}")
async def update_user_role(
    user_id: int, update: UserRoleUpdate, admin: dict = Depends(require_admin)
):
    if database.get_user(user_id) is None:
        raise HTTPException(status_code=404, detail="No se encontró el usuario.")
    if user_id == admin["id"] and update.role != "admin":
        raise HTTPException(status_code=409, detail="No puedes quitarte tu propio rol de administrador.")
    try:
        database.update_user_role(user_id, update.role)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return database.get_user(user_id)


@app.put("/api/auth/users/{user_id}/password")
async def reset_user_password(
    user_id: int, update: UserPasswordUpdate, response: Response,
    admin: dict = Depends(require_admin)
):
    if database.get_user(user_id) is None:
        raise HTTPException(status_code=404, detail="No se encontró el usuario.")
    database.update_user_password(user_id, hash_password(update.password))
    await websockets.close_matching(user_id=user_id)
    if user_id == admin["id"]:
        _clear_session_cookie(response)
    return {"ok": True, "sessions_revoked": True}


@app.delete("/api/auth/users/{user_id}")
async def delete_user(user_id: int, admin: dict = Depends(require_admin)):
    if user_id == admin["id"]:
        raise HTTPException(status_code=409, detail="No puedes eliminar tu propia cuenta.")
    if database.get_user(user_id) is None:
        raise HTTPException(status_code=404, detail="No se encontró el usuario.")
    try:
        database.delete_user(user_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    await websockets.close_matching(user_id=user_id)
    return {"ok": True}


@app.get("/api/status")
async def status(_: dict = Depends(require_user)):
    return mqtt_manager.status()


@app.post("/api/connect")
async def connect(config: ConnectionConfig, _: dict = Depends(require_user)):
    try:
        await mqtt_manager.connect(config)
    except (OSError, RuntimeError, ValueError) as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return {"ok": True, **mqtt_manager.status()}


@app.post("/api/disconnect")
async def disconnect(_: dict = Depends(require_user)):
    await mqtt_manager.disconnect()
    return {"ok": True, **mqtt_manager.status()}


@app.post("/api/subscribe")
async def subscribe(request: SubscriptionRequest, _: dict = Depends(require_user)):
    try:
        await mqtt_manager.subscribe(request.topic, request.qos)
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    await websockets.broadcast(
        "connection_status", mqtt_manager.status()
    )
    return {"ok": True, "topic": request.topic, "qos": request.qos}


@app.post("/api/unsubscribe")
async def unsubscribe(request: TopicRequest, _: dict = Depends(require_user)):
    try:
        await mqtt_manager.unsubscribe(request.topic)
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    await websockets.broadcast("connection_status", mqtt_manager.status())
    return {"ok": True, "topic": request.topic}


@app.post("/api/publish")
async def publish(request: PublishRequest, _: dict = Depends(require_user)):
    try:
        await mqtt_manager.publish(
            request.topic, request.payload, request.qos, request.retain
        )
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"ok": True}


@app.get("/api/profiles")
async def profiles(_: dict = Depends(require_user)):
    return database.list_profiles()


@app.post("/api/profiles")
async def save_profile(profile: ProfileInput, _: dict = Depends(require_user)):
    values = profile.model_dump()
    try:
        return database.save_profile(values)
    except sqlite3.IntegrityError as error:
        if "UNIQUE constraint failed" in str(error):
            raise HTTPException(status_code=409, detail="Ya existe un perfil con ese nombre.") from error
        raise


@app.post("/api/profiles/{profile_id}/connect")
async def connect_profile(profile_id: int, _: dict = Depends(require_user)):
    profile = database.load_profile(profile_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="No se encontró el perfil.")
    profile.pop("id")
    profile.pop("name")
    try:
        await mqtt_manager.connect(ConnectionConfig(**profile))
    except (OSError, RuntimeError, ValueError) as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return {"ok": True, **mqtt_manager.status()}


@app.websocket("/ws/stream")
async def stream(websocket: WebSocket):
    token = websocket.cookies.get(SESSION_COOKIE)
    token_hash = hash_session_token(token) if token else None
    user = database.get_session_user(token_hash) if token_hash else None
    origin = websocket.headers.get("origin")
    parsed_origin = urlsplit(origin) if origin else None
    if (
        user is None
        or parsed_origin is None
        or parsed_origin.netloc.lower() != websocket.headers.get("host", "").lower()
        or parsed_origin.scheme != ("https" if websocket.url.scheme == "wss" else "http")
    ):
        await websocket.close(code=4401 if user is None else 4403)
        return
    await websockets.connect(websocket, token_hash, user["id"])
    try:
        if database.get_session_user(token_hash) is None:
            await websockets.close_session(websocket)
            return
        await websocket.send_json(
            {
                "type": "connection_status",
                "timestamp": utc_timestamp(),
                "data": mqtt_manager.status(),
            }
        )
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=5)
            except asyncio.TimeoutError:
                pass
            if database.get_session_user(token_hash) is None:
                await websockets.close_session(websocket)
                return
    except WebSocketDisconnect:
        pass
    finally:
        websockets.disconnect(websocket)



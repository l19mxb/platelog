"""Authenticated Axis event intake and isolated development receiver."""

import asyncio
import base64
import hmac
import logging
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .axis import MAX_BODY_BYTES, PayloadError, media_type, parse_event
from .credentials import password_matches
from .diagnostics import record_event, route_category
from .http_limits import CAMERA_AUTH_WAIT_SECONDS, RequestAdmission, read_limited_body
from .store import CameraUnavailableError, Store
from .tester import TesterDisabledError

LOG = logging.getLogger(__name__)
CAMERAS = ("demo-entry", "demo-exit")
ID_PATTERN = r"[0-9a-f]{32}"
CAMERA_ID_PATTERN = r"[a-z0-9][a-z0-9_-]{0,63}"
DEFAULT_CAMERA_PORT = 8766


def camera_authorization(camera: str, token: str) -> str:
    password = hmac.digest(token.encode("ascii"), camera.encode("ascii"), "sha256").hex()
    encoded = base64.b64encode(f"{camera}:{password}".encode("ascii")).decode("ascii")
    return f"Basic {encoded}"


def authorized(header: str, scheme: str, expected: str) -> bool:
    provided_scheme, _, value = header.partition(" ")
    return provided_scheme.lower() == scheme and hmac.compare_digest(value.encode(), expected.encode())


@dataclass(frozen=True)
class CameraAuthorization:
    revision: str


def authenticate_camera(store: Store, camera: str, header: str, *, production: bool = False) -> CameraAuthorization | None:
    if not re.fullmatch(CAMERA_ID_PATTERN, camera) or camera in CAMERAS:
        return None
    config = store.camera(camera)
    if config is None or config["mode"] == "disabled":
        return None
    if config["mode"] == "none":
        return CameraAuthorization(config["revision"]) if not (production or store.setting("production_initialized") is not None) else None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or not value or len(value) > 2048:
        return None
    try:
        username, separator, password = base64.b64decode(value, validate=True).decode("utf-8").partition(":")
    except ValueError:
        return None
    if separator and hmac.compare_digest(username.encode(), config["username"].encode()) and password_matches(password, config["verifier"]):
        return CameraAuthorization(config["revision"])
    return None


def camera_can_post(store: Store, camera: str, header: str, *, production: bool = False) -> bool:
    return authenticate_camera(store, camera, header, production=production) is not None


def add_camera_intake(app: FastAPI, store: Store, can_post: Callable[[str, str], bool | CameraAuthorization | None]) -> None:
    check_credential = asyncio.Lock()
    admission = RequestAdmission()

    @app.post("/api/axis/{camera}/events")
    async def ingest(camera: str, request: Request):
        async with admission.slot():
            return await accept(camera, request)

    async def accept(camera: str, request: Request):
        try:
            await asyncio.wait_for(check_credential.acquire(), timeout=CAMERA_AUTH_WAIT_SECONDS)
        except TimeoutError as error:
            raise HTTPException(503, "Camera authentication is busy; retry later", headers={"Retry-After": "1"}) from error
        try:
            allowed = await run_in_threadpool(can_post, camera, request.headers.get("authorization", ""))
        finally:
            check_credential.release()
        if not allowed:
            raise HTTPException(401, "Camera credential required", headers={"WWW-Authenticate": 'Basic realm="PlateLog"'})
        content_type = request.headers.get("content-type", "")
        if media_type(content_type) not in {"application/json", "multipart/form-data"}:
            raise HTTPException(415, "Expected Axis JSON or multipart")
        body = await read_limited_body(request, MAX_BODY_BYTES)
        try:
            event = await run_in_threadpool(parse_event, content_type, body)
            if isinstance(allowed, CameraAuthorization):
                result = await run_in_threadpool(store.save, camera, event, camera_revision=allowed.revision)
            else:
                result = await run_in_threadpool(store.save, camera, event)
            await run_in_threadpool(record_event, store.database.parent, "camera.accepted", "camera", camera=camera,
                                    status=200, bytes=len(body), duplicate=bool(result.get("duplicate")),
                                    photos=len(event.images), capture_age_ms=time.time_ns() // 1_000_000 - event.capture_ms)
            return result
        except PayloadError as exc:
            await run_in_threadpool(record_event, store.database.parent, "camera.rejected", "camera", level="warning",
                                    error=exc, camera=camera, status=400, bytes=len(body))
            LOG.warning("Rejected invalid Axis event from %s", camera)
            raise HTTPException(400, str(exc)) from exc
        except TesterDisabledError as exc:
            raise HTTPException(403, "Commissioning event intake is disabled") from exc
        except CameraUnavailableError as exc:
            raise HTTPException(401, "Camera configuration changed; send using the current camera credentials",
                                headers={"WWW-Authenticate": 'Basic realm="PlateLog"'}) from exc
        except (sqlite3.Error, OSError) as exc:
            await run_in_threadpool(record_event, store.database.parent, "camera.storage_failed", "camera", level="error",
                                    error=exc, camera=camera, status=503)
            LOG.error("Could not store Axis event from %s (%s)", camera, type(exc).__name__)
            raise HTTPException(503, "Event could not be stored") from exc


def make_camera_receiver(data_dir: Path, allowed_host: str, *, production: bool = False) -> FastAPI:
    store = Store(data_dir)
    production = production or store.setting("production_initialized") is not None
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", allowed_host], www_redirect=False)
    @app.middleware("http")
    async def camera_diagnostics(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception as exc:
            await run_in_threadpool(record_event, data_dir, "request.failed", "camera", level="error", error=exc,
                                    route=route_category(request.url.path), method=request.method)
            raise
        if response.status_code >= 400:
            await run_in_threadpool(record_event, data_dir, "request.rejected", "camera",
                                    level="error" if response.status_code >= 500 else "warning",
                                    status=response.status_code, route=route_category(request.url.path), method=request.method)
        return response
    add_camera_intake(app, store, lambda camera, header: authenticate_camera(store, camera, header, production=production))
    return app


def make_app(data_dir: Path, token: str) -> FastAPI:
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", token):
        raise ValueError("Use a demo token with 24 to 128 URL-safe characters")
    store = Store(data_dir)
    store.reconcile()
    app = FastAPI(title="PlateLog receiver demo", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        # An explicit Host check prevents a remote website from rebinding its hostname to loopback.
        host = request.headers.get("host", "")
        if not re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", host, re.I):
            return Response(status_code=400)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def require_reader(request: Request) -> None:
        if not authorized(request.headers.get("authorization", ""), "bearer", token):
            raise HTTPException(401, "Demo reader credential required", headers={"WWW-Authenticate": "Bearer"})

    @app.get("/healthz")
    def health():
        return {"status": "ready", "mode": "simulation"}

    def demo_camera_can_post(camera: str, header: str) -> bool:
        return camera in CAMERAS and authorized(header, "basic", camera_authorization(camera, token)[6:])

    add_camera_intake(app, store, demo_camera_can_post)

    @app.get("/api/passages")
    def list_passages(request: Request, plate: str = Query("", max_length=128),
                      camera: str = Query("", max_length=128), limit: int = Query(25, ge=1, le=100)):
        require_reader(request)
        return store.passages(plate, camera, limit)

    @app.get("/api/passages/{passage_id}")
    def passage(request: Request, passage_id: str):
        require_reader(request)
        result = store.detail(passage_id) if re.fullmatch(ID_PATTERN, passage_id) else None
        if result is None:
            raise HTTPException(404, "Passage not found")
        return result

    @app.get("/api/images/{image_id}")
    def photo(request: Request, image_id: str):
        require_reader(request)
        path = store.image_path(image_id) if re.fullmatch(ID_PATTERN, image_id) else None
        if path is None:
            raise HTTPException(404, "Image not found")
        return FileResponse(path, media_type="image/jpeg")

    return app

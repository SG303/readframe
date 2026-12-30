import asyncio
import hmac
import json
import logging
import secrets
import tomllib
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.account import account_routes, check_origin, digest, session, set_session_cookie
from app.config import Config, load_config
from app.db import Database, utc_now_iso
from app.errors import client_message
from app.frame import SamsungFrameClient
from app.gemini import GeminiClient
from app.readwise import ReadwiseClient
from app.service import ReadFrameService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# Silence verbose third-party HTTP URL logging as defense-in-depth.
logging.getLogger("httpx").setLevel(logging.WARNING)
# samsungframetv logs the TV pairing token in plain text at INFO.
logging.getLogger("samsungframetv").setLevel(logging.WARNING)
logger = logging.getLogger("readframe")


class PrivateQuery(logging.Filter):
    """Keep legacy query credentials out of Uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            address, method, target, version, status = record.args
            record.args = (address, method, target.partition("?")[0], version, status)
        return True


logging.getLogger("uvicorn.access").addFilter(PrivateQuery())

STATIC_DIR = Path(__file__).resolve().parent / "static"
VERSION = tomllib.loads((STATIC_DIR.parents[1] / "pyproject.toml").read_text())["project"][
    "version"
]
# Browsers must revalidate the app shell so a new release shows up on the next launch.
REVALIDATE = {"Cache-Control": "no-cache"}


def page_language(request: Request) -> str:
    choice = request.cookies.get("readframe_lang")
    if choice in {"de", "en"}:
        return choice
    for item in request.headers.get("accept-language", "").split(","):
        language = item.split(";")[0].strip().lower().split("-")[0]
        if language in {"de", "en"}:
            return language
    return "de"


class RevalidatedStaticFiles(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers.update(REVALIDATE)
        return response


PROGRAM_STATUS = "/api/v1/status"


class ProgramStatus(BaseModel):
    painting_enabled: bool


def authorize_program(request: Request, db: Database) -> None:
    headers = request.headers.getlist("authorization")
    scheme, _, raw = headers[0].partition(" ") if len(headers) == 1 else ("", "", "")
    allowed = request.method == "GET" and request.scope["path"] == PROGRAM_STATUS
    if scheme.lower() == "bearer" and raw:
        with closing(db._connect()) as conn, conn:
            key_hash = digest(raw)
            if conn.execute("SELECT 1 FROM program_keys WHERE digest=?", (key_hash,)).fetchone():
                if not allowed:
                    raise HTTPException(403, "Program keys can only read operating status.")
                check_origin(request, token=True)
                if conn.execute(
                    "UPDATE program_keys SET last_used=? WHERE digest=?",
                    (utc_now_iso(), key_hash),
                ).rowcount:
                    return
    raise HTTPException(
        401, "A valid program key is required.", headers={"WWW-Authenticate": "Bearer"}
    )


class SettingsPatch(BaseModel):
    interval_minutes: int | None = None
    min_progress_delta: float | None = None
    daily_limit: int | None = None
    session_idle_minutes: int | None = None
    skip_cooldown_minutes: int | None = None
    paused: bool | None = None
    image_size: str | None = None
    night_dim_enabled: bool | None = None


class BookPatch(BaseModel):
    enabled: bool | None = None
    style: str | None = None


class FavoritePatch(BaseModel):
    favorite: bool


class GenerateRequest(BaseModel):
    sync_first: bool = True
    composition_mode: str | None = None


def create_app(
    *,
    config: Config | None = None,
    service: ReadFrameService | None = None,
    start_poller: bool = True,
) -> FastAPI:
    cfg = config or load_config()
    if service is None:
        db = Database(cfg.db_path, tz=cfg.tz, backup_dir=cfg.backup_dir)
        readwise = ReadwiseClient(cfg.readwise_token, cfg.books_dir)
        gemini = GeminiClient(
            cfg.gemini_api_key,
            cfg.gemini_text_model,
            cfg.gemini_image_model,
            cfg.gemini_oil_image_model,
        )
        frame = SamsungFrameClient(
            host=cfg.samsung_frame_host,
            port=cfg.samsung_frame_port,
            token_file=cfg.frame_token_path,
            name=cfg.samsung_frame_name,
        )
        svc = ReadFrameService(
            config=cfg,
            db=db,
            readwise=readwise,
            gemini=gemini,
            frame=frame,
        )
    else:
        svc = service

    # Legacy browsers send the shared token on state requests. Image elements
    # cannot set that header, so give them a process-local, image-only cookie.
    gallery = secrets.token_urlsafe(32)

    def require_access(request: Request, response: Response) -> None:
        provided = request.headers.get("x-api-token", request.query_params.get("token"))
        legacy = bool(
            cfg.api_token
            and provided
            and hmac.compare_digest(provided.encode(), cfg.api_token.encode())
        )
        if request.method != "GET":
            check_origin(request, token=legacy)
        if not cfg.api_token:
            if request.url.path == "/api/state":
                session(request, cfg.db_path)
            return
        if legacy:
            if request.url.path == "/api/state":
                response.set_cookie(
                    "readframe_gallery",
                    gallery,
                    path="/api/images",
                    httponly=True,
                    samesite="strict",
                    secure=request.url.scheme == "https"
                    or request.headers.get("referer", "").startswith("https://"),
                )
            return
        if provided is None and "authorization" not in request.headers:
            if request.scope["endpoint"] is get_image_file and hmac.compare_digest(
                request.cookies.get("readframe_gallery", "").encode(), gallery.encode()
            ):
                return
            if session(request, cfg.db_path):
                return
        raise HTTPException(
            401, "Sign in or enter your access token.", headers={"X-ReadFrame-Access": "required"}
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await asyncio.to_thread(svc.db.backups.run)

        async def backup_loop() -> None:
            while True:
                await asyncio.sleep(300)
                await asyncio.to_thread(svc.db.backups.run)

        task: asyncio.Task[None] | None = None
        backup_task = asyncio.create_task(backup_loop())
        if start_poller:
            if svc.readwise.configured:
                try:
                    await svc.sync_readwise()
                except Exception as exc:
                    logger.warning("Initial Readwise sync failed: %s", exc)
            if svc.frame.configured:
                try:
                    await svc.refresh_frame_status()
                except Exception as exc:
                    logger.warning("Initial Frame status probe failed: %s", exc)

            async def _poll_loop() -> None:
                while True:
                    await asyncio.sleep(max(10, cfg.poll_interval_seconds))
                    try:
                        await svc.run_poll_cycle()
                    except Exception as exc:
                        logger.warning("Poll cycle error: %s", exc)

            task = asyncio.create_task(_poll_loop())
        try:
            yield
        finally:
            backup_task.cancel()
            await asyncio.gather(backup_task, return_exceptions=True)
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    app = FastAPI(title="ReadFrame", version=VERSION, lifespan=lifespan)
    app.state.service = svc
    app.include_router(account_routes(cfg))

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError):
        # FastAPI includes rejected input in validation errors by default.
        if request.url.path.startswith("/api/account"):
            return JSONResponse({"detail": "Check your account details."}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def security(request: Request, call_next):
        try:
            # Resolve explicit credentials before parsing bodies or considering any cookie.
            if "authorization" in request.headers:
                await asyncio.to_thread(authorize_program, request, svc.db)
            response = await call_next(request)
        except HTTPException as exc:
            response = JSONResponse(
                {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
            )
        # Apply renewal to file responses too, without replacing a rotated cookie.
        renewal = getattr(request.state, "renew_session", None)
        if renewal and response.status_code < 400 and "set-cookie" not in response.headers:
            set_session_cookie(response, *renewal)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.get("/", response_class=HTMLResponse, openapi_extra={"x-access": "open"})
    async def index_page(request: Request) -> HTMLResponse:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(
            html.replace('lang="en"', f'lang="{page_language(request)}"', 1), headers=REVALIDATE
        )

    @app.get("/manifest.webmanifest", openapi_extra={"x-access": "open"})
    async def web_manifest(request: Request) -> JSONResponse:
        manifest = json.loads((STATIC_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))
        manifest["lang"] = page_language(request)
        if manifest["lang"] == "de":
            manifest["description"] = "Bilder aus deinem aktuellen Buch auf Samsung The Frame."
            manifest["shortcuts"][0]["name"] = "Malen starten"
            manifest["shortcuts"][1]["name"] = "Malen stoppen"
        return JSONResponse(manifest, media_type="application/manifest+json", headers=REVALIDATE)

    # Served from the root because a service worker only controls pages below its own path.
    @app.get("/sw.js", openapi_extra={"x-access": "open"})
    async def service_worker() -> FileResponse:
        return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript", headers=REVALIDATE)

    # Old workers match by pathname even when a query string changes.
    @app.get("/static/app.js", openapi_extra={"x-access": "open"})
    @app.get("/static/app-v4.js", openapi_extra={"x-access": "open"})
    async def upgrade_script() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "upgrade.js", media_type="text/javascript", headers=REVALIDATE
        )

    @app.get("/static/app-v5.js", openapi_extra={"x-access": "open"})
    async def app_script() -> FileResponse:
        return FileResponse(STATIC_DIR / "app.js", media_type="text/javascript", headers=REVALIDATE)

    app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/tv", response_class=HTMLResponse, openapi_extra={"x-access": "open"})
    async def tv_page(request: Request) -> HTMLResponse:
        html = (STATIC_DIR / "tv.html").read_text(encoding="utf-8")
        if page_language(request) == "de":
            html = html.replace('lang="en"', 'lang="de"').replace(
                "ReadFrame Ready", "ReadFrame bereit"
            )
            html = html.replace(
                "Double-click or press Enter for fullscreen",
                "Vollbild mit Doppelklick oder Eingabetaste",
            )
        return HTMLResponse(html, headers=REVALIDATE)

    @app.get("/api/health", openapi_extra={"x-access": "open"})
    def health() -> dict[str, str]:
        if not svc.db.healthy():
            raise HTTPException(status_code=503, detail="Database unavailable")
        return {"status": "ok", "version": VERSION}

    @app.get(
        PROGRAM_STATUS,
        dependencies=[Depends(HTTPBearer())],
        openapi_extra={"x-access": "read", "x-program-key": True},
    )
    def operating_status() -> ProgramStatus:
        """Requires a program key in Authorization: Bearer."""
        return ProgramStatus(painting_enabled=not svc.db.get_settings()["paused"])

    @app.get(
        "/api/state", dependencies=[Depends(require_access)], openapi_extra={"x-access": "read"}
    )
    async def get_state() -> dict[str, Any]:
        return svc.get_state()

    @app.get("/api/tv/current", openapi_extra={"x-access": "open"})
    async def get_tv_current() -> dict[str, Any]:
        return svc.get_tv_payload()

    @app.get("/api/tv/image/{key}", openapi_extra={"x-access": "open"})
    async def tv_image(key: str) -> Response:
        try:
            path = svc.tv_image(key)
        except (KeyError, FileNotFoundError) as exc:
            raise HTTPException(404, "Image not found") from exc
        return Response(path.read_bytes(), media_type="image/jpeg")

    @app.get("/api/tv/events", openapi_extra={"x-access": "open"})
    async def tv_events(request: Request) -> StreamingResponse:
        queue = svc.broadcaster.subscribe()

        async def event_stream():
            try:
                yield f"data: {json.dumps(svc.get_tv_payload())}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = await asyncio.wait_for(queue.get(), timeout=25.0)
                        yield f"data: {json.dumps(payload)}\n\n"
                    except TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                svc.broadcaster.unsubscribe(queue)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post(
        "/api/sync", dependencies=[Depends(require_access)], openapi_extra={"x-access": "write"}
    )
    async def sync_readwise() -> dict[str, Any]:
        try:
            await svc.sync_readwise()
            if svc.frame.configured:
                await svc.refresh_frame_status()
            return svc.get_state()
        except Exception as exc:
            logger.exception("Readwise sync failed")
            raise HTTPException(
                status_code=502, detail=client_message(exc, "Readwise sync")
            ) from exc

    @app.post(
        "/api/frame/check",
        dependencies=[Depends(require_access)],
        openapi_extra={"x-access": "write"},
    )
    async def check_frame() -> dict[str, Any]:
        await svc.refresh_frame_status()
        return svc.get_state()

    @app.post(
        "/api/frame/session/end",
        dependencies=[Depends(require_access)],
        openapi_extra={"x-access": "write"},
    )
    async def end_frame_session() -> dict[str, Any]:
        try:
            await svc.end_frame_session()
            return svc.get_state()
        except Exception as exc:
            logger.exception("Restoring your own art failed")
            raise HTTPException(
                status_code=502, detail=client_message(exc, "Restoring your own art")
            ) from exc

    @app.patch(
        "/api/settings", dependencies=[Depends(require_access)], openapi_extra={"x-access": "write"}
    )
    async def patch_settings(patch: SettingsPatch) -> dict[str, Any]:
        svc.db.update_settings(patch.model_dump(exclude_none=True))
        svc.broadcast_current_tv()
        return svc.get_state()

    @app.patch(
        "/api/books/{doc_id}",
        dependencies=[Depends(require_access)],
        openapi_extra={"x-access": "write"},
    )
    async def patch_book(doc_id: str, patch: BookPatch) -> dict[str, Any]:
        updated = svc.db.update_book(
            doc_id,
            enabled=patch.enabled,
            style=patch.style,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Book not found")
        return svc.get_state()

    @app.post(
        "/api/books/{doc_id}/generate",
        dependencies=[Depends(require_access)],
        openapi_extra={"x-access": "write"},
    )
    async def generate_for_book(doc_id: str, req: GenerateRequest | None = None) -> dict[str, Any]:
        sync_first = req.sync_first if req is not None else True
        comp_mode = req.composition_mode if req is not None else None
        try:
            image = await svc.generate_for_book(
                doc_id, sync_first=sync_first, composition_mode=comp_mode, allow_skip=False
            )
            return {"image": image, "state": svc.get_state()}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=client_message(exc, "Painting")) from exc
        except RuntimeError as exc:
            status = 429 if "Daily generation limit" in str(exc) else 502
            raise HTTPException(status_code=status, detail=client_message(exc, "Painting")) from exc

    @app.post(
        "/api/images/{image_id}/show",
        dependencies=[Depends(require_access)],
        openapi_extra={"x-access": "write"},
    )
    async def show_image(image_id: str) -> dict[str, Any]:
        try:
            tv = await svc.show_image_on_display(image_id)
            return {"tv": tv, "state": svc.get_state()}
        except KeyError as exc:
            logger.exception("Showing the picture failed")
            raise HTTPException(
                status_code=404, detail=client_message(exc, "Showing the picture")
            ) from exc
        except Exception as exc:
            logger.exception("Showing the picture failed")
            raise HTTPException(
                status_code=502, detail=client_message(exc, "Showing the picture")
            ) from exc

    @app.patch(
        "/api/images/{image_id}/favorite",
        dependencies=[Depends(require_access)],
        openapi_extra={"x-access": "write"},
    )
    async def favorite_image(image_id: str, patch: FavoritePatch) -> dict[str, Any]:
        try:
            svc.set_image_favorite(image_id, patch.favorite)
            return svc.get_state()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Image not found") from exc

    @app.delete(
        "/api/images/{image_id}",
        dependencies=[Depends(require_access)],
        openapi_extra={"x-access": "write"},
    )
    async def delete_image(image_id: str) -> dict[str, Any]:
        ok = svc.delete_image(image_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Image not found")
        return svc.get_state()

    @app.get(
        "/api/images/{image_id}/file",
        dependencies=[Depends(require_access)],
        openapi_extra={"x-access": "read"},
    )
    async def get_image_file(
        image_id: str,
        size: str = Query(default="full", pattern="^(full|tv|thumb)$"),
    ) -> FileResponse:
        try:
            path, mime = svc.get_image_file_path(image_id, size=size)
        except (KeyError, FileNotFoundError) as exc:
            logger.warning("Image file unavailable: %s", exc)
            raise HTTPException(status_code=404, detail="Image not found") from exc
        return FileResponse(
            path,
            media_type=mime,
            headers={"Cache-Control": "private, no-store"},
        )

    return app


app = create_app()

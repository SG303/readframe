import asyncio
import hmac
import json
import logging
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import Config, load_config
from app.db import Database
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

STATIC_DIR = Path(__file__).resolve().parent / "static"
VERSION = tomllib.loads((STATIC_DIR.parents[1] / "pyproject.toml").read_text())["project"][
    "version"
]
# Browsers must revalidate the app shell so a new release shows up on the next launch.
REVALIDATE = {"Cache-Control": "no-cache"}


class RevalidatedStaticFiles(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers.update(REVALIDATE)
        return response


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

    def require_api_token(
        x_api_token: str | None = Header(default=None),
        token: str | None = Query(default=None),
    ) -> None:
        if not cfg.api_token:
            return
        provided = x_api_token or token or ""
        if not hmac.compare_digest(provided, cfg.api_token):
            raise HTTPException(status_code=401, detail="Invalid or missing API token")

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

    @app.get("/", response_class=HTMLResponse)
    async def index_page() -> HTMLResponse:
        return HTMLResponse(
            (STATIC_DIR / "index.html").read_text(encoding="utf-8"), headers=REVALIDATE
        )

    @app.get("/manifest.webmanifest")
    async def web_manifest() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "manifest.webmanifest",
            media_type="application/manifest+json",
            headers=REVALIDATE,
        )

    # Served from the root because a service worker only controls pages below its own path.
    @app.get("/sw.js")
    async def service_worker() -> FileResponse:
        return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript", headers=REVALIDATE)

    app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/tv", response_class=HTMLResponse)
    async def tv_page() -> HTMLResponse:
        return HTMLResponse((STATIC_DIR / "tv.html").read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, str]:
        if not svc.db.healthy():
            raise HTTPException(status_code=503, detail="Database unavailable")
        return {"status": "ok", "version": VERSION}

    @app.get("/api/state", dependencies=[Depends(require_api_token)])
    async def get_state() -> dict[str, Any]:
        return svc.get_state()

    @app.get("/api/tv/current")
    async def get_tv_current() -> dict[str, Any]:
        return svc.get_tv_payload()

    @app.get("/api/tv/events")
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

    @app.post("/api/sync", dependencies=[Depends(require_api_token)])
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

    @app.post("/api/frame/session/end", dependencies=[Depends(require_api_token)])
    async def end_frame_session() -> dict[str, Any]:
        try:
            await svc.end_frame_session()
            return svc.get_state()
        except Exception as exc:
            logger.exception("Restoring your own art failed")
            raise HTTPException(
                status_code=502, detail=client_message(exc, "Restoring your own art")
            ) from exc

    @app.patch("/api/settings", dependencies=[Depends(require_api_token)])
    async def patch_settings(patch: SettingsPatch) -> dict[str, Any]:
        svc.db.update_settings(patch.model_dump(exclude_none=True))
        svc.broadcast_current_tv()
        return svc.get_state()

    @app.patch("/api/books/{doc_id}", dependencies=[Depends(require_api_token)])
    async def patch_book(doc_id: str, patch: BookPatch) -> dict[str, Any]:
        updated = svc.db.update_book(
            doc_id,
            enabled=patch.enabled,
            style=patch.style,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Book not found")
        return svc.get_state()

    @app.post("/api/books/{doc_id}/generate", dependencies=[Depends(require_api_token)])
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

    @app.post("/api/images/{image_id}/show", dependencies=[Depends(require_api_token)])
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

    @app.patch("/api/images/{image_id}/favorite", dependencies=[Depends(require_api_token)])
    async def favorite_image(image_id: str, patch: FavoritePatch) -> dict[str, Any]:
        try:
            svc.set_image_favorite(image_id, patch.favorite)
            return svc.get_state()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Image not found") from exc

    @app.delete("/api/images/{image_id}", dependencies=[Depends(require_api_token)])
    async def delete_image(image_id: str) -> dict[str, Any]:
        ok = svc.delete_image(image_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Image not found")
        return svc.get_state()

    @app.get("/api/images/{image_id}/file")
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
            headers={"Cache-Control": "public, max-age=31536000"},
        )

    return app


app = create_app()

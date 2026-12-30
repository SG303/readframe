import asyncio
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Config
from app.db import Database, utc_now_iso
from app.errors import NotFoundError, UserFacingError, client_message
from app.frame import FrameStatus, SamsungFrameClient, ensure_derivative
from app.gemini import GeminiClient
from app.readwise import ReadwiseClient
from app.scheduler import (
    pick_book_for_auto_generation,
    should_end_frame_session,
    should_stop_painting,
)
from app.text_window import extract_preceding_passage

logger = logging.getLogger("readframe.service")


class TvBroadcaster:
    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[dict[str, Any]]] = set()

    @property
    def client_count(self) -> int:
        return len(self._queues)

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=16)
        self._queues.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._queues.discard(q)

    def broadcast(self, payload: dict[str, Any]) -> None:
        for q in list(self._queues):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass


class ReadFrameService:
    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        readwise: ReadwiseClient,
        gemini: GeminiClient,
        frame: SamsungFrameClient,
    ) -> None:
        self.config = config
        self.db = db
        self.readwise = readwise
        self.gemini = gemini
        self.frame = frame
        self.broadcaster = TvBroadcaster()
        self._tv_id = None
        self._tv_key = None
        self._gen_lock = asyncio.Lock()
        self.generating_book_id: str | None = None
        self.last_sync_at: str | None = None
        self.last_poll_at: str | None = None
        self.last_poll_status: str = "idle"
        self.last_error: str | None = None
        self.last_frame_status: FrameStatus = FrameStatus(
            configured=frame.configured, reachable=False, art_mode_on=False
        )
        self._consecutive_failures: int = 0
        self._last_failure_at: datetime | None = None
        self._standby_blocked: bool = False
        self.config.images_dir.mkdir(parents=True, exist_ok=True)
        self.config.books_dir.mkdir(parents=True, exist_ok=True)
        self.config.derivatives_dir.mkdir(parents=True, exist_ok=True)

    def get_tv_payload(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        active_id = settings.get("active_image_id")
        img = self.db.get_image(active_id) if active_id else None
        image_id = img["id"] if img else None
        if image_id != self._tv_id:
            self._tv_id = image_id
            self._tv_key = uuid.uuid4().hex if img else None
        return {
            "active": bool(img),
            "image_id": self._tv_key,
            "image_url": f"/api/tv/image/{self._tv_key}" if img else None,
            "night_dim_enabled": settings["night_dim_enabled"],
        }

    def tv_image(self, key: str) -> Path:
        if self.get_tv_payload()["image_id"] != key:
            raise KeyError(key)
        img = self.db.get_image(self._tv_id)
        if not img:
            raise KeyError(key)
        # Never fall back to the original on a public route.
        try:
            return ensure_derivative(
                self.config.images_dir / img["file_name"],
                self.config.derivatives_dir,
                image_id=img["id"],
                variant="tv",
            )
        except Exception as exc:
            raise FileNotFoundError from exc

    def broadcast_current_tv(self) -> None:
        self.broadcaster.broadcast(self.get_tv_payload())

    def get_state(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        books = self.db.list_books()
        images = self.db.list_images(limit=500)
        session = self.db.get_frame_session()
        return {
            "settings": settings,
            "generations_today": self.db.count_generations_today(),
            "tv": self.get_tv_payload(),
            "frame_session": session,
            "books": books,
            "images": images,
            "status": {
                "backup": self.db.backups.status,
                "readwise_configured": self.readwise.configured,
                "gemini_configured": self.gemini.configured,
                "frame_configured": self.frame.configured,
                "frame_reachable": self.last_frame_status.reachable,
                "frame_art_mode_on": self.last_frame_status.art_mode_on,
                "frame_error": self.last_frame_status.error,
                "tv_clients_connected": self.broadcaster.client_count,
                "generating_book_id": self.generating_book_id,
                "last_sync_at": self.last_sync_at,
                "last_poll_at": self.last_poll_at,
                "last_poll_status": self.last_poll_status,
                "last_error": self.last_error,
                "text_model": self.config.gemini_text_model,
                "image_model": self.config.gemini_image_model,
                "oil_image_model": self.config.gemini_oil_image_model,
            },
        }

    async def sync_readwise(self) -> list[dict[str, Any]]:
        docs = await self.readwise.list_epubs()
        before = {b["doc_id"]: b["reading_progress"] for b in self.db.list_books() if b["enabled"]}
        books = self.db.upsert_books_from_readwise(docs)
        if any(
            before.get(b["doc_id"], b["reading_progress"]) != b["reading_progress"] for b in books
        ):
            self.db.update_settings({"reading_active_at": utc_now_iso()})
        # Rewind safety: if a user rewound reading_progress meaningfully below last_generated_progress,
        # lower last_generated_progress to the current spot so auto-generation does not stall forever.
        for b in books:
            last_prog = b.get("last_generated_progress")
            prog = float(b.get("reading_progress") or 0.0)
            if last_prog is not None and prog < float(last_prog) - 0.005:
                self.db.update_book(b["doc_id"], last_generated_progress=prog)
        self.last_sync_at = utc_now_iso()
        self.last_error = None
        return self.db.list_books()

    async def refresh_frame_status(self) -> FrameStatus:
        self.last_frame_status = await self.frame.get_status()
        return self.last_frame_status

    async def _push_image_to_frame(
        self,
        image_path: Path,
        *,
        image_id: str,
        require_art_mode: bool = True,
    ) -> bool:
        if not self.frame.configured:
            return False

        status = await self.refresh_frame_status()
        if not status.reachable:
            logger.info("Samsung Frame unreachable; skipping Art Mode push.")
            return False
        if require_art_mode and not status.art_mode_on:
            logger.info("Samsung Frame is not in Art Mode (user watching TV); skipping push.")
            return False

        session = self.db.get_frame_session()
        prev_id = session["previous_content_id"]
        prev_cat = session["previous_category_id"]
        uploaded_ids = list(session["uploaded_content_ids"])

        if not session["active"]:
            # First artwork of this reading session: remember whatever artwork was on the Frame!
            prev_id = status.current_content_id or ""
            prev_cat = status.current_category_id or ""
            uploaded_ids = []

        new_content_id = await self.frame.upload_and_display(image_path)
        if new_content_id not in uploaded_ids:
            uploaded_ids.append(new_content_id)

        self.db.save_frame_session(
            active=True,
            image_id=image_id,
            previous_content_id=prev_id,
            previous_category_id=prev_cat,
            uploaded_content_ids=uploaded_ids,
            last_activity_at=utc_now_iso(),
        )
        return True

    async def end_frame_session(self) -> dict[str, Any]:
        """Restore the artwork that was active on Samsung The Frame before reading began."""
        session = self.db.get_frame_session()
        if not session["active"]:
            return session

        # Preserve the restore target and upload list until Art Mode is available.
        if not self.frame.configured:
            return session
        status = await self.refresh_frame_status()
        if not (status.reachable and status.art_mode_on):
            return session
        await self.frame.restore_and_cleanup(
            previous_content_id=session["previous_content_id"],
            previous_category_id=session["previous_category_id"] or None,
            temporary_content_ids=session["uploaded_content_ids"],
        )

        return self.db.save_frame_session(
            active=False,
            previous_content_id="",
            previous_category_id="",
            uploaded_content_ids=[],
            last_activity_at="",
        )

    async def _block_standby(self) -> None:
        """Switch the Frame's motion timer off, because a reader hardly moves."""
        if self._standby_blocked:
            return
        try:
            timer = await self.frame.get_motion_timer()
            if timer not in (None, "off"):
                # Save first, so the user's setting survives a crash or restart.
                self.db.update_settings({"saved_motion_timer": timer})
                await self.frame.set_motion_timer("off")
            self._standby_blocked = True
        except Exception as exc:
            logger.info("Could not switch the Frame motion timer off, will retry: %s", exc)

    async def _allow_standby(self) -> None:
        """Give the Frame its own motion timer back; retried every poll until it worked."""
        self._standby_blocked = False
        timer = self.db.get_settings()["saved_motion_timer"]
        if not timer or not self.frame.configured:
            return
        try:
            await self.frame.set_motion_timer(timer)
            self.db.update_settings({"saved_motion_timer": ""})
        except Exception as exc:
            logger.info("Could not restore the Frame motion timer, will retry: %s", exc)

    async def generate_for_book(
        self,
        doc_id: str,
        *,
        sync_first: bool = True,
        ignore_daily_limit: bool = False,
        composition_mode: str | None = None,
        allow_skip: bool = False,
        push_to_frame: bool = True,
    ) -> dict[str, Any] | None:
        async with self._gen_lock:
            self.generating_book_id = doc_id
            try:
                settings = self.db.get_settings()
                generations_today = self.db.count_generations_today()
                if not ignore_daily_limit and generations_today >= settings["daily_limit"]:
                    raise UserFacingError(
                        f"Daily generation limit reached ({generations_today}/{settings['daily_limit']})."
                    )

                if sync_first and self.readwise.configured:
                    await self.sync_readwise()

                book = self.db.get_book(doc_id)
                if not book:
                    raise NotFoundError(f"Book not found: {doc_id}")

                html_content = await self.readwise.get_book_html(doc_id)
                if not book["html_cached"]:
                    self.db.update_book(doc_id, html_cached=True)

                progress = float(book["reading_progress"] or 0.0)
                passage, end_char, total_chars = extract_preceding_passage(html_content, progress)
                if not passage:
                    raise UserFacingError(
                        "Not enough preceding read text yet to generate a spoiler-free scene."
                    )

                logger.info(
                    "Generating scene for '%s' at %.2f%% (char %d/%d, %d chars, style=%s)",
                    book["title"],
                    progress * 100.0,
                    end_char,
                    total_chars,
                    len(passage),
                    book["style"],
                )

                recent_imgs = self.db.list_images(book_id=doc_id, limit=8)
                recent_descriptions = [
                    (
                        f"{im['scene_title']} [{im['scene_tag']}]"
                        if im.get("scene_tag")
                        else f"{im['scene_title']} ({im['style']})"
                    )
                    for im in recent_imgs
                ]

                brief = await self.gemini.build_scene_brief(
                    book_title=book["title"],
                    author=book["author"],
                    passage=passage,
                    style=book["style"],
                    continuity_note=book["continuity_note"],
                    composition_mode=composition_mode,
                    recent_descriptions=recent_descriptions,
                    allow_skip=allow_skip,
                )

                now_iso = utc_now_iso()
                if allow_skip and brief.should_skip:
                    logger.info(
                        "Curator skipped scene for '%s' at %.2f%%: %s",
                        book["title"],
                        progress * 100.0,
                        brief.skip_reason,
                    )
                    self.db.record_generation_event(
                        book_id=doc_id,
                        outcome="skipped",
                        model_used=self.config.gemini_text_model,
                        detail=brief.skip_reason,
                    )
                    self.db.update_book(
                        doc_id,
                        continuity_note=brief.updated_continuity_note,
                        last_generated_progress=progress,
                        last_skipped_at=now_iso,
                    )
                    self._consecutive_failures = 0
                    self.last_error = None
                    return None

                gen_img = await self.gemini.generate_image(
                    prompt=brief.image_prompt,
                    style=book["style"],
                    aspect_ratio="16:9",
                    image_size=settings["image_size"],
                )

                ext = "jpg" if "jpeg" in gen_img.mime_type.lower() else "png"
                image_id = uuid.uuid4().hex[:12]
                file_name = f"{image_id}.{ext}"
                out_path = self.config.images_dir / file_name
                out_path.write_bytes(gen_img.data)

                # Pre-build lightweight derivatives for /tv and mobile gallery.
                try:
                    ensure_derivative(
                        out_path, self.config.derivatives_dir, image_id=image_id, variant="tv"
                    )
                    ensure_derivative(
                        out_path, self.config.derivatives_dir, image_id=image_id, variant="thumb"
                    )
                except Exception as exc:
                    logger.warning("Could not pre-build image derivatives: %s", exc)

                self.db.record_generation_event(
                    book_id=doc_id,
                    outcome="generated",
                    model_used=gen_img.model_used or self.gemini.select_image_model(book["style"]),
                    detail=brief.scene_title,
                )
                self.db.update_book(
                    doc_id,
                    continuity_note=brief.updated_continuity_note,
                    last_generated_progress=progress,
                    last_generated_at=now_iso,
                )

                # Respect mid-flight pause during automatic generation: keep saved in gallery,
                # but do not hijack the display if the user paused while waiting.
                still_paused = allow_skip and self.db.get_settings()["paused"]
                record = self.db.add_image(
                    image_id=image_id,
                    book_id=doc_id,
                    file_name=file_name,
                    mime_type=gen_img.mime_type,
                    progress=progress,
                    scene_title=brief.scene_title,
                    scene_tag=brief.scene_tag,
                    prompt=brief.image_prompt,
                    style=book["style"],
                    model_used=gen_img.model_used,
                    created_at=now_iso,
                    set_active=not still_paused,
                )

                self._consecutive_failures = 0
                self.last_error = None
                if not still_paused:
                    self.broadcast_current_tv()
                    if push_to_frame and self.frame.configured:
                        try:
                            await self._push_image_to_frame(out_path, image_id=image_id)
                        except Exception as exc:
                            logger.warning("Samsung Frame Art Mode push failed: %s", exc)
                            self.last_error = client_message(exc, "Frame Art Mode push")

                return record
            except Exception as exc:
                self._consecutive_failures += 1
                self._last_failure_at = datetime.now(UTC)
                self.last_error = client_message(exc, "Painting")
                self.db.record_generation_event(
                    book_id=doc_id,
                    outcome="failed",
                    detail=str(exc),
                )
                logger.exception("Scene generation failed for %s", doc_id)
                raise
            finally:
                self.generating_book_id = None

    async def show_image_on_display(self, image_id: str) -> dict[str, Any]:
        img = self.db.get_image(image_id)
        if not img:
            raise NotFoundError(f"Image not found: {image_id}")
        path = self.config.images_dir / img["file_name"]
        if not path.is_file():
            raise NotFoundError("Image not found")
        self.db.update_settings({"active_image_id": image_id})
        self.broadcast_current_tv()
        if self.frame.configured:
            await self._push_image_to_frame(path, image_id=image_id)
        return self.get_tv_payload()

    def set_image_favorite(self, image_id: str, favorite: bool) -> dict[str, Any]:
        updated = self.db.set_image_favorite(image_id, favorite)
        if not updated:
            raise NotFoundError(f"Image not found: {image_id}")
        return updated

    def delete_image(self, image_id: str) -> bool:
        removed = self.db.delete_image(image_id)
        if not removed:
            return False
        file_path = self.config.images_dir / removed["file_name"]
        if file_path.exists():
            file_path.unlink()
        for variant in ("tv", "thumb"):
            deriv = self.config.derivatives_dir / f"{image_id}_{variant}.jpg"
            if deriv.exists():
                deriv.unlink()
        self.broadcast_current_tv()
        return True

    def get_image_file_path(self, image_id: str, size: str = "full") -> tuple[Path, str]:
        img = self.db.get_image(image_id)
        if not img:
            raise NotFoundError(f"Image not found: {image_id}")
        path = self.config.images_dir / img["file_name"]
        if not path.exists():
            raise FileNotFoundError(f"Image file missing: {path}")
        if size in {"tv", "thumb"}:
            try:
                deriv = ensure_derivative(
                    path, self.config.derivatives_dir, image_id=image_id, variant=size
                )
                return deriv, "image/jpeg"
            except Exception as exc:
                logger.warning("Falling back to full image for %s (%s): %s", image_id, size, exc)
        return path, img["mime_type"]

    async def run_poll_cycle(self, now: datetime | None = None) -> str:
        now_dt = now or datetime.now(UTC)
        self.last_poll_at = now_dt.isoformat()
        settings = self.db.get_settings()

        # Painting is started by hand and stops by itself, so reading elsewhere later costs nothing.
        session = self.db.get_frame_session()
        stop_painting = should_stop_painting(settings=settings, session=session, now=now_dt)
        if stop_painting:
            settings = self.db.update_settings({"paused": True})
            logger.info("Stopped painting after inactivity.")

        # While painting is on, continued reading keeps the Frame session alive.
        if stop_painting or (
            settings["paused"]
            and should_end_frame_session(
                session=session,
                session_idle_minutes=settings["session_idle_minutes"],
                now=now_dt,
            )
        ):
            try:
                remaining = await self.end_frame_session()
                if not remaining["active"]:
                    logger.info("Auto-restored pre-session Samsung Frame artwork after inactivity.")
            except Exception as exc:
                logger.warning("Failed to auto-restore Frame session: %s", exc)

        if settings["paused"]:
            await self._allow_standby()

        if not self.readwise.configured:
            self.last_poll_status = "readwise_not_configured"
            return self.last_poll_status

        if settings["paused"]:
            self.last_poll_status = "paused"
            return self.last_poll_status

        # Presence check BEFORE polling Readwise or burning Gemini tokens.
        frame_ready = False
        if self.frame.configured:
            status = await self.refresh_frame_status()
            frame_ready = status.reachable and status.art_mode_on
            if frame_ready:
                await self._block_standby()
        display_present = frame_ready or (self.broadcaster.client_count > 0)

        if not display_present:
            self.last_poll_status = "no_display_present"
            return self.last_poll_status

        try:
            books = await self.sync_readwise()
        except Exception as exc:
            logger.warning("Readwise sync failed: %s", exc)
            self.last_error = client_message(exc, "Readwise sync")
            self.last_poll_status = "sync_error"
            return self.last_poll_status

        selected, reason = pick_book_for_auto_generation(
            books=books,
            settings=settings,
            generations_today=self.db.count_generations_today(now_dt),
            display_present=display_present,
            consecutive_failures=self._consecutive_failures,
            last_failure_at=self._last_failure_at,
            now=now_dt,
        )
        self.last_poll_status = reason
        if not selected:
            return reason

        if not self.gemini.configured:
            self.last_poll_status = "gemini_not_configured"
            return self.last_poll_status

        result = await self.generate_for_book(
            selected["doc_id"],
            sync_first=False,
            allow_skip=True,
            push_to_frame=frame_ready,
        )
        if result is None:
            self.last_poll_status = f"skipped:{selected['doc_id']}"
        else:
            self.last_poll_status = f"generated:{selected['doc_id']}"
        return self.last_poll_status

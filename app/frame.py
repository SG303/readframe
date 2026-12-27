import io
import logging
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from app.errors import UserFacingError

logger = logging.getLogger("readframe.frame")


def render_4k_jpeg(image_path: Path) -> bytes:
    """Render an edge-to-edge 3840x2160 JPEG suitable for Samsung The Frame Art Mode."""
    with Image.open(image_path) as im:
        fitted = ImageOps.fit(
            im.convert("RGB"),
            (3840, 2160),
            method=Image.Resampling.LANCZOS,
        )
        buf = io.BytesIO()
        fitted.save(buf, format="JPEG", quality=92, subsampling=0)
        return buf.getvalue()


def ensure_derivative(
    source_path: Path,
    derivatives_dir: Path,
    *,
    image_id: str,
    variant: str,
) -> Path:
    """Create and cache a lightweight resized JPEG for /tv (1080p) or mobile thumbnails (640p)."""
    sizes = {"tv": (1920, 1080), "thumb": (640, 360)}
    if variant not in sizes:
        return source_path

    derivatives_dir.mkdir(parents=True, exist_ok=True)
    target = derivatives_dir / f"{image_id}_{variant}.jpg"
    if target.exists():
        return target

    width, height = sizes[variant]
    quality = 88 if variant == "tv" else 82
    with Image.open(source_path) as im:
        fitted = ImageOps.fit(
            im.convert("RGB"),
            (width, height),
            method=Image.Resampling.LANCZOS,
        )
        fitted.save(target, format="JPEG", quality=quality, optimize=True)
    return target


@dataclass(frozen=True)
class FrameStatus:
    configured: bool
    reachable: bool
    art_mode_on: bool
    current_content_id: str | None = None
    current_category_id: str | None = None
    error: str | None = None


class SamsungFrameClient:
    """Local Samsung The Frame Art Mode adapter (port 8002, samsungframetv)."""

    def __init__(
        self,
        *,
        host: str,
        port: int = 8002,
        token_file: Path,
        name: str = "ReadFrame",
        timeout: int = 30,
    ) -> None:
        self.host = host.strip()
        self.port = port
        self.token_file = token_file
        self.name = name
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.host)

    def _make_client(self) -> Any:
        from samsungframetv.async_art import SamsungTVAsyncArt

        # These characters break the WebSocket URL, and the resulting error text contains the token.
        if re.search(r"[\s#/?@\\]", self.host):
            raise UserFacingError("SAMSUNG_FRAME_HOST is not a valid host name or IP address")
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        return SamsungTVAsyncArt(
            host=self.host,
            port=self.port,
            token_file=str(self.token_file),
            name=self.name,
            timeout=self.timeout,
        )

    def _tighten_token_permissions(self) -> None:
        if self.token_file.exists():
            try:
                os.chmod(self.token_file, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass

    async def get_status(self) -> FrameStatus:
        if not self.configured:
            return FrameStatus(configured=False, reachable=False, art_mode_on=False)

        tv = None
        try:
            tv = self._make_client()
            await tv.start_listening()
            self._tighten_token_permissions()
            mode = await tv.get_artmode()
            art_on = str(mode).lower() == "on"
            cur = await tv.get_current() if art_on else {}
            return FrameStatus(
                configured=True,
                reachable=True,
                art_mode_on=art_on,
                current_content_id=(cur or {}).get("content_id"),
                current_category_id=(cur or {}).get("category_id"),
            )
        except Exception as exc:
            logger.info("Samsung Frame status probe failed: %s", exc)
            return FrameStatus(
                configured=True,
                reachable=False,
                art_mode_on=False,
                error="Samsung Frame is not reachable",
            )
        finally:
            if tv is not None:
                try:
                    await tv.close()
                except Exception:
                    pass

    async def get_motion_timer(self) -> str | None:
        """Return the minutes without motion until standby, "off", or None if the TV has no timer."""
        tv = self._make_client()
        try:
            await tv.start_listening()
            setting = await tv.get_artmode_settings("motion_timer")
            # The library returns the whole settings list when the TV lacks this one.
            return setting["value"] if isinstance(setting, dict) else None
        finally:
            try:
                await tv.close()
            except Exception:
                pass

    async def set_motion_timer(self, value: str) -> None:
        tv = self._make_client()
        try:
            await tv.start_listening()
            await tv.set_motion_timer(value)
        finally:
            try:
                await tv.close()
            except Exception:
                pass

    async def upload_and_display(self, image_path: Path) -> str:
        """Upload a 4K JPEG (matte='none') and display it immediately in Art Mode."""
        if not self.configured:
            raise UserFacingError("SAMSUNG_FRAME_HOST is not configured")

        jpeg_bytes = render_4k_jpeg(image_path)
        tv = self._make_client()
        try:
            await tv.start_listening()
            self._tighten_token_permissions()
            content_id = await tv.upload(
                jpeg_bytes,
                matte="none",
                portrait_matte="none",
                file_type="JPEG",
                timeout=max(45, self.timeout),
            )
            if not content_id:
                raise UserFacingError("Samsung Frame upload did not return a content_id")
            await tv.select_image(content_id, show=True)
            return str(content_id)
        finally:
            try:
                await tv.close()
            except Exception:
                pass

    async def restore_and_cleanup(
        self,
        *,
        previous_content_id: str,
        previous_category_id: str | None,
        temporary_content_ids: list[str],
    ) -> None:
        """Restore the pre-session artwork and delete ReadFrame's temporary uploads."""
        if not self.configured:
            return

        tv = self._make_client()
        try:
            await tv.start_listening()
            self._tighten_token_permissions()
            if previous_content_id:
                await tv.select_image(
                    previous_content_id,
                    category=previous_category_id or None,
                    show=True,
                )
            for cid in temporary_content_ids:
                if cid and cid != previous_content_id:
                    try:
                        await tv.delete(cid)
                    except Exception as exc:
                        logger.warning("Could not delete temporary Frame artwork %s: %s", cid, exc)
        finally:
            try:
                await tv.close()
            except Exception:
                pass

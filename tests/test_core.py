import io
import logging
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Config
from app.db import Database
from app.errors import UserFacingError
from app.frame import FrameStatus, SamsungFrameClient, render_4k_jpeg
from app.gemini import STYLE_PRESETS, GeminiClient, GeneratedImage, SceneBrief
from app.main import create_app
from app.scheduler import pick_book_for_auto_generation, should_end_frame_session
from app.service import ReadFrameService
from app.text_window import extract_blocks, extract_preceding_passage

SAMPLE_HTML = """
<html>
<head><style>body { color: black; } /* ignored */</style></head>
<body>
  <h1>Chapter 1</h1>
  <div>Paragraph 1: Early morning on Caladan over the misty sea and tall granite cliffs.</div>
  <p>Paragraph 2: Rain tapped steadily against the leaded windows of the stone hall.</p>
  <p>Paragraph 3: Paul entered the quiet study and looked out toward the grey horizon.</p>
  <p>Paragraph 4: Dr. Yueh stood beside the weathered oak table in dark wool robes.</p>
  <p>Paragraph 5: He rested a small leather-bound volume beside the brass lamp.</p>
  <p>Paragraph 6: FUTURE SPOILER - Baron Harkonnen plots later.</p>
  <p>Paragraph 7: FUTURE SPOILER - Giant sandworm rises from the dunes.</p>
  <p>Paragraph 8: FUTURE SPOILER - Desert battle unfolds.</p>
  <p>Paragraph 9: FUTURE SPOILER - Epilogue.</p>
</body>
</html>
"""


def _make_sample_jpeg(width: int = 320, height: int = 180) -> bytes:
    im = Image.new("RGB", (width, height), color=(32, 74, 92))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


SAMPLE_JPEG = _make_sample_jpeg()


class FakeReadwise:
    def __init__(self, docs: list[dict], html_map: dict[str, str]) -> None:
        self.docs = docs
        self.html_map = html_map
        self.configured = True

    async def list_epubs(self) -> list[dict]:
        return list(self.docs)

    async def get_book_html(self, doc_id: str, force_refresh: bool = False) -> str:
        return self.html_map[doc_id]


class FakeGemini:
    def __init__(self, *, skip_next: bool = False) -> None:
        self.configured = True
        self.calls: list[dict] = []
        self.image_calls: list[dict] = []
        self.skip_next = skip_next

    def select_image_model(self, style: str) -> str:
        return "gemini-oil-test" if style == "museum_oil" else "gemini-photo-test"

    async def build_scene_brief(
        self,
        *,
        book_title: str,
        author: str,
        passage: str,
        style: str,
        continuity_note: str,
        composition_mode: str | None = None,
        recent_descriptions: list[str] | None = None,
        allow_skip: bool = False,
    ) -> SceneBrief:
        self.calls.append(
            {
                "book_title": book_title,
                "passage": passage,
                "style": style,
                "continuity_note": continuity_note,
                "recent_descriptions": list(recent_descriptions or []),
                "allow_skip": allow_skip,
            }
        )
        n = len(self.calls)
        if allow_skip and self.skip_next:
            self.skip_next = False
            return SceneBrief(
                scene_title="Skipped",
                scene_tag="",
                image_prompt="",
                updated_continuity_note=f"Continuity v{n}: compact world note.",
                should_skip=True,
                skip_reason="Quiet dialogue beat",
            )
        return SceneBrief(
            scene_title=f"Scene {n}: Storm Over Caladan",
            scene_tag=f"exterior | stormy coast #{n} | wide | petrol & ivory",
            image_prompt=f"Expressive oil painting #{n} in style {style}",
            updated_continuity_note=f"Continuity v{n}: damp coastal stone and petrol ocean.",
        )

    async def generate_image(
        self,
        *,
        prompt: str,
        style: str = "auto",
        aspect_ratio: str = "16:9",
        image_size: str = "2K",
    ) -> GeneratedImage:
        self.image_calls.append({"prompt": prompt, "style": style})
        return GeneratedImage(
            data=SAMPLE_JPEG,
            mime_type="image/jpeg",
            model_used=self.select_image_model(style),
        )


class FakeFrame:
    def __init__(self, *, configured: bool = True, art_mode_on: bool = True) -> None:
        self.configured = configured
        self.art_mode_on = art_mode_on
        self.reachable = configured
        self.current_content_id = "MY_F0018"
        self.current_category_id = "MY-C0002"
        self.uploaded: list[str] = []
        self.restored: list[tuple[str, str | None, list[str]]] = []
        self.motion_timer: str | None = "15"

    async def get_motion_timer(self) -> str | None:
        if not self.reachable:
            raise ConnectionError("TV is off")
        return self.motion_timer

    async def set_motion_timer(self, value: str) -> None:
        if not self.reachable:
            raise ConnectionError("TV is off")
        self.motion_timer = value

    async def get_status(self) -> FrameStatus:
        return FrameStatus(
            configured=self.configured,
            reachable=self.reachable,
            art_mode_on=self.art_mode_on,
            current_content_id=self.current_content_id if self.art_mode_on else None,
            current_category_id=self.current_category_id if self.art_mode_on else None,
        )

    async def upload_and_display(self, image_path: Path) -> str:
        # Verify the real 4K renderer succeeds on the generated file.
        data_4k = render_4k_jpeg(image_path)
        with Image.open(io.BytesIO(data_4k)) as im:
            assert im.size == (3840, 2160)
        cid = f"MY_RF_{len(self.uploaded) + 1:03d}"
        self.uploaded.append(cid)
        self.current_content_id = cid
        return cid

    async def restore_and_cleanup(
        self,
        *,
        previous_content_id: str,
        previous_category_id: str | None,
        temporary_content_ids: list[str],
    ) -> None:
        self.restored.append(
            (previous_content_id, previous_category_id, list(temporary_content_ids))
        )
        self.current_content_id = previous_content_id


def _make_config(tmp_path: Path, *, api_token: str = "") -> Config:
    return Config(
        readwise_token="test-rw",
        gemini_api_key="test-gm",
        gemini_text_model="gemini-4-neon",
        gemini_image_model="gemini-nano-banana-3",
        gemini_oil_image_model="gemini-3-pro-image",
        samsung_frame_host="192.0.2.50",
        samsung_frame_port=8002,
        samsung_frame_name="ReadFrame",
        data_dir=tmp_path / "data",
        port=8765,
        poll_interval_seconds=60,
        timezone_name="Europe/Zurich",
        api_token=api_token,
    )


def test_text_window_char_mapping_no_spoilers_and_zero_guard():
    blocks = extract_blocks(SAMPLE_HTML)
    assert len(blocks) == 10
    assert any("Paragraph 1" in b for b in blocks)
    assert all("color: black" not in b for b in blocks)

    # At 0% progress: strictly refuse to read ahead.
    empty_passage, end_c, _ = extract_preceding_passage(SAMPLE_HTML, 0.0)
    assert empty_passage == ""
    assert end_c == 0

    # Around 62%: includes earlier Caladan paragraphs, excludes future spoilers.
    passage, _, total_chars = extract_preceding_passage(
        SAMPLE_HTML, 0.62, min_safety_chars=20, safety_margin_ratio=0.02
    )
    assert total_chars > 0
    assert "Paragraph 4" in passage
    assert "FUTURE SPOILER" not in passage

    # Huge single paragraph is still strictly capped at max_chars.
    huge_html = f"<html><body><p>{'A' * 15000}</p><p>TAIL</p></body></html>"
    capped, _, _ = extract_preceding_passage(huge_html, 0.99, max_chars=2000, min_safety_chars=0)
    assert len(capped) <= 2000


def test_gemini_headers_and_style_routing():
    client = GeminiClient(
        api_key="secret-test-key",
        text_model="gemini-4-neon",
        image_model="gemini-nano-banana-3",
        oil_image_model="gemini-3-pro-image",
    )
    headers = client._headers()
    assert headers["x-goog-api-key"] == "secret-test-key"
    assert client.select_image_model("museum_oil") == "gemini-3-pro-image"
    assert client.select_image_model("impressionism") == "gemini-3-pro-image"
    assert client.select_image_model("watercolor") == "gemini-3-pro-image"
    assert client.select_image_model("ink_wash") == "gemini-3-pro-image"
    assert client.select_image_model("cinema_65mm") == "gemini-nano-banana-3"
    assert client.select_image_model("bw_fine_art") == "gemini-nano-banana-3"
    assert client.select_image_model("auto") == "gemini-nano-banana-3"


def test_scheduler_presence_skip_cooldown_and_backoff():
    now = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)
    settings = {
        "paused": False,
        "interval_minutes": 15,
        "min_progress_delta": 0.0075,
        "daily_limit": 15,
        "skip_cooldown_minutes": 10,
    }
    ready_book = {
        "doc_id": "b1",
        "enabled": True,
        "reading_progress": 0.25,
        "last_generated_progress": 0.20,
        "last_generated_at": (now - timedelta(minutes=30)).isoformat(),
        "last_skipped_at": None,
        "updated_at": now.isoformat(),
        "last_opened_at": now.isoformat(),
    }

    # No display connected -> never burn API calls for an empty living room.
    sel, reason = pick_book_for_auto_generation(
        books=[ready_book], settings=settings, generations_today=0, display_present=False, now=now
    )
    assert sel is None and reason == "no_display_present"

    # Skip cooldown respected.
    skipped_recently = {**ready_book, "last_skipped_at": (now - timedelta(minutes=3)).isoformat()}
    sel, reason = pick_book_for_auto_generation(
        books=[skipped_recently],
        settings=settings,
        generations_today=0,
        display_present=True,
        now=now,
    )
    assert sel is None and reason == "skip_cooldown"

    # Failure exponential backoff respected.
    sel, reason = pick_book_for_auto_generation(
        books=[ready_book],
        settings=settings,
        generations_today=0,
        display_present=True,
        consecutive_failures=2,
        last_failure_at=now - timedelta(minutes=2),
        now=now,
    )
    assert sel is None and reason == "failure_backoff"

    # Tiny movement below min_progress_delta ignored.
    tiny_move = {**ready_book, "reading_progress": 0.202}
    sel, reason = pick_book_for_auto_generation(
        books=[tiny_move], settings=settings, generations_today=0, display_present=True, now=now
    )
    assert sel is None and reason == "no_progress_change"

    # Ready when display is present and thresholds are met.
    sel, reason = pick_book_for_auto_generation(
        books=[ready_book], settings=settings, generations_today=2, display_present=True, now=now
    )
    assert reason == "ready" and sel is not None and sel["doc_id"] == "b1"

    # Session idle restore check.
    session = {"active": True, "last_activity_at": (now - timedelta(minutes=30)).isoformat()}
    assert should_end_frame_session(session=session, session_idle_minutes=25, now=now) is True
    assert should_end_frame_session(session=session, session_idle_minutes=45, now=now) is False


def test_end_to_end_frame_session_restore_quota_and_auth(tmp_path: Path):
    cfg = _make_config(tmp_path, api_token="top-secret")
    db = Database(cfg.db_path, tz=ZoneInfo("Europe/Zurich"))
    fake_rw = FakeReadwise(
        docs=[
            {
                "id": "dune-1",
                "title": "Dune",
                "author": "Frank Herbert",
                "reading_progress": 0.62,
                "last_opened_at": "2026-12-25T15:00:00Z",
                "updated_at": "2026-12-25T15:05:00Z",
                "word_count": 213000,
            }
        ],
        html_map={"dune-1": SAMPLE_HTML},
    )
    fake_gm = FakeGemini()
    fake_frame = FakeFrame(configured=True, art_mode_on=True)
    svc = ReadFrameService(config=cfg, db=db, readwise=fake_rw, gemini=fake_gm, frame=fake_frame)
    app = create_app(config=cfg, service=svc, start_poller=False)
    auth = {"X-API-Token": "top-secret"}

    with TestClient(app) as client:
        # Optional API token enforced on /api/state, health stays open.
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/state", headers=auth).status_code == 200

        # Sync & enable book.
        client.post("/api/sync", headers=auth)
        client.patch(
            "/api/books/dune-1", json={"enabled": True, "style": "museum_oil"}, headers=auth
        )

        # Generate first scene -> pushes 4K to Frame, captures previous artwork MY_F0018.
        gen1 = client.post("/api/books/dune-1/generate", json={"sync_first": False}, headers=auth)
        assert gen1.status_code == 200
        img1 = gen1.json()["image"]
        assert fake_frame.uploaded == ["MY_RF_001"]
        session = client.get("/api/state", headers=auth).json()["frame_session"]
        assert session["active"] is True
        assert session["previous_content_id"] == "MY_F0018"

        # Lightweight /tv and thumb derivatives work.
        tv_file = client.get(f"/api/images/{img1['id']}/file?size=tv")
        assert tv_file.status_code == 200
        with Image.open(io.BytesIO(tv_file.content)) as im:
            assert im.size == (1920, 1080)

        thumb_file = client.get(f"/api/images/{img1['id']}/file?size=thumb")
        assert thumb_file.status_code == 200
        with Image.open(io.BytesIO(thumb_file.content)) as im:
            assert im.size == (640, 360)

        # Favorite toggle works.
        fav = client.patch(
            f"/api/images/{img1['id']}/favorite", json={"favorite": True}, headers=auth
        )
        assert fav.status_code == 200
        assert fav.json()["images"][0]["favorite"] is True

        # Deleting the image does NOT reset today's real generation quota.
        client.delete(f"/api/images/{img1['id']}", headers=auth)
        st = client.get("/api/state", headers=auth).json()
        assert st["generations_today"] == 1

        # Ending the Frame reading session restores MY_F0018 and deletes MY_RF_001.
        ended = client.post("/api/frame/session/end", headers=auth)
        assert ended.status_code == 200
        assert ended.json()["frame_session"]["active"] is False
        assert ended.json()["settings"]["frame_image_id"] is None
        assert fake_frame.current_content_id == "MY_F0018"
        assert fake_frame.restored == [("MY_F0018", "MY-C0002", ["MY_RF_001"])]


async def test_poll_cycle_skips_when_tv_off_and_restores_on_idle(tmp_path: Path):
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path, tz=ZoneInfo("Europe/Zurich"))
    fake_rw = FakeReadwise(
        docs=[
            {
                "id": "dune-1",
                "title": "Dune",
                "author": "Frank Herbert",
                "reading_progress": 0.62,
                "last_opened_at": "2026-12-25T15:00:00Z",
                "updated_at": "2026-12-25T15:05:00Z",
                "word_count": 213000,
            }
        ],
        html_map={"dune-1": SAMPLE_HTML},
    )
    fake_gm = FakeGemini(skip_next=True)
    fake_frame = FakeFrame(configured=True, art_mode_on=False)
    svc = ReadFrameService(config=cfg, db=db, readwise=fake_rw, gemini=fake_gm, frame=fake_frame)
    await svc.sync_readwise()
    db.update_book("dune-1", enabled=True)
    db.update_settings({"paused": False})

    # Art Mode is OFF (user watching TV) & no /tv browser -> poll does nothing.
    t0 = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)
    assert await svc.run_poll_cycle(now=t0) == "no_display_present"
    assert len(fake_gm.calls) == 0

    # Turn Art Mode ON -> curator skip runs and records skip cooldown timestamp.
    fake_frame.art_mode_on = True
    assert await svc.run_poll_cycle(now=t0) == "skipped:dune-1"
    assert db.get_book("dune-1")["last_skipped_at"] is not None
    assert len(fake_gm.image_calls) == 0

    # Active Frame session idle past timeout -> auto-restores pre-session artwork.
    db.save_frame_session(
        active=True,
        previous_content_id="MY_F0018",
        previous_category_id="MY-C0002",
        uploaded_content_ids=["MY_RF_001"],
        last_activity_at=(t0 - timedelta(minutes=30)).isoformat(),
    )
    db.update_settings({"reading_active_at": (t0 - timedelta(minutes=30)).isoformat()})
    await svc.run_poll_cycle(now=t0)
    assert db.get_frame_session()["active"] is False
    assert fake_frame.current_content_id == "MY_F0018"


async def test_painting_only_runs_when_started_and_stops_without_reading(tmp_path: Path):
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path, tz=cfg.tz)
    doc = {"id": "dune-1", "title": "Dune", "author": "Frank Herbert", "reading_progress": 0.4}
    gemini = FakeGemini()
    frame = FakeFrame()
    svc = ReadFrameService(
        config=cfg,
        db=db,
        readwise=FakeReadwise(docs=[doc], html_map={"dune-1": SAMPLE_HTML}),
        gemini=gemini,
        frame=frame,
    )
    await svc.sync_readwise()
    db.update_book("dune-1", enabled=True)
    start = datetime.now(UTC)

    def minutes(count: int) -> datetime:
        return start + timedelta(minutes=count)

    # Reading in bed with the Frame in Art Mode: nothing happens until painting is started.
    doc["reading_progress"] = 0.5
    assert await svc.run_poll_cycle(now=start) == "paused"
    db.update_settings({"paused": False})
    assert await svc.run_poll_cycle(now=start) == "generated:dune-1"
    assert db.get_settings()["frame_image_id"] == db.list_images()[0]["id"]

    # The timeout counts from the last page turn, not from the last picture.
    db.save_frame_session(
        active=True,
        previous_content_id="MY_F0018",
        previous_category_id="",
        uploaded_content_ids=["MY_RF_001"],
        last_activity_at=minutes(-20).isoformat(),
    )
    await svc.run_poll_cycle(now=minutes(10))
    assert db.get_settings()["paused"] is False
    assert db.get_frame_session()["active"] is True

    # No reading for 25 minutes: painting stops and the user's own art returns.
    assert await svc.run_poll_cycle(now=minutes(26)) == "paused"
    assert db.get_settings()["paused"] is True
    assert frame.current_content_id == "MY_F0018"

    # Later progress no longer paints anything.
    doc["reading_progress"] = 0.7
    assert await svc.run_poll_cycle(now=minutes(60)) == "paused"
    assert len(gemini.image_calls) == 1


async def test_page_turns_restart_the_idle_timeout(tmp_path: Path):
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path, tz=cfg.tz)
    doc = {"id": "dune-1", "title": "Dune", "reading_progress": 0.4}
    svc = ReadFrameService(
        config=cfg,
        db=db,
        readwise=FakeReadwise(docs=[doc], html_map={}),
        gemini=FakeGemini(),
        frame=FakeFrame(),
    )
    await svc.sync_readwise()
    db.update_book("dune-1", enabled=True)
    db.update_settings({"paused": False, "reading_active_at": "2026-01-01T00:00:00+00:00"})

    await svc.sync_readwise()
    assert db.get_settings()["reading_active_at"] == "2026-01-01T00:00:00+00:00"
    doc["reading_progress"] = 0.41
    await svc.sync_readwise()
    assert db.get_settings()["reading_active_at"] > "2026-01-01T00:00:00+00:00"


async def test_frame_stays_on_while_painting_and_gets_its_motion_timer_back(tmp_path: Path):
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path, tz=cfg.tz)
    frame = FakeFrame(art_mode_on=False)

    def start_service() -> ReadFrameService:
        return ReadFrameService(
            config=cfg,
            db=db,
            readwise=FakeReadwise(docs=[], html_map={}),
            gemini=FakeGemini(),
            frame=frame,
        )

    svc = start_service()

    # Only painting in Art Mode touches the user's setting.
    frame.art_mode_on = True
    await svc.run_poll_cycle()
    assert frame.motion_timer == "15"
    frame.art_mode_on = False
    db.update_settings({"paused": False})
    await svc.run_poll_cycle()
    assert frame.motion_timer == "15"
    frame.art_mode_on = True
    await svc.run_poll_cycle()
    assert frame.motion_timer == "off"

    # A restart while painting must not mistake our "off" for the user's own setting.
    svc = start_service()
    await svc.run_poll_cycle()
    assert frame.motion_timer == "off"

    # The TV is unreachable when painting stops: keep trying until the timer is back.
    db.update_settings({"paused": True})
    frame.reachable = False
    assert await svc.run_poll_cycle() == "paused"
    frame.reachable = True
    await svc.run_poll_cycle()
    assert frame.motion_timer == "15"

    # The next session works too, and later changes by the user are left alone.
    db.update_settings({"paused": False})
    await svc.run_poll_cycle()
    assert frame.motion_timer == "off"
    db.update_settings({"paused": True})
    await svc.run_poll_cycle()
    frame.motion_timer = "60"
    await svc.run_poll_cycle()
    assert frame.motion_timer == "60"


@pytest.mark.parametrize("own_setting", ["off", None])
async def test_frame_without_active_motion_timer_is_left_alone(tmp_path: Path, own_setting):
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path, tz=cfg.tz)
    frame = FakeFrame()
    frame.motion_timer = own_setting
    svc = ReadFrameService(
        config=cfg,
        db=db,
        readwise=FakeReadwise(docs=[], html_map={}),
        gemini=FakeGemini(),
        frame=frame,
    )
    for paused in (False, True):
        db.update_settings({"paused": paused})
        await svc.run_poll_cycle()
        assert frame.motion_timer == own_setting


def test_pwa_shell_is_installable_and_never_needs_the_api_token(tmp_path: Path):
    cfg = _make_config(tmp_path, api_token="top-secret")
    svc = ReadFrameService(
        config=cfg,
        db=Database(cfg.db_path, tz=cfg.tz),
        readwise=FakeReadwise(docs=[], html_map={}),
        gemini=FakeGemini(),
        frame=FakeFrame(),
    )
    app = create_app(config=cfg, service=svc, start_poller=False)

    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-cache"

        manifest = client.get("/manifest.webmanifest")
        assert manifest.headers["content-type"].startswith("application/manifest+json")
        data = manifest.json()
        assert data["display"] == "standalone"
        assert data["start_url"] == data["scope"] == "/"
        shortcuts = data["shortcuts"]
        assert [s["url"] for s in shortcuts] == ["/?painting=start", "/?painting=stop"]
        for icon in data["icons"] + [s["icons"][0] for s in shortcuts]:
            with Image.open(io.BytesIO(client.get(icon["src"]).content)) as im:
                assert icon["sizes"] == f"{im.width}x{im.height}"

        # A root-level worker controls the whole app; each file it precaches must exist,
        # otherwise the browser rejects the installation of the worker.
        worker = client.get("/sw.js")
        assert worker.headers["content-type"].startswith("text/javascript")
        shell = re.search(r"const SHELL = \[(.*?)\];", worker.text, re.S)
        assert shell is not None
        for path in re.findall(r'"([^"]+)"', shell.group(1)):
            assert client.get(path).status_code == 200, path

        assert client.get("/static/app.js").headers["cache-control"] == "no-cache"


def test_every_selectable_style_has_a_preview():
    static = Path(__file__).resolve().parent.parent / "app" / "static"
    script = (static / "app.js").read_text(encoding="utf-8")
    for style in STYLE_PRESETS:
        assert f'["{style}", ' in script
        assert style == "auto" or (static / "styles" / f"{style}.jpg").exists()


INTERNAL_TEXT = "/srv/internal/secret.db via http://internal.example.com:9999"


def _make_error_client(tmp_path: Path) -> tuple[TestClient, ReadFrameService]:
    cfg = _make_config(tmp_path)
    doc = {"id": "dune-1", "title": "Dune", "author": "Frank Herbert", "reading_progress": 0.62}
    svc = ReadFrameService(
        config=cfg,
        db=Database(cfg.db_path, tz=ZoneInfo("Europe/Zurich")),
        readwise=FakeReadwise(docs=[doc], html_map={"dune-1": SAMPLE_HTML}),
        gemini=FakeGemini(),
        frame=FakeFrame(),
    )
    app = create_app(config=cfg, service=svc, start_poller=False)
    client = TestClient(app, raise_server_exceptions=False, headers={"Origin": "http://testserver"})
    assert client.post("/api/sync").status_code == 200
    return client, svc


def _raiser(exc: Exception):
    async def fail(*_args, **_kwargs):
        raise exc

    return fail


@pytest.mark.parametrize(
    ("exc_type", "status"), [(RuntimeError, 502), (KeyError, 404), (OSError, 500)]
)
def test_unexpected_generate_error_stays_in_the_server_log(
    tmp_path: Path, caplog, exc_type: type[Exception], status: int
):
    client, svc = _make_error_client(tmp_path)
    svc.gemini.build_scene_brief = _raiser(exc_type(INTERNAL_TEXT))

    res = client.post("/api/books/dune-1/generate", json={})
    assert res.status_code == status
    assert INTERNAL_TEXT not in res.text

    state = client.get("/api/state")
    assert INTERNAL_TEXT not in state.text
    assert state.json()["status"]["last_error"] == (
        "Painting failed. See the server log for details."
    )
    assert INTERNAL_TEXT in caplog.text


def test_failed_frame_push_is_not_exposed_by_a_successful_generate(tmp_path: Path, caplog):
    client, svc = _make_error_client(tmp_path)
    first = client.post("/api/books/dune-1/generate", json={}).json()["image"]
    svc.frame.upload_and_display = _raiser(OSError(INTERNAL_TEXT))

    res = client.post("/api/books/dune-1/generate", json={})
    assert res.status_code == 200
    assert INTERNAL_TEXT not in res.text
    settings = res.json()["state"]["settings"]
    assert settings["active_image_id"] == res.json()["image"]["id"] != first["id"]
    assert settings["frame_image_id"] == first["id"]
    assert res.json()["state"]["status"]["last_error"] == (
        "Frame Art Mode push failed. See the server log for details."
    )
    assert INTERNAL_TEXT in caplog.text


@pytest.mark.parametrize(("exc_type", "show_status"), [(OSError, 502), (KeyError, 404)])
def test_unexpected_sync_and_frame_errors_stay_in_the_server_log(
    tmp_path: Path, caplog, exc_type: type[Exception], show_status: int
):
    client, svc = _make_error_client(tmp_path)
    image = client.post("/api/books/dune-1/generate", json={}).json()["image"]
    svc.readwise.list_epubs = _raiser(exc_type(INTERNAL_TEXT))
    svc.frame.upload_and_display = _raiser(exc_type(INTERNAL_TEXT))
    svc.frame.restore_and_cleanup = _raiser(exc_type(INTERNAL_TEXT))

    for path, status, action in [
        ("/api/sync", 502, "Readwise sync"),
        (f"/api/images/{image['id']}/show", show_status, "Showing the picture"),
        ("/api/frame/session/end", 502, "Restoring your own art"),
    ]:
        caplog.clear()
        res = client.post(path)
        assert res.status_code == status
        assert res.json()["detail"] == f"{action} failed. See the server log for details."
        assert INTERNAL_TEXT in caplog.text


async def test_background_sync_error_stays_in_the_server_log(tmp_path: Path, caplog):
    client, svc = _make_error_client(tmp_path)
    svc.db.update_settings({"paused": False, "reading_active_at": datetime.now(UTC).isoformat()})
    svc.readwise.list_epubs = _raiser(OSError(INTERNAL_TEXT))

    assert await svc.run_poll_cycle() == "sync_error"
    state = client.get("/api/state")
    assert INTERNAL_TEXT not in state.text
    assert state.json()["status"]["last_error"] == (
        "Readwise sync failed. See the server log for details."
    )
    assert INTERNAL_TEXT in caplog.text


async def test_frame_probe_error_stays_in_the_server_log(tmp_path: Path, caplog):
    caplog.set_level("INFO")
    frame = SamsungFrameClient(host="192.0.2.50", token_file=tmp_path / "token")

    class BrokenTv:
        start_listening = close = staticmethod(_raiser(OSError(INTERNAL_TEXT)))

    frame._make_client = BrokenTv
    status = await frame.get_status()
    assert status.reachable is False
    assert status.error == "Samsung Frame is not reachable"
    assert INTERNAL_TEXT in caplog.text


def test_frame_pairing_token_is_never_logged(tmp_path: Path):
    # Run in a fresh process: pytest's own root handlers would turn basicConfig() into a no-op.
    script = """
import logging
from pathlib import Path
from app.frame import SamsungFrameClient
from app.main import logger

tv = SamsungFrameClient(host="192.0.2.50", token_file=Path("token.txt"))._make_client()
tv._set_token("dummy-pairing-token")
logger.info("app info is visible")
logging.getLogger("samsungframetv.connection").warning("library warning is visible")
"""
    repo = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(repo), "DATA_DIR": str(tmp_path / "data")},
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert (tmp_path / "token.txt").read_text() == "dummy-pairing-token"
    assert "app info is visible" in output
    assert "library warning is visible" in output
    assert "dummy-pairing-token" not in output


@pytest.mark.parametrize(
    "host", ["192.0.2.50#TV", "tv@192.0.2.50", "/192.0.2.50", "?192.0.2.50", "192.0.2.50/ #"]
)
async def test_invalid_frame_host_does_not_leak_the_stored_token(tmp_path: Path, caplog, host: str):
    # websockets puts the whole URL, including the token, into its InvalidURI message.
    caplog.set_level("INFO")
    token_file = tmp_path / "token.txt"
    token_file.write_text("dummy-pairing-token")
    image = tmp_path / "image.jpg"
    image.write_bytes(SAMPLE_JPEG)
    frame = SamsungFrameClient(host=host, token_file=token_file)

    status = await frame.get_status()
    assert "Samsung Frame status probe failed" in caplog.text
    assert "dummy-pairing-token" not in caplog.text
    assert (status.configured, status.reachable) == (True, False)
    assert status.error == "Samsung Frame is not reachable"

    for action in (
        lambda: frame.upload_and_display(image),
        lambda: frame.restore_and_cleanup(
            previous_content_id="MY_F0018", previous_category_id=None, temporary_content_ids=[]
        ),
    ):
        caplog.clear()
        with pytest.raises(Exception) as excinfo:  # noqa: B017
            await action()
        logging.getLogger("readframe").error("Frame action failed", exc_info=excinfo.value)
        assert "Traceback" in caplog.text
        assert "dummy-pairing-token" not in caplog.text
        assert isinstance(excinfo.value, UserFacingError)


@pytest.mark.parametrize(
    "host",
    ["192.0.2.50", "my_tv", "tv.example.com", "2001:db8::1", "[2001:db8::1]", "fe80::1%eth0"],
)
def test_valid_frame_hosts_are_accepted(tmp_path: Path, host: str):
    frame = SamsungFrameClient(host=host, token_file=tmp_path / "token.txt")
    assert frame._make_client().host == host


def test_missing_image_file_does_not_expose_the_server_path(tmp_path: Path):
    client, svc = _make_error_client(tmp_path)
    image = client.post("/api/books/dune-1/generate", json={}).json()["image"]
    for file in svc.config.images_dir.iterdir():
        file.unlink()

    res = client.get(f"/api/images/{image['id']}/file")
    assert res.status_code == 404
    assert res.json()["detail"] == "Image not found"


def test_deliberate_error_messages_still_reach_the_user(tmp_path: Path):
    client, svc = _make_error_client(tmp_path)

    def generate(doc_id: str = "dune-1") -> tuple[int, str]:
        res = client.post(f"/api/books/{doc_id}/generate", json={})
        return res.status_code, res.json()["detail"]

    assert generate("nope") == (404, "Book not found: nope")
    res = client.post("/api/images/nope/show")
    assert (res.status_code, res.json()["detail"]) == (404, "Image not found: nope")

    svc.gemini = GeminiClient("", "text", "photo", "oil")
    assert generate() == (502, "GEMINI_API_KEY is not configured")
    assert client.get("/api/state").json()["status"]["last_error"] == (
        "GEMINI_API_KEY is not configured"
    )

    svc.db.update_settings({"daily_limit": 1})
    svc.gemini = FakeGemini()
    assert client.post("/api/books/dune-1/generate", json={}).status_code == 200
    assert generate() == (429, "Daily generation limit reached (1/1).")


@pytest.mark.parametrize("call", ["text", "image"])
async def test_gemini_error_body_is_logged_without_the_api_key(monkeypatch, caplog, call: str):
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text=f"{INTERNAL_TEXT} api_key:test-key suspended")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.gemini.httpx.AsyncClient",
        lambda **_kw: real_client(transport=httpx.MockTransport(respond)),
    )
    gemini = GeminiClient("test-key", "text", "photo", "oil")
    with pytest.raises(UserFacingError) as caught:
        if call == "text":
            await gemini.build_scene_brief(
                book_title="Dune", author="", passage="x", style="auto", continuity_note=""
            )
        else:
            await gemini.generate_image(prompt="x")
    assert caught.value.message.endswith("403")
    assert INTERNAL_TEXT not in str(caught.value)
    assert INTERNAL_TEXT in caplog.text
    assert "test-key" not in caplog.text

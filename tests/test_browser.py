"""Main user flows of the web app (/) and the browser display (/tv) in a real browser.

The real app runs on a free loopback port with a temporary data folder. Readwise, Gemini and
the Frame are fakes, and every attempt to reach another host is blocked and fails the test.
"""

import asyncio
import io
import os
import re
import socket
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import uvicorn
from conftest import TEST_FAILED
from fastapi.responses import Response
from PIL import Image
from playwright.sync_api import Error, Page, expect, sync_playwright
from test_core import SAMPLE_HTML, FakeFrame, FakeGemini, FakeReadwise, _make_config

from app.db import Database
from app.main import STATIC_DIR, create_app
from app.service import ReadFrameService

TRACE_DIR = Path(__file__).resolve().parent.parent / "test-results"
NOON = datetime(2026, 3, 14, 12, 0, tzinfo=ZoneInfo("Europe/Zurich"))
DESKTOP = {"viewport": {"width": 1280, "height": 800}}
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}

BOOKS = [
    # id, title, author, progress
    ("lighthouse", "The Salt Lighthouse", "Ada Example", 0.62),
    ("observatory", "The Paper Observatory", "Ben Sample", 0.62),
]
PICTURES = [
    # id, title, progress; all from the first book, the last one is on display
    ("pic-harbour", "Harbour at Dawn", 0.1),
    ("pic-stairs", "Spiral Stairs", 0.3),
    ("pic-storm", "Storm Lantern", 0.5),
]

expect.set_options(timeout=10_000)

# ---------- No contact with the outside ----------

_blocked: list[str] | None = None  # Collects attempts while a test server runs.


def _block_network(event: str, args: tuple) -> None:
    if _blocked is None or event not in {
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.sendto",
        "socket.sendmsg",
    }:
        return
    # The app only answers requests; with the fakes in place it has no reason to call anyone.
    target = args[0] if event.startswith("socket.get") else args[-1]
    _blocked.append(f"server: {event} {target}")
    raise PermissionError(f"Network access is blocked in browser tests: {target}")


# An audit hook sees every Python socket, whichever library opens it.
sys.addaudithook(_block_network)


# ---------- Fixtures ----------


class SlowGemini(FakeGemini):
    """Paints only once `finish` is set, or fails with `error`."""

    def __init__(self) -> None:
        super().__init__()
        self.finish = threading.Event()
        self.finish.set()
        self.error: Exception | None = None

    async def generate_image(self, **kwargs):
        while not self.finish.is_set():
            await asyncio.sleep(0.01)
        if self.error:
            raise self.error
        return await super().generate_image(**kwargs)


@pytest.fixture(scope="module")
def browser():
    # Module scope on purpose: an open sync Playwright would break the async tests elsewhere.
    with sync_playwright() as playwright:
        try:
            # Resolver rules also cover what page events cannot see, such as redirects.
            browser = playwright.chromium.launch(
                args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
            )
        except Error as exc:
            if "Executable doesn't exist" not in exc.message:
                raise
            message = "Browser missing. Run: uv run playwright install --only-shell chromium"
            if os.environ.get("CI"):
                pytest.fail(message)
            pytest.skip(message)
        yield browser
        browser.close()


@pytest.fixture
def server(tmp_path: Path, request):
    global _blocked

    cfg = _make_config(tmp_path, api_token=getattr(request, "param", ""))
    db = Database(cfg.db_path, tz=cfg.tz)
    docs = [
        {"id": doc_id, "title": title, "author": author, "reading_progress": progress}
        for doc_id, title, author, progress in BOOKS
    ]
    db.upsert_books_from_readwise(docs)
    gemini = SlowGemini()
    frame = FakeFrame(configured=False)
    service = ReadFrameService(
        config=cfg,
        db=db,
        readwise=FakeReadwise(docs, {doc["id"]: SAMPLE_HTML for doc in docs}),
        gemini=gemini,
        frame=frame,
    )
    for index, (image_id, title, progress) in enumerate(PICTURES):
        Image.new("RGB", (320, 180), (60 * index, 90, 120)).save(cfg.images_dir / f"{image_id}.jpg")
        db.add_image(
            image_id=image_id,
            book_id="lighthouse",
            file_name=f"{image_id}.jpg",
            mime_type="image/jpeg",
            progress=progress,
            scene_title=title,
            prompt="",
            style="museum_oil",
            created_at=(NOON - timedelta(days=3 - index)).isoformat(),
        )

    # The poller stays off, so nothing happens that a test did not ask for.
    app = create_app(config=cfg, service=service, start_poller=False)

    @app.get("/old.js")
    def old_worker(fail: str, version: int):
        # Both old workers matched by pathname. Simulate a failed fetch inside the
        # worker, where page routing cannot intercept it.
        assert version in (3, 4)
        assert fail in {"/", "/static/app.js", "/static/app-v4.js"}
        script = "/static/app.js" if version == 3 else "/static/app-v4.js"
        worker = (STATIC_DIR / "sw.js").read_text().replace("shell-v5", f"shell-v{version}")
        worker = re.sub(
            r"const SHELL = .*?;", f'const SHELL = ["/", "{script}"];', worker, flags=re.S
        )
        worker = worker.replace(
            "fetch(request).then", f"(path === {fail!r} ? Promise.reject() : fetch(request)).then"
        )
        return Response(worker, media_type="text/javascript")

    # uvloop would open connections past the audit hook.
    uv_server = uvicorn.Server(uvicorn.Config(app, loop="asyncio", log_level="warning"))
    sock = socket.create_server(("127.0.0.1", 0))
    _blocked = blocked = []
    thread = threading.Thread(target=uv_server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not uv_server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "Test server did not start"
            time.sleep(0.01)
        yield SimpleNamespace(
            url=f"http://127.0.0.1:{sock.getsockname()[1]}",
            db=db,
            gemini=gemini,
            frame=frame,
            displays=service.broadcaster,
        )
    finally:
        gemini.finish.set()
        uv_server.should_exit = True
        thread.join(timeout=10)
        _blocked = None
    assert not thread.is_alive(), "Test server did not stop"
    assert blocked == []


@pytest.fixture
def open_page(browser, server, request):
    """Open a path in a fresh browser profile. The page clock starts at `now`.

    With `freeze` no timer fires: no polling, and toasts stay. Service workers are blocked by default,
    so every test gets the files under test and never a cached copy.
    """
    contexts = []
    problems: list[str] = []

    def check_url(url: str) -> None:
        if not url.startswith((server.url + "/", "data:")):
            problems.append(f"browser: request to {url}")

    def _open(path: str, *, now: datetime = NOON, freeze: bool = True, **options) -> Page:
        context = browser.new_context(
            base_url=server.url,
            service_workers=options.pop("service_workers", "block"),
            timezone_id="Europe/Zurich",
            **(options or DESKTOP),
        )
        contexts.append(context)
        context.tracing.start(screenshots=True, snapshots=True)
        context.on("request", lambda request: check_url(request.url))
        context.on("weberror", lambda error: problems.append(f"script error: {error.error}"))
        context.clock.install(time=now)
        if freeze:
            context.clock.pause_at(now + timedelta(seconds=1))
        page = context.new_page()
        page.on("websocket", lambda ws: problems.append(f"browser: WebSocket to {ws.url}"))
        page.goto(path)
        return page

    yield _open

    failed = request.node.stash.get(TEST_FAILED, False) or bool(problems)
    for number, context in enumerate(contexts, start=1):
        trace = TRACE_DIR / f"{request.node.name}-{number}.zip"
        context.tracing.stop(path=trace if failed else None)
        context.close()
    assert problems == []


def player(page: Page):
    return page.get_by_role("region", name="On display")


def picture(page: Page, title: str):
    return page.locator("#grid").get_by_role("button", name=title)


# ---------- Web app ----------


def test_start_view_shows_the_gallery_and_the_current_picture(server, open_page):
    page = open_page("/")

    expect(player(page).get_by_role("heading", name="Storm Lantern")).to_be_visible()
    # 1920 px wide means that the sharp picture really loaded, not just its frame.
    expect(player(page).get_by_role("img", name="Storm Lantern")).to_have_js_property(
        "naturalWidth", 1920
    )
    expect(page.locator("#grid button")).to_have_count(3)
    page.get_by_role("link", name="Pictures", exact=True).click()
    expect(picture(page, "Storm Lantern, The Salt Lighthouse, on display")).to_be_visible()
    expect(picture(page, "Harbour at Dawn").locator("img")).to_have_js_property("naturalWidth", 640)

    picture(page, "Spiral Stairs").click()
    expect(page.locator("#moreTitle")).to_have_text("Spiral Stairs")
    page.go_back()
    expect(page.locator("#moreSheet")).to_be_hidden()
    page.go_forward()
    expect(page.locator("#moreSheet")).to_be_visible()
    assert server.db.get_settings()["active_image_id"] == "pic-storm"
    page.locator("#detailHistory").click()
    expect(player(page).get_by_role("heading", name="Spiral Stairs")).to_be_visible()
    player(page).get_by_role("button", name="Previous picture").click()
    expect(player(page).get_by_role("heading", name="Harbour at Dawn")).to_be_visible()

    # The web app must never count as a display, because displays enable paid generation.
    assert server.displays.client_count == 0


@pytest.mark.parametrize("device", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_brand_logo_follows_the_chosen_theme(open_page, device):
    page = open_page("/#settings", **device, color_scheme="dark")
    logo = page.locator(".brand:visible svg[aria-hidden=true]")
    black, white, red = (0, 0, 0), (255, 255, 255), (255, 75, 58)

    def color_at(x: float, y: float) -> tuple[int, ...]:
        # Only rendered pixels show what is inside <use>, including inherited SVG rules.
        shot = Image.open(io.BytesIO(logo.screenshot())).convert("RGB")
        return shot.getpixel((int(x * shot.width), int(y * shot.height)))

    for theme, system, frame in [
        ("light", "dark", black),
        ("dark", "light", white),
        ("system", "light", black),
        ("system", "dark", white),
    ]:
        page.emulate_media(color_scheme=system)
        page.locator("#theme").select_option(theme)
        expect(logo).to_be_visible()
        assert color_at(0.04, 0.36) == frame, (theme, system)
        assert color_at(0.7, 0.75) == red, (theme, system)
        # No tile behind the frame.
        assert color_at(0.3, 0.36) not in (frame, red), (theme, system)


def test_phone_opens_a_picture_and_keeps_a_favourite(open_page):
    page = open_page("/", **PHONE)

    expect(player(page).get_by_role("heading", name="Storm Lantern")).to_be_visible()
    page.get_by_role("link", name="Pictures", exact=True).tap()
    for tab in ("Books", "More", "Pictures"):
        page.get_by_role("link", name=tab, exact=True).tap()
        expect(page.get_by_role("heading", name=tab, exact=True)).to_be_visible()
        if tab == "More":
            expect(page.locator("#page-settings")).to_contain_text("Database backup")
            expect(page.locator("#backupSummary")).to_contain_text("Verified")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), tab

    picture(page, "Harbour at Dawn").tap()
    page.locator("#detailHistory").tap()
    expect(player(page).get_by_role("heading", name="Harbour at Dawn")).to_be_in_viewport()
    heart = player(page).get_by_role("button", name="Favourite")
    heart.tap()
    expect(heart).to_have_attribute("aria-pressed", "true")

    page.goto("/#pictures")
    page.reload()
    page.get_by_role("button", name="Favourites").tap()
    expect(page.locator("#grid button")).to_have_count(1)
    expect(picture(page, "Harbour at Dawn")).to_be_visible()


def test_book_can_be_switched_on_and_off(server, open_page):
    page = open_page("/#books")
    switch = page.get_by_role("switch", name="Paint The Paper Observatory")
    painted = page.get_by_role("heading", name="Painted while you read")

    expect(switch).not_to_be_checked()
    expect(painted).to_be_hidden()
    switch.click()
    expect(painted).to_be_visible()
    page.reload()
    expect(switch).to_be_checked()
    assert [b["doc_id"] for b in server.db.list_books() if b["enabled"]] == ["observatory"]

    switch.click()
    expect(painted).to_be_hidden()
    page.reload()
    expect(switch).not_to_be_checked()
    assert not any(b["enabled"] for b in server.db.list_books())
    assert server.gemini.calls == []


def test_new_picture_is_painted_in_the_chosen_style(server, open_page):
    server.gemini.finish.clear()
    page = open_page("/#books")

    page.locator("#bookList").get_by_role("button", name="The Paper Observatory").click()
    sheet = page.get_by_role("dialog", name="New picture for The Paper Observatory")
    sheet.get_by_role("radio", name="Watercolour").click()
    expect(sheet.get_by_role("radio", name="Watercolour")).to_have_attribute("aria-checked", "true")
    assert not server.gemini.calls
    sheet.get_by_role("button", name="Paint (paid)").dblclick()

    expect(player(page).get_by_role("button", name="Painting")).to_be_disabled()
    server.gemini.finish.set()
    expect(page.get_by_role("status")).to_have_text("Painted “Scene 1: Storm Over Caladan”")
    expect(player(page).get_by_role("heading", name="Scene 1")).to_be_visible()
    expect(player(page).get_by_role("button", name="New picture")).to_be_enabled()

    page.goto("/#pictures")
    expect(picture(page, "Scene 1: Storm Over Caladan")).to_have_accessible_name(
        re.compile("The Paper Observatory, on display$")
    )
    assert [call["style"] for call in server.gemini.image_calls] == ["watercolor"]
    assert "FUTURE SPOILER" not in server.gemini.calls[0]["passage"]


def test_failed_painting_shows_a_clear_message_and_can_be_repeated(server, open_page):
    server.gemini.error = RuntimeError("internal detail from 192.0.2.7")
    page = open_page("/")
    message = "Painting failed. See the server log for details."
    notice = player(page).get_by_role("alert")

    def paint() -> None:
        player(page).get_by_role("button", name="New picture").click()
        page.get_by_role("button", name="Paint (paid)").click()

    paint()
    expect(page.get_by_role("status")).to_have_text(message)
    expect(notice).to_have_text(message)
    expect(page.locator("#grid button")).to_have_count(3)

    server.gemini.error = None
    paint()
    expect(page.locator("#grid button")).to_have_count(4)
    expect(notice).to_be_hidden()


def test_ending_the_reading_session_brings_back_the_own_art(server, open_page):
    server.frame.configured = server.frame.reachable = True
    page = open_page("/")

    page.locator('[data-tab="pictures"]').click()
    picture(page, "Spiral Stairs").click()
    assert not server.frame.uploaded
    page.get_by_role("button", name="Show on Frame").click()
    expect(page.get_by_role("status")).to_have_text("Shown on your Frame")
    assert server.frame.current_content_id == "MY_RF_001"

    restore = page.get_by_role("button", name="Restore my art")
    restore.click()
    expect(page.get_by_role("status")).to_have_text("Your own art is back")
    expect(restore).to_be_hidden()
    assert server.frame.restored == [("MY_F0018", "MY-C0002", ["MY_RF_001"])]


# ---------- Browser display ----------


def test_tv_shows_the_current_picture_and_follows_a_change(server, open_page):
    tv = open_page("/tv", freeze=False)
    visible = tv.locator(".art-layer.visible")

    first = tv.request.get("/api/tv/current").json()["image_url"]
    assert server.db.get_settings()["active_image_id"] == "pic-storm"
    expect(visible).to_have_attribute("src", first)
    expect(visible).to_have_js_property("naturalWidth", 1920)
    expect(tv.locator("#idle")).to_have_css("opacity", "0")

    app = open_page("/")
    expect(player(app).get_by_text("Connected")).to_be_visible()
    app.locator('[data-tab="pictures"]').click()
    picture(app, "Harbour at Dawn").click()
    app.get_by_role("button", name="Show on display").click()
    # Must arrive as a live update: the page's own polling only runs every 30 seconds.
    expect(visible).not_to_have_attribute("src", first)
    expect(visible).to_have_attribute("src", tv.request.get("/api/tv/current").json()["image_url"])
    assert server.db.get_settings()["active_image_id"] == "pic-harbour"
    assert tv.request.get(first).status == 404
    expect(visible).to_have_count(1)
    assert server.displays.client_count == 1


def test_tv_dims_in_the_evening_unless_switched_off(open_page):
    tv = open_page("/tv", freeze=False, now=NOON.replace(hour=20, minute=30))
    stage = tv.locator("#stage")

    expect(tv.locator(".art-layer.visible")).to_have_count(1)
    expect(stage).not_to_contain_class("night-dim")
    tv.clock.fast_forward("45:00")
    expect(stage).to_contain_class("night-dim")

    app = open_page("/#settings")
    app.locator("#deviceSummary").click()
    app.get_by_role("switch", name="Dim the browser display").click()
    expect(app.get_by_role("status")).to_have_text("Saved")
    expect(stage).not_to_contain_class("night-dim")


@pytest.mark.parametrize("server", ["sample"], indirect=True)
@pytest.mark.parametrize("device", [DESKTOP, PHONE])
def test_account_transition_and_expired_settings(server, open_page, device):
    page = open_page("/#settings", **device)
    page.get_by_label("Access token", exact=True).fill("sample")
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("#backupSummary")).to_contain_text("Verified")
    page.reload()
    expect(page.locator("#backupSummary")).to_contain_text("Verified")
    page.locator("#accountPanel summary").click()
    page.locator("#accountAction").click()
    sheet = page.locator("#accessSheet")
    sheet.get_by_label("Setup code").fill(
        (server.db.db_path.parent / "setup-code").read_text().strip()
    )

    def sign_in():
        sheet.get_by_label("Username").fill("reader")
        sheet.get_by_label("Password", exact=True).fill("sample password")
        sheet.locator("#accessSubmit").click()
        expect(sheet).not_to_be_visible()

    sign_in()
    expect(page.locator("#accessNote")).to_contain_text("Signed in as reader")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#paintingPanel summary").click()
    limit = page.locator("#set-limit")
    limit.fill("23")
    with server.db._connect() as conn:
        conn.execute("UPDATE sessions SET last_used='2000-01-01T00:00:00+00:00'")
    limit.press("Tab")
    expect(sheet).to_be_visible()
    expect(limit).to_have_value("23")
    sign_in()
    expect(page.get_by_role("status")).to_have_text("Saved")
    assert server.db.get_settings()["daily_limit"] == 23
    page.goto("/#books")
    page.locator("#bookList").get_by_role("button", name="The Paper Observatory").click()
    with server.db._connect() as conn:
        conn.execute("DELETE FROM sessions")
    page.get_by_role("button", name="Paint (paid)").click()
    expect(sheet).to_be_visible()
    assert server.gemini.calls == []
    sign_in()
    expect(page.get_by_role("status")).to_contain_text("Painted")
    assert len(server.gemini.image_calls) == 1
    assert server.displays.client_count == 0


@pytest.mark.parametrize("server", ["sample"], indirect=True)
def test_cancel_then_background_expiry_preserves_draft(server, open_page):
    page = open_page("/#settings")
    sheet = page.locator("#accessSheet")
    sheet.locator("#switchAccess").click()
    sheet.get_by_label("Setup code").fill(
        (server.db.db_path.parent / "setup-code").read_text().strip()
    )

    def login():
        sheet.locator("#username").fill("reader")
        sheet.locator("#password").fill("sample password")
        sheet.locator("#accessSubmit").click()
        expect(sheet).to_be_hidden()

    def expire():
        with server.db._connect() as conn:
            conn.execute("DELETE FROM sessions")

    login()
    page.locator("#paintingPanel summary").click()
    limit = page.locator("#set-limit")
    expect(limit).to_have_value("15")
    limit.fill("27")
    expire()
    limit.press("Tab")
    expect(sheet).to_be_visible()
    sheet.locator("#cancelAccess").click()
    resume = page.get_by_role("button", name="Sign in again")
    expect(resume).to_be_visible()
    expect(page.locator("#browse")).to_be_hidden()
    expect(page.locator("#player")).to_be_hidden()
    page.clock.fast_forward(12000)
    expect(sheet).to_be_hidden()
    resume.click()
    login()
    expect(limit).to_have_value("27")
    assert server.db.get_settings()["daily_limit"] == 15
    limit.fill("28")
    expire()
    page.clock.fast_forward(12000)
    expect(resume).to_be_visible()
    expect(sheet).to_be_hidden()
    expect(page.locator("#player")).to_be_hidden()
    resume.click()
    login()
    expect(limit).to_have_value("28")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_role("status")).to_have_text("Saved")
    assert server.db.get_settings()["daily_limit"] == 28
    page.goto("/#books")
    page.locator("#bookList").get_by_role("button", name="The Paper Observatory").click()
    expire()
    page.get_by_role("button", name="Paint (paid)").click()
    sheet.locator("#cancelAccess").click()
    resume.click()
    login()
    page.locator('[data-tab="books"]').click()
    expect(page.locator("#bookList")).to_be_visible()
    assert server.gemini.calls == []
    assert server.displays.client_count == 0


def test_lost_paint_response_does_not_replay(server, open_page):
    page = open_page("/")

    def lose_response(route):
        # The server already finished painting before the connection failed.
        assert route.fetch().ok
        route.abort()

    page.route("**/generate", lose_response)
    player(page).get_by_role("button", name="New picture").click()
    page.get_by_role("button", name="Paint (paid)").click()
    expect(page.locator("#grid button")).to_have_count(4)
    page.clock.fast_forward(12000)
    assert len(server.gemini.image_calls) == 1


@pytest.mark.parametrize("failure", ["network", "500"])
def test_failed_limit_save_keeps_visible_draft_until_explicit_retry(server, open_page, failure):
    page = open_page("/#settings", **PHONE)
    page.locator("#paintingPanel summary").click()
    limit = page.locator("#set-limit")
    notice = page.locator("#draftNotice")
    expect(limit).to_have_value("15")
    writes = []

    def fail_first_write(route):
        writes.append(route.request.post_data_json)
        if len(writes) > 1:
            route.continue_()
        elif failure == "network":
            route.abort()
        else:
            route.fulfill(status=500, json={"detail": "Save failed"})

    page.route("**/api/settings", fail_first_write)
    limit.fill("5")
    limit.press("Tab")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("Unsaved changes")
    expect(notice).to_contain_text("Last confirmed daily limit: 15")
    assert server.db.get_settings()["daily_limit"] == 15
    server.db.update_settings({"interval_minutes": 17})
    page.clock.fast_forward(12000)
    expect(page.locator("#set-interval")).to_have_value("17")
    expect(limit).to_have_value("5")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("Last confirmed daily limit: 15")
    assert writes == [{"daily_limit": 5}]

    notice.get_by_role("button", name="Save changes").click()
    expect(notice).to_be_hidden()
    assert server.db.get_settings()["daily_limit"] == 5
    limit.fill("6")
    limit.press("Tab")
    expect(page.locator("#connections")).to_contain_text("0 of 6")
    expect(notice).to_be_hidden()
    assert writes == [{"daily_limit": 5}, {"daily_limit": 5}, {"daily_limit": 6}]


def test_settings_wait_for_initial_state_before_accepting_changes(server, open_page):
    page = open_page("/#settings")
    expect(page.locator("#set-dim")).to_be_checked()
    early_clicks = []

    def delay_state(route):
        # Try the switch while the first settings response is still pending.
        switch = page.locator("#set-dim")
        switch.evaluate("el => el.click()")
        early_clicks.append(switch.is_checked())
        route.continue_()

    page.route("**/api/state", delay_state, times=1)
    page.reload()
    expect(page.locator("#set-limit")).to_have_value("15")
    assert early_clicks == [False]
    page.locator("#deviceSummary").click()
    switch = page.get_by_role("switch", name="Dim the browser display")
    expect(switch).to_be_checked()
    switch.click()
    expect(page.get_by_role("status")).to_have_text("Saved")
    assert not server.db.get_settings()["night_dim_enabled"]


def install_old(page, fail, version=3):
    # Recreate the previous script address and incompatible DOM. Running the
    # cached script with new markup would trigger an unguarded write in v3.
    path = "/static/app.js" if version == 3 else "/static/app-v4.js"
    html = f'<div id="mini"></div><script src="{path}"></script>'
    script = (
        'fetch("/api/settings", {method:"PATCH"});' if version == 3 else 'throw Error("old script")'
    )
    page.evaluate(
        """async ([fail, version, path, html, script]) => {
        const sw = navigator.serviceWorker;
        await sw.register("/old.js?version=" + version + "&fail=" + fail);
        await sw.ready;
        if (!sw.controller) await new Promise(resolve => sw.addEventListener("controllerchange", resolve, {once:true}));
        const cache = await caches.open("readframe-shell-v" + version);
        await cache.put("/", new Response(html, {headers: {"Content-Type": "text/html; charset=utf-8"}}));
        await cache.put(path, new Response(script, {headers: {"Content-Type": "text/javascript"}}));
    }""",
        [fail, version, path, html, script],
    )


def check_v5(page):
    assert (
        page.evaluate("""async () => {
        const sw = navigator.serviceWorker;
        if (!sw.controller.scriptURL.endsWith("/sw.js"))
            await new Promise(resolve => sw.addEventListener("controllerchange", resolve, {once:true}));
        const worker = sw.controller;
        if (worker.state !== "activated")
            await new Promise(resolve => worker.addEventListener("statechange", resolve, {once:true}));
        return worker.state;
    }""")
        == "activated"
    )
    assert page.evaluate("caches.keys()") == ["readframe-shell-v5"]


@pytest.mark.parametrize(
    "version,fail", [(3, "/"), (3, "/static/app.js"), (4, "/"), (4, "/static/app-v4.js")]
)
def test_installed_pwa_upgrade(server, open_page, version, fail):
    page = open_page("/api/health", service_workers="allow")
    install_old(page, fail, version)
    page.add_init_script(
        "Object.defineProperty(document, 'prerendering', {value:true, configurable:true})"
    )
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method == "PATCH" else None)
    page.goto("/?painting=start")
    expect(page.locator("#manageKeys")).to_have_count(1)
    expect(page.locator("#backupSummary")).to_contain_text("Verified")
    check_v5(page)
    assert not writes
    page.evaluate("""() => {
        Object.defineProperty(document, 'prerendering', {value:false});
        document.dispatchEvent(new Event('prerenderingchange'));
    }""")
    expect(page.get_by_role("status")).to_contain_text("Painting started")
    assert len(writes) == 1
    page.context.set_offline(True)
    page.goto("/")
    expect(page.locator("#playerOffline")).to_be_visible()
    expect(page.locator("#manageKeys")).to_have_count(1)
    assert len(writes) == 1


def test_interrupted_pwa_upgrade_can_retry_without_script(server, open_page):
    page = open_page("/api/health", service_workers="allow")
    install_old(page, "/static/app.js")
    page.route("**/static/app-v5.js", lambda route: route.abort())
    scripts = []
    page.on(
        "request", lambda req: scripts.append(req.url) if req.resource_type == "script" else None
    )
    page.goto("/")
    assert page.evaluate("caches.keys()") == ["readframe-shell-v3"]
    page.context.set_offline(True)
    page.goto("/")
    retry = page.get_by_role("link", name="Try again")
    expect(retry).to_be_visible()
    expect(page.get_by_text("Check your connection and try again.")).to_be_visible()
    expect(page.locator("#browse")).to_be_hidden()
    expect(page.locator("#player")).to_be_hidden()
    page.goto("/?painting=start")
    expect(retry).to_be_visible()
    assert (
        scripts
        and all(
            url.endswith(("/static/app-v5.js", "/static/preferences.js", "/static/de.js"))
            for url in scripts
        )
        and any(url.endswith("/static/app-v5.js") for url in scripts)
    )
    page.unroute("**/static/app-v5.js")
    page.context.set_offline(False)
    retry.click()
    expect(page.locator("#backupSummary")).to_contain_text("Verified")
    expect(retry).to_have_count(0)
    check_v5(page)
    assert server.db.get_settings()["paused"]
    assert not server.gemini.calls


@pytest.mark.parametrize("server", ["sample"], indirect=True)
def test_shortcuts_wait_for_activation_and_sign_in(server, open_page):
    page = open_page("/api/health", service_workers="allow")
    install_old(page, "/")
    page.goto("/#settings")
    expect(page.locator("#manageKeys")).to_have_count(1)
    check_v5(page)
    page.get_by_label("Access token", exact=True).fill("sample")
    page.locator("#accessSubmit").click()
    expect(page.locator("#backupSummary")).to_contain_text("Verified")
    page.reload()
    expect(page.locator("#backupSummary")).to_contain_text("Verified")
    page.locator("#accountPanel summary").click()
    page.locator("#accountAction").click()
    page.locator("#setupCode").fill((server.db.db_path.parent / "setup-code").read_text().strip())
    page.locator("#username").fill("reader")
    page.locator("#password").fill("sample password")
    page.locator("#accessSubmit").click()
    expect(page.locator("#accessNote")).to_contain_text("Signed in")
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method == "PATCH" else None)
    page.add_init_script(
        "Object.defineProperty(document, 'prerendering', {value:true, configurable:true})"
    )
    for action in ("start", "stop"):
        if action == "stop":
            page.context.clear_cookies()
        page.goto("/?painting=" + action)
        if action == "stop":
            page.locator("#username").fill("reader")
            page.locator("#password").fill("sample password")
            page.locator("#accessSubmit").click()
        expect(page.locator("#accessNote")).to_contain_text("Signed in")
        expect(page.locator("#backupSummary")).to_contain_text("Verified")
        assert not writes
        page.evaluate("""() => {
            Object.defineProperty(document, 'prerendering', {value:false});
            document.dispatchEvent(new Event('prerenderingchange'));
        }""")
        expect(page.get_by_role("status")).to_contain_text(
            "Painting " + ("started" if action == "start" else "stopped")
        )
        assert server.db.get_settings()["paused"] == (action == "stop")
        assert len(writes) == 1
        writes.clear()
    assert not server.gemini.calls


@pytest.mark.parametrize("device", [DESKTOP, PHONE, {"viewport": {"width": 320, "height": 640}}])
def test_manage_program_keys(server, open_page, device):
    page = open_page("/#settings", **device)
    manage = page.locator("#manageKeys")
    expect(manage).to_be_hidden()
    page.locator("#accountPanel summary").click()
    page.locator("#accountAction").click()
    page.locator("#setupCode").fill((server.db.db_path.parent / "setup-code").read_text().strip())
    page.locator("#username").fill("reader")
    page.locator("#password").fill("sample password")
    page.locator("#accessSubmit").click()
    manage.click()
    page.locator("#keyName").fill("Monitor" * 9)
    page.locator("#createKey").click()
    key = page.locator("#newKey")
    expect(key).to_be_visible()
    bearer = {"Authorization": "Bearer " + key.input_value()}
    page.locator("#closeKeys").click()
    expect(key).to_have_value("")
    assert page.request.get("/api/v1/status", headers=bearer).ok
    manage.click()
    expect(page.locator("#keyList")).to_contain_text("Last used")
    assert page.locator("#keySheet .sheet-scroll").evaluate(
        "el => el.scrollWidth <= el.clientWidth"
    )
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Revoke").click()
    expect(page.locator("#keyList")).to_be_empty()
    assert page.request.get("/api/v1/status", headers=bearer).status == 401
    assert not server.gemini.calls and not server.displays.client_count


@pytest.mark.parametrize("width", [320, 412, 1440])
def test_german_navigation_and_device_preferences(server, open_page, width):
    page = open_page(
        "/", locale="de-CH", color_scheme="dark", viewport={"width": width, "height": 820}
    )
    expect(page.locator("html")).to_have_attribute("lang", "de")
    expect(page.locator("#sceneTitle")).to_have_text("Storm Lantern")
    expect(page.locator("#sessionText")).to_contain_text("Automatik aus")
    for name in ["Anzeige", "Bilder", "Bücher", "Mehr"]:
        page.get_by_role("link", name=name, exact=True).click()
        expect(page.get_by_role("link", name=name, exact=True)).to_have_attribute(
            "aria-current", "page"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#theme").select_option("light")
    page.locator("#page-settings .language").select_option("en")
    expect(page.locator("#h-settings")).to_have_text("More")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    page.locator("#page-settings .language").select_option("")
    expect(page.locator("#h-settings")).to_have_text("Mehr")
    page.get_by_role("link", name="Bilder").click()
    page.locator("#bookFilter").select_option("lighthouse")
    page.locator("#stars").click()
    expect(page.locator("#gridEmpty")).to_be_visible()
    expect(page.locator("#gridEmpty")).to_contain_text("Keine Favoriten")
    page.locator("#resetFilter").click()
    picture(page, "Spiral Stairs").click()
    page.locator("#detailFav").click()
    expect(page.locator("#detailFav")).to_contain_text("entfernen")
    assert server.db.get_settings()["active_image_id"] == "pic-storm"
    assert server.displays.client_count == 0 and not server.gemini.calls


@pytest.mark.parametrize("server", ["sample"], indirect=True)
def test_language_at_unlock_and_daily_limit(server, open_page):
    page = open_page("/", locale="fr-CH", **PHONE)
    expect(page.locator("#accessTitle")).to_have_text("Entsperren")
    page.locator("#tokenInput").fill("wrong")
    page.locator("#accessSubmit").click()
    expect(page.locator("#accessError")).to_have_text("Prüfe den Zugangstoken.")
    page.locator("#accessSheet .language").select_option("en")
    expect(page.locator("#tokenInput")).to_have_value("wrong")
    server.db.update_settings({"daily_limit": 1})
    server.db.record_generation_event(
        book_id="lighthouse", outcome="generated", model_used="example"
    )
    page.locator("#tokenInput").fill("sample")
    page.locator("#accessSubmit").click()
    page.locator("#paintLabel").click()
    expect(page.locator("#paintQuota")).to_have_text("Daily limit reached")
    expect(page.locator("#paintGo")).to_be_disabled()
    assert not server.gemini.calls


def test_disconnected_frame_keeps_restore_target(server, open_page):
    server.frame.configured = server.frame.reachable = True
    page = open_page("/#pictures")
    picture(page, "Harbour at Dawn").click()
    page.locator("#detailShow").click()
    expect(page.locator("#restoreBtn")).to_be_visible()
    server.frame.reachable = False
    page.locator("#restoreBtn").click()
    expect(page.locator("#displayState")).to_have_text("Not reachable")
    assert server.db.get_frame_session()["previous_content_id"] == "MY_F0018"
    server.frame.reachable = True
    page.locator("#reconnect").click()
    expect(page.locator("#displayState")).to_have_text("Art Mode is on")
    assert not server.frame.restored and not server.gemini.calls
    page.locator("#restoreBtn").click()
    expect(page.locator("#restoreBtn")).to_be_hidden()
    assert server.frame.current_content_id == "MY_F0018"


def test_reconnecting_does_not_confirm_a_failed_frame_push(server, open_page):
    server.frame.configured = server.frame.reachable = True
    page = open_page("/#pictures")
    picture(page, "Harbour at Dawn").click()
    page.locator("#detailShow").click()
    expect(page.locator("#restoreBtn")).to_be_visible()
    server.frame.reachable = False
    page.locator('[data-tab="pictures"]').click()
    picture(page, "Spiral Stairs").click()
    page.locator("#detailShow").click()
    expect(page.locator("#displayState")).to_have_text("Not reachable")
    assert server.db.get_settings()["active_image_id"] == "pic-stairs"
    server.frame.reachable = True
    page.locator("#reconnect").click()
    expect(page.locator("#displayState")).to_have_text("Art Mode is on")
    assert server.frame.current_content_id == "MY_RF_001"
    expect(page.locator("#showBtn")).to_be_visible()
    page.locator('[data-tab="pictures"]').click()
    expect(picture(page, "Harbour at Dawn, The Salt Lighthouse, on display")).to_be_visible()
    picture(page, "Spiral Stairs").click()
    page.locator("#detailShow").click()
    expect(page.get_by_role("status")).to_have_text("Shown on your Frame")
    expect(page.locator("#sceneTitle")).to_be_visible()
    expect(page.locator("#sceneTitle")).to_have_text("Spiral Stairs")
    expect(page.locator("#showBtn")).to_be_hidden()
    assert server.frame.current_content_id == "MY_RF_002"

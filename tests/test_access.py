from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.config import load_config
from app.main import create_app

ORIGIN = {"Origin": "http://testserver"}
TOKEN = {"X-API-Token": "sample"}
LOGIN = {"username": "reader", "password": "sample password"}


@pytest.fixture
def protected(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("READFRAME_API_TOKEN", "sample")
    return create_app(config=load_config(), start_poller=False)


def test_transition(protected, tmp_path):
    client = TestClient(protected)
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/state?token=sample").status_code == 200
    assert client.patch("/api/settings", headers=TOKEN, json={"daily_limit": 9}).is_success
    assert (
        client.patch(
            "/api/settings", headers=TOKEN | {"Origin": "https://other.example.com"}, json={}
        ).status_code
        == 403
    )
    code = tmp_path / "setup-code"
    assert code.stat().st_mode & 0o777 == 0o600
    data = LOGIN | {"code": code.read_text().strip()}
    assert client.post("/api/account/setup", json=data).status_code == 403
    assert (
        client.post("/api/account/setup", headers=ORIGIN, json=data | {"code": "wrong"}).status_code
        == 401
    )

    def setup(_):
        return TestClient(protected, headers=ORIGIN).post("/api/account/setup", json=data)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(r.status_code for r in pool.map(setup, range(2))) == [200, 409]
    assert not code.exists()
    assert client.get("/api/state", headers=TOKEN).json()["settings"]["daily_limit"] == 9
    assert client.get("/api/state").status_code == 401


def setup_client(app, tmp_path, scheme="http"):
    base = scheme + "://testserver"
    client = TestClient(app, base_url=base, headers={"Origin": base, "X-Forwarded-Proto": "https"})
    response = client.post(
        "/api/account/setup", json=LOGIN | {"code": (tmp_path / "setup-code").read_text()}
    )
    assert response.is_success
    cookie = response.headers.get_list("set-cookie")[0].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert ("secure" in cookie) == (scheme == "https")
    return client


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_device_sessions(protected, tmp_path, scheme):
    from app.account import reset

    client = setup_client(protected, tmp_path, scheme)
    assert (
        client.patch("/api/settings", json={"daily_limit": 8}).json()["settings"]["daily_limit"]
        == 8
    )
    assert client.get("/api/state", headers={"X-API-Token": "wrong"}).status_code == 401
    assert client.get("/api/account", headers=TOKEN).status_code == 403
    other = TestClient(protected, headers=ORIGIN)
    assert other.post("/api/account/login", json=LOGIN).is_success
    assert other.cookies["readframe_session"] != client.cookies["readframe_session"]
    assert other.post("/api/account/logout").is_success
    assert other.get("/api/state").status_code == 401
    assert other.post("/api/account/login", json=LOGIN).is_success
    assert client.post(
        "/api/account/password", json=LOGIN | {"new_password": "replacement password"}
    ).is_success
    assert other.get("/api/state").status_code == 401
    assert client.get("/api/state").is_success
    reset(tmp_path / "readframe.db", "reset password")
    assert client.get("/api/state").status_code == 401
    assert other.post("/api/account/login", json=LOGIN | {"password": "reset password"}).is_success
    del other.headers["Origin"]
    assert other.patch("/api/settings", json={}).status_code == 403


@pytest.mark.parametrize("same_name", [True, False])
def test_parallel_attempts(protected, tmp_path, same_name):
    setup_client(protected, tmp_path)

    def fail(i):
        client = TestClient(
            protected, headers=ORIGIN, client=(f"192.0.2.{i}" if same_name else "192.0.2.1", 1234)
        )
        return client.post(
            "/api/account/login",
            json={"username": "reader" if same_name else str(i), "password": "wrong"},
        ).status_code

    with ThreadPoolExecutor(6) as pool:
        assert sorted(pool.map(fail, range(6))) == [400] * 5 + [429]


def test_public_tv_is_current_derivative_only(protected, monkeypatch):
    from PIL import Image

    svc = protected.state.service
    svc.db.upsert_books_from_readwise([{"id": "story", "title": "Private story"}])
    for key in ("first", "second"):
        Image.new("RGB", (32, 18)).save(svc.config.images_dir / f"{key}.png")
        svc.db.add_image(
            image_id=key,
            book_id="story",
            file_name=f"{key}.png",
            mime_type="image/png",
            progress=0.25,
            scene_title="Private",
            prompt="",
            style="museum_oil",
        )
    guest = TestClient(protected, headers=ORIGIN)
    for size in ("tv", "thumb", "full"):
        assert guest.get(f"/api/images/second/file?size={size}").status_code == 401
    assert guest.post("/api/images/first/show").status_code == 401
    assert guest.get("/tv").is_success
    payload = guest.get("/api/tv/current").json()
    assert set(payload) == {"active", "image_id", "image_url", "night_dim_enabled"}
    assert "second" not in str(payload)
    url = payload["image_url"]
    response = guest.get(url + "?size=full")
    assert response.headers["content-type"] == "image/jpeg"
    assert "no-store" in response.headers["cache-control"]
    assert guest.get("/api/tv/current").json() == payload
    assert svc.broadcaster.client_count == 0
    for key in ("first", "second"):
        assert guest.post(f"/api/images/{key}/show", headers=TOKEN).is_success
        assert guest.get(url).status_code == 404

    def broken(*args, **kwargs):
        raise OSError()

    monkeypatch.setattr("app.service.ensure_derivative", broken)
    assert guest.get(guest.get("/api/tv/current").json()["image_url"]).status_code == 404


def test_open_app_remains_open_and_redacts_invalid_input(protected, tmp_path, monkeypatch):
    monkeypatch.delenv("READFRAME_API_TOKEN")
    app = create_app(config=load_config(), start_poller=False)
    guest = TestClient(app, headers=ORIGIN)
    assert TestClient(app).patch("/api/settings", json={"daily_limit": 12}).status_code == 403
    assert guest.patch("/api/settings", json={"daily_limit": 12}).is_success
    setup_client(app, tmp_path)
    assert guest.get("/api/account").json() == {
        "configured": True,
        "protected": False,
        "username": None,
    }
    assert guest.get("/api/state").json()["settings"]["daily_limit"] == 12
    assert guest.patch("/api/settings", json={"daily_limit": 13}).is_success
    response = guest.post("/api/account/login", json={"password": ["never echo"]})
    assert response.status_code == 422 and "never echo" not in response.text


def test_reset_during_login_cannot_issue_session(protected, tmp_path, monkeypatch):
    from app import account

    setup_client(protected, tmp_path)
    original = account.password_hash

    def during_check(password, salt=""):
        result = original(password, salt)
        if salt:
            account.reset(tmp_path / "readframe.db", "reset password")
        return result

    monkeypatch.setattr(account, "password_hash", during_check)
    client = TestClient(protected, headers=ORIGIN)
    assert client.post("/api/account/login", json=LOGIN).status_code == 401
    assert client.get("/api/state").status_code == 401


def test_session_idle_boundary_and_proxy_origin(protected, tmp_path):
    from datetime import UTC, datetime, timedelta

    from app.account import digest

    db = protected.state.service.db
    setup_client(protected, tmp_path)
    proxy = TestClient(
        protected,
        base_url="http://example.com",
        headers={"Origin": "https://example.com", "X-Forwarded-Proto": "https"},
    )
    result = proxy.post("/api/account/login", json=LOGIN)
    assert "Secure" in result.headers.get_list("set-cookie")[0]
    cookie = proxy.cookies["readframe_session"]
    assert proxy.get("/api/state").status_code == 401
    https = "https://example.com"
    assert proxy.patch(https + "/api/settings", json={"daily_limit": 17}).is_success
    now = datetime.now(UTC)
    for days in (89, 90):
        with db._connect() as conn:
            assert (
                conn.execute(
                    "UPDATE sessions SET last_used=? WHERE digest=?",
                    ((now - timedelta(days=days)).isoformat(), digest(cookie)),
                ).rowcount
                == 1
            )
        # The proxy forwards plain HTTP without Origin on a GET.
        upstream = TestClient(
            protected,
            base_url="http://example.com",
            headers={"Cookie": f"readframe_session={cookie}"},
        )
        response = upstream.get("/api/state")
        if days == 89:
            assert "Secure" in response.headers["set-cookie"]
            assert response.json()["settings"]["daily_limit"] == 17
            with db._connect() as conn:
                assert (
                    conn.execute(
                        "SELECT last_used FROM sessions WHERE digest=?", (digest(cookie),)
                    ).fetchone()[0]
                    >= now.isoformat()
                )
        else:
            assert response.status_code == 401


def test_v1_gallery_survives_upgrade_and_setup(monkeypatch, tmp_path):
    from PIL import Image

    from app import backup, migrations

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("READFRAME_API_TOKEN", "sample")
    cfg = load_config()
    cfg.images_dir.mkdir()
    picture = cfg.images_dir / "sample.png"
    Image.new("RGB", (32, 18)).save(picture)
    with backup.connect(cfg.db_path) as conn:
        migrations.initial_schema(conn)
        conn.execute("PRAGMA user_version=1")
        conn.execute("INSERT INTO books(doc_id,title) VALUES('book','Title')")
        conn.execute("""INSERT INTO images(id,book_id,file_name,mime_type,progress,scene_title,prompt,style,favorite,created_at)
        VALUES('picture','book','sample.png','image/png',0.3,'Sample','','museum_oil',1,'2026-01-01T00:00:00+00:00')""")
    app = create_app(config=cfg, start_poller=False)
    old = TestClient(app, headers=TOKEN)
    assert old.get("/api/state").json()["images"][0]["favorite"]
    signed_in = setup_client(app, tmp_path)
    for client in (old, signed_in):
        assert client.get("/api/images/picture/file").content == picture.read_bytes()
    old.headers.pop("X-API-Token")
    assert old.get("/api/images/picture/file?size=thumb").is_success
    assert old.get("/api/state").status_code == 401
    assert old.post("/api/images/picture/show", headers=ORIGIN).status_code == 401
    assert TestClient(app).get("/api/images/picture/file").status_code == 401


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_active_cookie_renewal(protected, tmp_path, scheme):
    from datetime import UTC, datetime, timedelta

    client = setup_client(protected, tmp_path, scheme)
    cookie = client.cookies["readframe_session"]
    db = protected.state.service.db
    for days in (80, 80, 80, 80, 80, 90):
        with db._connect() as conn:
            conn.execute(
                "UPDATE sessions SET last_used=?",
                ((datetime.now(UTC) - timedelta(days=days)).isoformat(),),
            )
        result = client.get("/api/state")
        if days == 90:
            assert result.status_code == 401
            assert "set-cookie" not in result.headers
        else:
            renewal = result.headers["set-cookie"]
            assert f"readframe_session={cookie}" in renewal
            assert "Max-Age=34560000" in renewal
            assert "HttpOnly" in renewal and "SameSite=strict" in renewal
            assert ("Secure" in renewal) == (scheme == "https")


@pytest.mark.parametrize("protected_mode", [False, True])
def test_program_keys(monkeypatch, tmp_path, protected_mode):
    from app.account import digest

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    if protected_mode:
        monkeypatch.setenv("READFRAME_API_TOKEN", "sample")
    app = create_app(config=load_config(), start_poller=False)
    owner = setup_client(app, tmp_path, "https")
    guest = TestClient(app)
    keys = "/api/account/keys"
    status = "/api/v1/status"
    assert guest.get(keys).status_code == 401
    assert guest.post(keys, headers=ORIGIN, json={"name": "Monitor"}).status_code == 401
    assert guest.get(keys, headers=TOKEN).status_code == 403
    assert (
        owner.post(
            keys, headers={"Origin": "https://other.example.com"}, json={"name": "Monitor"}
        ).status_code
        == 403
    )
    assert owner.post(keys, json={"name": "  "}).status_code == 422
    created = owner.post(keys, json={"name": "Monitor"})
    assert "no-store" in created.headers["cache-control"]
    raw = created.json()["key"]
    bearer = {"Authorization": "Bearer " + raw}
    other = {"Authorization": "Bearer " + owner.post(keys, json={"name": "Other"}).json()["key"]}
    listed = owner.get(keys).json()
    assert listed[1] == {"id": 1, "name": "Monitor", "last_used": None}
    with app.state.service.db._connect() as conn:
        assert conn.execute("SELECT digest FROM program_keys WHERE id=1").fetchone()[0] == digest(
            raw
        )
    for headers in ({}, TOKEN, {"X-API-Token": raw}, {"Authorization": "Basic " + raw}):
        assert owner.get(status, headers=headers, params={"token": raw}).status_code == 401
    assert (
        guest.get(status, headers=bearer | {"Origin": "https://other.example.com"}).status_code
        == 403
    )
    assert owner.get(status, headers=list(bearer.items()) * 2).status_code == 401
    paths = app.openapi()["paths"]
    for path, operations in paths.items():
        for method, operation in operations.items():
            assert operation["x-access"] in {"open", "read", "write"}
            if operation.get("x-program-key"):
                assert (method, path, operation["x-access"]) == ("get", status, "read")
                continue
            result = owner.request(method, path, headers=TOKEN | bearer, params={"token": "sample"})
            assert result.status_code == 403, (method, path)
            invalid = owner.request(
                method, path, headers=TOKEN | {"Authorization": "Bearer invalid"}
            )
            assert invalid.status_code == 401
    assert owner.get(keys).json() == listed
    result = guest.get(status, headers=bearer)
    assert result.json() == {"painting_enabled": False}
    assert "set-cookie" not in result.headers
    schema = app.openapi()["components"]["schemas"]["ProgramStatus"]
    assert set(result.json()) == set(schema["required"]) == set(schema["properties"])
    assert owner.get(keys).json()[1]["last_used"]
    assert owner.patch("/api/settings", json={"paused": False}).is_success
    assert owner.get(status, headers=TOKEN | bearer).json() == {"painting_enabled": True}
    assert guest.delete(keys + "/1", headers=ORIGIN).status_code == 401
    assert owner.delete(keys + "/1").is_success
    assert owner.get(status, headers=bearer | TOKEN).status_code == 401
    assert owner.get("/api/state?token=sample", headers=bearer | TOKEN).status_code == 401
    assert guest.get(status, headers=other).is_success
    assert guest.get("/api/state", headers=TOKEN).is_success
    assert owner.get("/api/state").is_success


def test_program_upgrade_from_040(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from app import backup, migrations
    from app.account import digest

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("READFRAME_API_TOKEN", "sample")
    cfg = load_config()
    with backup.connect(cfg.db_path) as conn:
        migrations.initial_schema(conn)
        migrations.account_schema(conn)
        conn.execute("PRAGMA user_version=2")
        conn.execute("INSERT INTO account VALUES(1,'reader','unused')")
        conn.execute(
            "INSERT INTO sessions VALUES(?,?,0)", (digest("device"), datetime.now(UTC).isoformat())
        )
        conn.execute("UPDATE settings SET value='13' WHERE key='daily_limit'")
    app = create_app(config=cfg, start_poller=False)
    client = TestClient(app, headers=ORIGIN, cookies={"readframe_session": "device"})
    assert client.get("/api/state").json()["settings"]["daily_limit"] == 13
    assert client.get("/api/account").json()["username"] == "reader"
    key = client.post("/api/account/keys", json={"name": "Monitor"}).json()["key"]
    restarted = TestClient(create_app(config=cfg, start_poller=False))
    assert restarted.get("/api/v1/status", headers={"Authorization": "Bearer " + key}).is_success
    assert restarted.get("/api/state", headers=TOKEN).is_success
    (saved,) = cfg.backup_dir.glob("before-v3-*.db")
    backup.verify(saved)
    with backup.connect(saved, readonly=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
        assert conn.execute("SELECT username FROM account").fetchone() == ("reader",)

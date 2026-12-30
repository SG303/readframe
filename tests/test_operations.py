import shutil
import sqlite3
import tomllib
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import backup, migrations
from app.config import load_config
from app.db import Database
from app.main import create_app


def test_package_version(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    with TestClient(create_app(config=load_config(), start_poller=False)) as client:
        health = client.get("/api/health").json()
        schema = client.get("/openapi.json").json()
        assert (health.get("version"), schema["info"]["version"]) == (version, version)


def test_proxy_and_unavailable_database(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    cfg = load_config()
    app = create_app(config=cfg, start_poller=False)
    headers = {"Host": "example.com", "Origin": "https://example.com", "X-Forwarded-Proto": "https"}
    with TestClient(app, headers=headers) as client:
        assert client.get("/").status_code == 200
        response = client.patch("/api/settings", json={"daily_limit": 7})
        assert response.json()["settings"]["daily_limit"] == 7
        assert client.get("/api/state").json()["status"]["backup"]["at"]
        cfg.db_path.rename(tmp_path / "offline.db")
        assert client.get("/api/health").status_code == 503
        assert not cfg.db_path.exists()


def legacy(path):
    with closing(backup.connect(path)) as conn, conn:
        migrations.initial_schema(conn)
        conn.execute("UPDATE settings SET value='8' WHERE key='daily_limit'")
        conn.execute("INSERT INTO books(doc_id,title,enabled) VALUES ('story','Story',1)")
        conn.execute("UPDATE frame_session SET active=1, previous_content_id='sample'")


def test_upgrade_and_restart(tmp_path):
    path = tmp_path / "readframe.db"
    legacy(path)
    db = Database(path)
    assert db.get_settings()["daily_limit"] == 8
    assert db.get_book("story")["enabled"]
    assert db.get_frame_session()["previous_content_id"] == "sample"
    (saved,) = db.backups.directory.glob("before-v1-*.db")
    with closing(backup.connect(saved, readonly=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (0,)
        assert conn.execute("SELECT title FROM books").fetchone() == ("Story",)
    with closing(db._connect()) as conn:
        for pragma, expected in (
            ("user_version", 3),
            ("journal_mode", "wal"),
            ("foreign_keys", 1),
            ("busy_timeout", 5000),
        ):
            assert conn.execute(f"PRAGMA {pragma}").fetchone()[0] == expected
    (previous,) = db.backups.directory.glob("before-v2-*.db")
    with closing(backup.connect(previous, readonly=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert conn.execute("SELECT title FROM books").fetchone() == ("Story",)
    (account_copy,) = db.backups.directory.glob("before-v3-*.db")
    with closing(backup.connect(account_copy, readonly=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
    Database(path)
    assert set(db.backups.directory.glob("before-*.db")) == {saved, previous, account_copy}


@pytest.mark.parametrize("fault", ["directory", "verification", "migration", "future", "unknown"])
def test_upgrade_failure_preserves_database(tmp_path, monkeypatch, fault):
    path = tmp_path / "readframe.db"
    legacy(path)

    def fail(conn):
        conn.execute("DROP TABLE books")
        raise sqlite3.DatabaseError("migration failed")

    def reject(path):
        raise sqlite3.DatabaseError("integrity check failed")

    if fault == "directory":
        (tmp_path / "backups").touch()
    elif fault == "verification":
        monkeypatch.setattr(backup, "verify", reject)
    elif fault == "migration":
        monkeypatch.setattr(migrations, "MIGRATIONS", (fail,))
    else:
        with closing(backup.connect(path)) as conn:
            conn.execute("PRAGMA user_version=99" if fault == "future" else "DROP TABLE images")
    original = path.read_bytes()
    with pytest.raises((OSError, sqlite3.Error, RuntimeError)):
        Database(path)
    assert path.read_bytes() == original
    if fault != "migration":
        assert not list(tmp_path.glob("backups/*.db"))


def test_daily_rotation_restart_and_failure(tmp_path):
    path = tmp_path / "readframe.db"
    db = Database(path)
    directory = db.backups.directory
    (migration_copy,) = directory.glob("before-v2-*.db")
    (program_copy,) = directory.glob("before-v3-*.db")
    unrelated = directory / "before-v1-example.db"
    unrelated.touch()
    now = datetime(2026, 1, 1, 23, 30, tzinfo=UTC)
    for i in range(16):
        db.backups.run(now + timedelta(days=i))
    assert sorted(p.name for p in directory.iterdir()) == [
        unrelated.name,
        migration_copy.name,
        program_copy.name,
        *[f"readframe-2026-01-{day:02}.db" for day in range(4, 18)],
    ]
    last = directory / "readframe-2026-01-17.db"
    stamp = last.stat().st_mtime_ns
    db.update_settings({"daily_limit": 9})
    restarted = Database(path)
    restarted.backups.run(now + timedelta(days=15))
    assert last.stat().st_mtime_ns == stamp
    assert restarted.backups.status["at"] and not restarted.backups.status["failed"]
    last.write_bytes(b"invalid")
    job = Database(path).backups
    job.run(now + timedelta(days=15))
    assert job.status["failed"]
    with pytest.raises(sqlite3.Error):
        backup.verify(last)


def test_daily_failure_is_visible_and_retries(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    directory = tmp_path / "external"
    monkeypatch.setenv("BACKUP_DIR", str(directory))
    Database(tmp_path / "data" / "readframe.db")
    directory.touch()
    app = create_app(config=load_config(), start_poller=False)
    job = app.state.service.db.backups
    job.run()
    status = app.state.service.get_state()["status"]["backup"]
    assert status["failed"] and status["at"]
    directory.unlink()
    job.run()
    assert not job.status["failed"] and len(list(directory.glob("*.db"))) == 1


async def test_restore_into_empty_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "source"))
    cfg = load_config()
    db = Database(cfg.db_path)
    db.upsert_books_from_readwise([{"id": "story", "title": "Story"}])
    cfg.images_dir.mkdir()
    cfg.books_dir.mkdir()
    Image.new("RGB", (32, 18)).save(cfg.images_dir / "scene.jpg")
    (cfg.books_dir / "story.html").write_text("<p>Sample</p>")
    cfg.frame_token_path.write_text("dummy-pairing")
    db.add_image(
        image_id="scene",
        book_id="story",
        file_name="scene.jpg",
        mime_type="image/jpeg",
        progress=0.2,
        scene_title="Scene",
        prompt="",
        style="museum_oil",
    )
    db.set_image_favorite("scene", True)
    db.backups.run()
    (snapshot,) = db.backups.directory.glob("readframe-*.db")
    host = tmp_path / "host"
    for folder in ("books", "images"):
        shutil.copytree(cfg.data_dir / folder, host / folder)
    shutil.copy2(cfg.frame_token_path, host / "frame_token.txt")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "restored"))
    restored = load_config()
    shutil.copytree(host, restored.data_dir)
    shutil.copy2(snapshot, restored.db_path)
    backup.verify(restored.db_path)
    app = create_app(config=restored, start_poller=False)
    service = app.state.service
    assert await service.readwise.get_book_html("story") == "<p>Sample</p>"
    assert service.frame.token_file.read_text() == "dummy-pairing"
    with TestClient(app) as client:
        assert client.get("/api/state").json()["images"][0]["favorite"]
        assert (
            client.get("/api/images/scene/file").content == (host / "images/scene.jpg").read_bytes()
        )


def test_daily_copy_includes_committed_wal_without_sidecars(tmp_path):
    db = Database(tmp_path / "readframe.db")
    with closing(db._connect()) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE settings SET value='11' WHERE key='daily_limit'")
        writer.commit()
        assert (tmp_path / "readframe.db-wal").stat().st_size > 0
        db.backups.run()
        (saved,) = db.backups.directory.glob("readframe-*")
        assert saved.suffix == ".db"
        with closing(sqlite3.connect(saved.as_uri() + "?immutable=1", uri=True)) as copy:
            assert copy.execute(
                "SELECT value FROM settings WHERE key='daily_limit'"
            ).fetchone() == ("11",)


def test_restart_after_interrupted_first_start(tmp_path):
    path = tmp_path / "readframe.db"
    backup.connect(path).close()
    assert path.stat().st_size > 0
    db = Database(path)
    assert db.get_settings()["paused"]
    assert Database(path).healthy()
    for version in (2, 3):
        (saved,) = db.backups.directory.glob(f"before-v{version}-*.db")
        backup.verify(saved)


@pytest.mark.parametrize(
    "statement", ["CREATE TABLE sqliteXdata (id INTEGER)", "PRAGMA application_id=42"]
)
def test_foreign_database_is_not_initialized(tmp_path, statement):
    path = tmp_path / "readframe.db"
    with closing(backup.connect(path)) as conn:
        conn.execute(statement)
    original = path.read_bytes()
    with pytest.raises(RuntimeError, match="Unrecognized"):
        Database(path)
    assert path.read_bytes() == original

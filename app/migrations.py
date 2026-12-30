"""Forward-only schema changes. Append migrations, never edit released ones."""

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from app.backup import connect, snapshot


def initial_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS books (
            doc_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            author TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 0,
            style TEXT NOT NULL DEFAULT 'museum_oil',
            reading_progress REAL NOT NULL DEFAULT 0.0,
            last_generated_progress REAL,
            last_generated_at TEXT,
            last_skipped_at TEXT,
            last_opened_at TEXT,
            updated_at TEXT,
            word_count INTEGER NOT NULL DEFAULT 0,
            continuity_note TEXT NOT NULL DEFAULT '',
            html_cached INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS images (
            id TEXT PRIMARY KEY,
            book_id TEXT NOT NULL,
            file_name TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            progress REAL NOT NULL,
            scene_title TEXT NOT NULL,
            scene_tag TEXT NOT NULL DEFAULT '',
            prompt TEXT NOT NULL,
            style TEXT NOT NULL,
            model_used TEXT NOT NULL DEFAULT '',
            favorite INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (book_id) REFERENCES books(doc_id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS generation_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id TEXT NOT NULL,
            local_day TEXT NOT NULL,
            outcome TEXT NOT NULL,
            model_used TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS frame_session (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            active INTEGER NOT NULL DEFAULT 0,
            previous_content_id TEXT NOT NULL DEFAULT '',
            previous_category_id TEXT NOT NULL DEFAULT '',
            uploaded_content_ids TEXT NOT NULL DEFAULT '[]',
            last_activity_at TEXT NOT NULL DEFAULT ''
        )
    """)
    defaults = {
        "interval_minutes": "15",
        "min_progress_delta": "0.0075",
        "daily_limit": "15",
        "session_idle_minutes": "25",
        "skip_cooldown_minutes": "10",
        "paused": "1",
        "reading_active_at": "",
        "image_size": "2K",
        "night_dim_enabled": "1",
        "active_image_id": "",
    }
    for k, v in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (k, v),
        )
    conn.execute("INSERT OR IGNORE INTO frame_session (id) VALUES (1)")


def account_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE account (
        id INTEGER PRIMARY KEY CHECK (id = 1), username TEXT NOT NULL, password_hash TEXT NOT NULL
    )""")
    conn.execute(
        "CREATE TABLE sessions (digest TEXT PRIMARY KEY, last_used TEXT NOT NULL, secure INTEGER NOT NULL)"
    )
    conn.execute("""CREATE TABLE attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT NOT NULL, name TEXT NOT NULL,
        started TEXT NOT NULL
    )""")


def program_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE program_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        digest TEXT NOT NULL UNIQUE, last_used TEXT
    )""")


MIGRATIONS = (initial_schema, account_schema, program_schema)


def schema(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        name: " ".join(sql.split())
        for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
        )
    }


def migrate(path: Path, directory: Path) -> None:
    version = 0
    existing = path.exists() and path.stat().st_size > 0
    if existing:
        # Inspect before opening for writes, even before switching journal mode.
        with closing(connect(path, readonly=True)) as source:
            version = source.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= len(MIGRATIONS):
                raise RuntimeError(f"Unsupported database version {version}")
            if version == 0 and source.execute("PRAGMA application_id").fetchone()[0]:
                raise RuntimeError("Unrecognized unversioned ReadFrame database")
            # Opening in WAL mode can leave a valid header before the first transaction.
            if (
                version == 0
                and source.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is None
                and source.execute("PRAGMA schema_version").fetchone()[0] == 0
            ):
                existing = False
            elif version == 0:
                with closing(sqlite3.connect(":memory:")) as reference:
                    initial_schema(reference)
                    if schema(source) != schema(reference):
                        raise RuntimeError("Unrecognized unversioned ReadFrame database")
    for number, change in enumerate(MIGRATIONS[version:], version + 1):
        if existing or number > 1:
            snapshot(path, directory / f"before-v{number}-{uuid4().hex}.db")
        with closing(connect(path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            change(conn)
            conn.execute(f"PRAGMA user_version = {number}")

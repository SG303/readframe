import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def local_day_key(tz: ZoneInfo, now: datetime | None = None) -> str:
    dt = now or datetime.now(UTC)
    return dt.astimezone(tz).strftime("%Y-%m-%d")


class Database:
    def __init__(self, db_path: Path, tz: ZoneInfo | None = None) -> None:
        self.db_path = db_path
        self.tz = tz or ZoneInfo("Europe/Zurich")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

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
                );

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
                );

                CREATE TABLE IF NOT EXISTS generation_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_id TEXT NOT NULL,
                    local_day TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    model_used TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS frame_session (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    active INTEGER NOT NULL DEFAULT 0,
                    previous_content_id TEXT NOT NULL DEFAULT '',
                    previous_category_id TEXT NOT NULL DEFAULT '',
                    uploaded_content_ids TEXT NOT NULL DEFAULT '[]',
                    last_activity_at TEXT NOT NULL DEFAULT ''
                );
                """
            )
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

    def get_settings(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw = {r["key"]: r["value"] for r in rows}
        return {
            "interval_minutes": int(raw.get("interval_minutes", "15")),
            "min_progress_delta": float(raw.get("min_progress_delta", "0.0075")),
            "daily_limit": int(raw.get("daily_limit", "15")),
            "session_idle_minutes": int(raw.get("session_idle_minutes", "25")),
            "skip_cooldown_minutes": int(raw.get("skip_cooldown_minutes", "10")),
            "paused": raw.get("paused", "1") == "1",
            "reading_active_at": raw.get("reading_active_at", ""),
            "image_size": raw.get("image_size", "2K"),
            "night_dim_enabled": raw.get("night_dim_enabled", "1") == "1",
            "active_image_id": raw.get("active_image_id", "") or None,
            "saved_motion_timer": raw.get("saved_motion_timer", ""),
        }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        mapping: dict[str, str] = {}
        if "interval_minutes" in updates and updates["interval_minutes"] is not None:
            mapping["interval_minutes"] = str(max(1, min(240, int(updates["interval_minutes"]))))
        if "min_progress_delta" in updates and updates["min_progress_delta"] is not None:
            val = max(0.001, min(0.25, float(updates["min_progress_delta"])))
            mapping["min_progress_delta"] = f"{val:.4f}"
        if "daily_limit" in updates and updates["daily_limit"] is not None:
            mapping["daily_limit"] = str(max(1, min(200, int(updates["daily_limit"]))))
        if "session_idle_minutes" in updates and updates["session_idle_minutes"] is not None:
            mapping["session_idle_minutes"] = str(
                max(5, min(240, int(updates["session_idle_minutes"])))
            )
        if "skip_cooldown_minutes" in updates and updates["skip_cooldown_minutes"] is not None:
            mapping["skip_cooldown_minutes"] = str(
                max(1, min(120, int(updates["skip_cooldown_minutes"])))
            )
        if "paused" in updates and updates["paused"] is not None:
            mapping["paused"] = "1" if updates["paused"] else "0"
            if not updates["paused"]:
                mapping["reading_active_at"] = utc_now_iso()  # The idle timeout starts now.
        if "reading_active_at" in updates:
            mapping["reading_active_at"] = updates["reading_active_at"]
        if "image_size" in updates and updates["image_size"] in {"1K", "2K", "4K"}:
            mapping["image_size"] = updates["image_size"]
        if "night_dim_enabled" in updates and updates["night_dim_enabled"] is not None:
            mapping["night_dim_enabled"] = "1" if updates["night_dim_enabled"] else "0"
        if "active_image_id" in updates:
            mapping["active_image_id"] = updates["active_image_id"] or ""
        if "saved_motion_timer" in updates:
            mapping["saved_motion_timer"] = updates["saved_motion_timer"]

        with self._connect() as conn:
            for k, v in mapping.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, v),
                )
        return self.get_settings()

    def upsert_books_from_readwise(self, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        with self._connect() as conn:
            for d in docs:
                doc_id = str(d.get("id", "")).strip()
                if not doc_id:
                    continue
                title = (d.get("title") or "Untitled").strip()
                author = (d.get("author") or "").strip()
                progress = float(d.get("reading_progress") or 0.0)
                last_opened_at = d.get("last_opened_at")
                updated_at = d.get("updated_at")
                word_count = int(d.get("word_count") or 0)
                conn.execute(
                    """
                    INSERT INTO books (
                        doc_id, title, author, reading_progress,
                        last_opened_at, updated_at, word_count
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(doc_id) DO UPDATE SET
                        title = excluded.title,
                        author = excluded.author,
                        reading_progress = excluded.reading_progress,
                        last_opened_at = excluded.last_opened_at,
                        updated_at = excluded.updated_at,
                        word_count = excluded.word_count
                    """,
                    (doc_id, title, author, progress, last_opened_at, updated_at, word_count),
                )
        return self.list_books()

    def list_books(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM books
                ORDER BY enabled DESC,
                         COALESCE(last_opened_at, '') DESC,
                         COALESCE(updated_at, '') DESC,
                         title ASC
                """
            ).fetchall()
        return [self._row_to_book(r) for r in rows]

    def get_book(self, doc_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM books WHERE doc_id = ?", (doc_id,)).fetchone()
        return self._row_to_book(row) if row else None

    def update_book(
        self,
        doc_id: str,
        *,
        enabled: bool | None = None,
        style: str | None = None,
        continuity_note: str | None = None,
        html_cached: bool | None = None,
        last_generated_progress: float | None = None,
        last_generated_at: str | None = None,
        last_skipped_at: str | None = None,
    ) -> dict[str, Any] | None:
        fields: list[str] = []
        values: list[Any] = []
        if enabled is not None:
            fields.append("enabled = ?")
            values.append(1 if enabled else 0)
        if style is not None:
            fields.append("style = ?")
            values.append(style.strip() or "museum_oil")
        if continuity_note is not None:
            fields.append("continuity_note = ?")
            values.append(continuity_note[:520])
        if html_cached is not None:
            fields.append("html_cached = ?")
            values.append(1 if html_cached else 0)
        if last_generated_progress is not None:
            fields.append("last_generated_progress = ?")
            values.append(float(last_generated_progress))
        if last_generated_at is not None:
            fields.append("last_generated_at = ?")
            values.append(last_generated_at)
        if last_skipped_at is not None:
            fields.append("last_skipped_at = ?")
            values.append(last_skipped_at)

        if fields:
            values.append(doc_id)
            with self._connect() as conn:
                conn.execute(f"UPDATE books SET {', '.join(fields)} WHERE doc_id = ?", values)
        return self.get_book(doc_id)

    def add_image(
        self,
        *,
        image_id: str,
        book_id: str,
        file_name: str,
        mime_type: str,
        progress: float,
        scene_title: str,
        prompt: str,
        style: str,
        scene_tag: str = "",
        model_used: str = "",
        created_at: str | None = None,
        set_active: bool = True,
    ) -> dict[str, Any]:
        ts = created_at or utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO images (
                    id, book_id, file_name, mime_type, progress,
                    scene_title, scene_tag, prompt, style, model_used, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    image_id,
                    book_id,
                    file_name,
                    mime_type,
                    progress,
                    scene_title,
                    scene_tag,
                    prompt,
                    style,
                    model_used,
                    ts,
                ),
            )
            if set_active:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('active_image_id', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (image_id,),
                )
        return self.get_image(image_id)  # type: ignore[return-value]

    def get_image(self, image_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT images.*, books.title AS book_title, books.author AS book_author
                FROM images
                JOIN books ON books.doc_id = images.book_id
                WHERE images.id = ?
                """,
                (image_id,),
            ).fetchone()
        return self._row_to_image(row) if row else None

    def list_images(
        self,
        book_id: str | None = None,
        *,
        favorites_only: bool = False,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if book_id:
            clauses.append("images.book_id = ?")
            params.append(book_id)
        if favorites_only:
            clauses.append("images.favorite = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT images.*, books.title AS book_title, books.author AS book_author
                FROM images
                JOIN books ON books.doc_id = images.book_id
                {where}
                ORDER BY images.created_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._row_to_image(r) for r in rows]

    def set_image_favorite(self, image_id: str, favorite: bool) -> dict[str, Any] | None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE images SET favorite = ? WHERE id = ?",
                (1 if favorite else 0, image_id),
            )
        return self.get_image(image_id)

    def delete_image(self, image_id: str) -> dict[str, Any] | None:
        img = self.get_image(image_id)
        if not img:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM images WHERE id = ?", (image_id,))
            active = conn.execute(
                "SELECT value FROM settings WHERE key = 'active_image_id'"
            ).fetchone()
            if active and active["value"] == image_id:
                latest = conn.execute(
                    "SELECT id FROM images ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
                next_id = latest["id"] if latest else ""
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'active_image_id'",
                    (next_id,),
                )
        return img

    def record_generation_event(
        self,
        *,
        book_id: str,
        outcome: str,
        model_used: str = "",
        detail: str = "",
        now: datetime | None = None,
    ) -> None:
        dt = now or datetime.now(UTC)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO generation_events (book_id, local_day, outcome, model_used, detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    book_id,
                    local_day_key(self.tz, dt),
                    outcome,
                    model_used,
                    detail[:300],
                    dt.isoformat(),
                ),
            )

    def count_generations_today(self, now: datetime | None = None) -> int:
        """Count actual paid image generations today in local timezone (independent of deletions)."""
        day = local_day_key(self.tz, now)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM generation_events WHERE local_day = ? AND outcome = 'generated'",
                (day,),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def get_frame_session(self) -> dict[str, Any]:
        import json

        with self._connect() as conn:
            row = conn.execute("SELECT * FROM frame_session WHERE id = 1").fetchone()
        if not row:
            return {
                "active": False,
                "previous_content_id": "",
                "previous_category_id": "",
                "uploaded_content_ids": [],
                "last_activity_at": "",
            }
        try:
            uploaded = json.loads(row["uploaded_content_ids"] or "[]")
        except ValueError:
            uploaded = []
        return {
            "active": bool(row["active"]),
            "previous_content_id": row["previous_content_id"],
            "previous_category_id": row["previous_category_id"],
            "uploaded_content_ids": uploaded,
            "last_activity_at": row["last_activity_at"],
        }

    def save_frame_session(
        self,
        *,
        active: bool,
        previous_content_id: str,
        previous_category_id: str,
        uploaded_content_ids: list[str],
        last_activity_at: str,
    ) -> dict[str, Any]:
        import json

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE frame_session
                SET active = ?,
                    previous_content_id = ?,
                    previous_category_id = ?,
                    uploaded_content_ids = ?,
                    last_activity_at = ?
                WHERE id = 1
                """,
                (
                    1 if active else 0,
                    previous_content_id,
                    previous_category_id,
                    json.dumps(uploaded_content_ids),
                    last_activity_at,
                ),
            )
        return self.get_frame_session()

    @staticmethod
    def _row_to_book(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["html_cached"] = bool(d["html_cached"])
        return d

    @staticmethod
    def _row_to_image(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["favorite"] = bool(d["favorite"])
        return d

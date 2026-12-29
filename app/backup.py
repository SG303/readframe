import logging
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + ("?mode=ro" if readonly else "")
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.execute("PRAGMA foreign_keys=ON")
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
    return conn


def verify(path: Path) -> None:
    # Published snapshots are closed, standalone files. Do not leave WAL sidecars.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?immutable=1", uri=True)) as copy:
        copy.execute("PRAGMA foreign_keys=ON")
        copy.execute("SELECT 1 FROM settings LIMIT 1")
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("Database backup failed integrity check")


def snapshot(source: Path, target: Path) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as folder:
        temp = Path(folder) / "copy.db"
        temp.touch(mode=0o600)
        with closing(connect(source, readonly=True)) as db, closing(connect(temp)) as copy:
            # sqlite3.backup retries BUSY/LOCKED indefinitely, even with busy_timeout.
            deadline = monotonic() + 5

            def check_lock(status: int, remaining: int, total: int) -> None:
                if (
                    status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                    and monotonic() >= deadline
                ):
                    raise sqlite3.OperationalError("Database locked during backup")

            db.backup(copy, progress=check_lock)
        verify(temp)
        temp.replace(target)


class DailyBackup:
    def __init__(self, path: Path, directory: Path, tz: ZoneInfo):
        self.path = path
        self.directory = directory
        self.tz = tz
        self.completed_day = None
        self.status = {"at": None, "failed": False}

    def run(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        day = now.astimezone(self.tz).date().isoformat()
        if day == self.completed_day:
            return
        target = self.directory / f"readframe-{day}.db"
        try:
            if target.exists():
                verify(target)
            else:
                snapshot(self.path, target)
            at = datetime.fromtimestamp(target.stat().st_mtime, UTC)
            copies = sorted(
                p
                for p in self.directory.iterdir()
                if re.fullmatch(r"readframe-\d{4}-\d{2}-\d{2}\.db", p.name) and p.is_file()
            )
            for old in copies[:-14]:
                old.unlink()
        except (OSError, sqlite3.Error):
            logger.exception("Daily database backup failed")
            self.status = {"at": now.isoformat(), "failed": True}
        else:
            self.completed_day = day
            self.status = {"at": at.isoformat(), "failed": False}

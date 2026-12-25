from datetime import UTC, datetime, timedelta
from typing import Any


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def pick_book_for_auto_generation(
    *,
    books: list[dict[str, Any]],
    settings: dict[str, Any],
    generations_today: int,
    display_present: bool,
    consecutive_failures: int = 0,
    last_failure_at: datetime | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Decide whether automatic generation should run and for which enabled book.

    Returns (selected_book_or_None, reason_code).
    """
    now_dt = now or datetime.now(UTC)

    if settings.get("paused"):
        return None, "paused"

    if not display_present:
        return None, "no_display_present"

    daily_limit = int(settings.get("daily_limit", 15))
    if generations_today >= daily_limit:
        return None, "daily_limit_reached"

    # Bounded exponential backoff after consecutive API failures (2m, 4m, 8m, max 30m).
    if consecutive_failures > 0 and last_failure_at is not None:
        backoff_min = min(30, 2 ** min(consecutive_failures, 5))
        if (now_dt - last_failure_at) < timedelta(minutes=backoff_min):
            return None, "failure_backoff"

    enabled_books = [b for b in books if b.get("enabled")]
    if not enabled_books:
        return None, "no_enabled_books"

    interval_minutes = int(settings.get("interval_minutes", 15))
    skip_cooldown_minutes = int(settings.get("skip_cooldown_minutes", 10))
    min_delta = float(settings.get("min_progress_delta", 0.0075))

    # Global generation cooldown across all books.
    latest_gen_ts: datetime | None = None
    for b in enabled_books:
        ts = parse_iso(b.get("last_generated_at"))
        if ts and (latest_gen_ts is None or ts > latest_gen_ts):
            latest_gen_ts = ts

    if latest_gen_ts is not None and (now_dt - latest_gen_ts) < timedelta(minutes=interval_minutes):
        return None, "interval_not_elapsed"

    # Also honor skip cooldown so dialogue chapters do not query the curator every 60s.
    latest_skip_ts: datetime | None = None
    for b in enabled_books:
        ts = parse_iso(b.get("last_skipped_at"))
        if ts and (latest_skip_ts is None or ts > latest_skip_ts):
            latest_skip_ts = ts

    if latest_skip_ts is not None and (now_dt - latest_skip_ts) < timedelta(
        minutes=skip_cooldown_minutes
    ):
        return None, "skip_cooldown"

    candidates: list[dict[str, Any]] = []
    for b in enabled_books:
        prog = float(b.get("reading_progress") or 0.0)
        if prog < min_delta:
            continue
        last_prog = b.get("last_generated_progress")
        if last_prog is None:
            candidates.append(b)
        elif prog >= float(last_prog) + min_delta:
            candidates.append(b)

    if not candidates:
        return None, "no_progress_change"

    def _activity_key(book: dict[str, Any]) -> tuple[datetime, datetime]:
        upd = parse_iso(book.get("updated_at")) or datetime.min.replace(tzinfo=UTC)
        opn = parse_iso(book.get("last_opened_at")) or datetime.min.replace(tzinfo=UTC)
        return (upd, opn)

    candidates.sort(key=_activity_key, reverse=True)
    return candidates[0], "ready"


def should_stop_painting(
    *,
    settings: dict[str, Any],
    session: dict[str, Any],
    now: datetime,
) -> bool:
    """Return True when painting is on but nothing was read or shown for the idle timeout."""
    if settings["paused"]:
        return False
    seen = [parse_iso(settings["reading_active_at"])]
    if session["active"]:
        seen.append(parse_iso(session["last_activity_at"]))
    last = max((ts for ts in seen if ts), default=None)
    if last is None:
        return True
    return (now - last) >= timedelta(minutes=max(5, settings["session_idle_minutes"]))


def should_end_frame_session(
    *,
    session: dict[str, Any],
    session_idle_minutes: int,
    now: datetime | None = None,
) -> bool:
    """Return True when an active Frame session has exceeded the inactivity timeout."""
    if not session.get("active"):
        return False
    last_act = parse_iso(session.get("last_activity_at"))
    if last_act is None:
        return False
    now_dt = now or datetime.now(UTC)
    return (now_dt - last_act) >= timedelta(minutes=max(5, session_idle_minutes))

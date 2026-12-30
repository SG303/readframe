"""Optional local account. Run python -m app.account to reset its password."""

import getpass
import hashlib
import logging
import os
import secrets
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.backup import connect
from app.config import Config, load_config

COOKIE = "readframe_session"
IDLE = timedelta(days=90)
WORKERS = BoundedSemaphore(2)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password: str, salt: str = "") -> str:
    salt = salt or secrets.token_hex(16)
    with WORKERS:
        key = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=2**17, r=8, p=1, maxmem=160 * 1024**2
        )
    return f"{salt}:{key.hex()}"


def check_origin(request: Request, *, token=False):
    origins = request.headers.getlist("origin")
    host = request.headers["host"].lower()
    if not origins and token:
        return
    if len(origins) != 1 or origins[0].lower() not in (f"http://{host}", f"https://{host}"):
        raise HTTPException(403, "Use the same address as ReadFrame.")


def set_session_cookie(response: Response, raw: str, secure: bool) -> None:
    response.set_cookie(
        COOKIE, raw, httponly=True, samesite="strict", secure=secure, max_age=400 * 86400
    )


def session(request: Request, path: Path) -> str | None:
    raw = request.cookies.get(COOKIE)
    if not raw:
        return None
    now = datetime.now(UTC)
    with closing(connect(path)) as conn, conn:
        row = conn.execute(
            "SELECT last_used,secure FROM sessions WHERE digest=?", (digest(raw),)
        ).fetchone()
        if not row or row[0] <= (now - IDLE).isoformat():
            return None
        if row[0] < (now - timedelta(minutes=1)).isoformat():
            conn.execute(
                "UPDATE sessions SET last_used=? WHERE digest=?", (now.isoformat(), digest(raw))
            )
            # GETs often lack Origin. Preserve the policy chosen at sign-in.
            request.state.renew_session = (raw, bool(row[1]))
        return digest(raw)


@contextmanager
def attempt(path, request, name):
    # Reserve a slot before expensive work, including concurrent requests.
    addr = request.client.host if request.client else ""
    name = digest(name.casefold())
    now = datetime.now(UTC)
    with closing(connect(path)) as conn, conn:
        conn.execute(
            "DELETE FROM attempts WHERE started<=?", ((now - timedelta(minutes=2)).isoformat(),)
        )
        for column, value in (("address", addr), ("name", name)):
            rows = conn.execute(
                f"SELECT started FROM attempts WHERE {column}=? ORDER BY started DESC LIMIT 5",
                (value,),
            ).fetchall()
            if len(rows) == 5 and rows[0][0] > (now - timedelta(minutes=1)).isoformat():
                raise HTTPException(429, "Wait a minute before trying again.")
        slot = conn.execute(
            "INSERT INTO attempts(address,name,started) VALUES(?,?,?)",
            (addr, name, now.isoformat()),
        ).lastrowid
    yield
    with closing(connect(path)) as conn, conn:
        conn.execute("DELETE FROM attempts WHERE id=?", (slot,))


class Credentials(BaseModel):
    username: str = ""
    password: str = ""
    code: str = ""
    new_password: str = ""


class Program(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"\S")


def account_routes(cfg: Config):
    path = cfg.db_path
    code = cfg.data_dir / "setup-code"

    def account():
        with closing(connect(path)) as conn:
            return conn.execute("SELECT username,password_hash FROM account").fetchone()

    if not account():
        if code.exists():
            code.chmod(0o600)
        else:
            with os.fdopen(os.open(code, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
                file.write(secrets.token_urlsafe(24) + "\n")
        logging.getLogger(__name__).info("Account setup code file: %s", code)
    else:
        code.unlink(missing_ok=True)

    def browser(request: Request):
        if (
            "authorization" in request.headers
            or "x-api-token" in request.headers
            or "token" in request.query_params
        ):
            raise HTTPException(403, "Use the account form.")
        if request.method != "GET":
            check_origin(request)

    router = APIRouter(prefix="/api/account", dependencies=[Depends(browser)])

    @router.get("", openapi_extra={"x-access": "open"})
    def status(request: Request):
        user = account()
        return {
            "configured": bool(user),
            "protected": bool(cfg.api_token),
            "username": user[0] if user and session(request, path) else None,
        }

    def signed_in(request: Request):
        if not session(request, path):
            raise HTTPException(401, "Sign in to manage program keys.")

    @router.get("/keys", dependencies=[Depends(signed_in)], openapi_extra={"x-access": "read"})
    def keys():
        with closing(connect(path)) as conn:
            return [
                {"id": number, "name": name, "last_used": used}
                for number, name, used in conn.execute(
                    "SELECT id,name,last_used FROM program_keys ORDER BY id DESC"
                )
            ]

    @router.post("/keys", dependencies=[Depends(signed_in)], openapi_extra={"x-access": "write"})
    def create_key(program: Program):
        raw = secrets.token_urlsafe(32)
        with closing(connect(path)) as conn, conn:
            conn.execute(
                "INSERT INTO program_keys(name,digest) VALUES (?,?)",
                (program.name.strip(), digest(raw)),
            )
        return {"key": raw}

    @router.delete(
        "/keys/{key_id}", dependencies=[Depends(signed_in)], openapi_extra={"x-access": "write"}
    )
    def revoke_key(key_id: int):
        with closing(connect(path)) as conn, conn:
            conn.execute("DELETE FROM program_keys WHERE id=?", (key_id,))
        return {"revoked": True}

    def issue(conn, request, response):
        raw = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        conn.execute("DELETE FROM sessions WHERE last_used<=?", ((now - IDLE).isoformat(),))
        secure = request.headers["origin"].lower().startswith("https://")
        conn.execute(
            "INSERT INTO sessions(digest,last_used,secure) VALUES (?,?,?)",
            (digest(raw), now.isoformat(), secure),
        )
        set_session_cookie(response, raw, secure)
        response.delete_cookie("readframe_gallery", path="/api/images")

    @router.post("/setup", openapi_extra={"x-access": "write"})
    def setup(data: Credentials, request: Request, response: Response):
        name = data.username.strip()
        if not 1 <= len(name) <= 80 or not 12 <= len(data.password) <= 1024:
            raise HTTPException(400, "Enter a name and a password of 12 to 1024 characters.")
        with attempt(path, request, "setup"):
            try:
                expected = code.read_text().strip()
            except FileNotFoundError as exc:
                raise HTTPException(409, "Account already set up.") from exc
            if not expected or not secrets.compare_digest(
                expected.encode(), data.code.strip().encode()
            ):
                raise HTTPException(401, "Check the setup code.")
            hashed = password_hash(data.password)
            with closing(connect(path)) as conn, conn:
                if not conn.execute(
                    "INSERT OR IGNORE INTO account VALUES(1,?,?)", (name, hashed)
                ).rowcount:
                    raise HTTPException(409, "Account already set up.")
                issue(conn, request, response)
            code.unlink(missing_ok=True)

    def authenticate(data, request, response, *, change):
        current = session(request, path) if change else None
        if change and not current:
            raise HTTPException(401, "Sign in again.")
        user = account()
        if not user:
            raise HTTPException(400, "Set up the account first.")
        name = user[0] if change else data.username.strip()
        if len(name) > 80 or len(data.password) > 1024:
            raise HTTPException(400, "Check your account details.")
        with attempt(path, request, name):
            check = password_hash(data.password, user[1].split(":")[0])
            if not secrets.compare_digest(check, user[1]) or name != user[0]:
                raise HTTPException(400, "Check the username and password.")
            if change:
                if not 12 <= len(data.new_password) <= 1024:
                    raise HTTPException(400, "Use 12 to 1024 characters.")
                replacement = password_hash(data.new_password)
            with closing(connect(path)) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                if conn.execute("SELECT password_hash FROM account").fetchone()[0] != user[1]:
                    raise HTTPException(401, "Sign in again.")
                if change:
                    if not conn.execute(
                        "SELECT 1 FROM sessions WHERE digest=?", (current,)
                    ).fetchone():
                        raise HTTPException(401, "Sign in again.")
                    conn.execute("UPDATE account SET password_hash=?", (replacement,))
                    conn.execute("DELETE FROM sessions")
                issue(conn, request, response)

    @router.post("/login", openapi_extra={"x-access": "write"})
    def login(data: Credentials, request: Request, response: Response):
        authenticate(data, request, response, change=False)

    @router.post("/password", openapi_extra={"x-access": "write"})
    def change_password(data: Credentials, request: Request, response: Response):
        authenticate(data, request, response, change=True)

    @router.post("/logout", openapi_extra={"x-access": "write"})
    def logout(request: Request, response: Response):
        with closing(connect(path)) as conn, conn:
            conn.execute(
                "DELETE FROM sessions WHERE digest=?", (digest(request.cookies.get(COOKIE, "")),)
            )
        response.delete_cookie(COOKIE)
        response.delete_cookie("readframe_gallery", path="/api/images")

    return router


def reset(path: Path, password: str):
    if not path.is_file() or not 12 <= len(password) <= 1024:
        raise SystemExit("Check DATA_DIR and use 12 to 1024 characters.")
    hashed = password_hash(password)
    with closing(connect(path)) as conn, conn:
        if not conn.execute("UPDATE account SET password_hash=?", (hashed,)).rowcount:
            raise SystemExit("Set up the account first.")
        conn.execute("DELETE FROM sessions")
        conn.execute("DELETE FROM attempts")


if __name__ == "__main__":
    new = getpass.getpass("New password: ")
    if new != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords differ.")
    reset(load_config().db_path, new)

from __future__ import annotations

import asyncio
from collections import Counter
import json
import hmac
import logging
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.auth import (
    CSRF_COOKIE,
    MAX_ACTIVE_SESSIONS,
    SESSION_COOKIE,
    active_session,
    create_session,
    csrf_matches,
    generate_token,
    prune_sessions,
    renew_session,
    token_digest,
)
from backend import ai, app_settings
from backend.backup import run_scheduled_backup
from backend.insights import InsightEngine, parse_quick_add
from backend.config import ROOT, load_settings, normalize_origin
from backend.tree import NODE_ORDER, NodeTree, json_value
from backend import ai_routes, workspace
from backend import db as _db
from backend.db import (  # main.connect and main.db_path stay importable for tests and tools
    JOURNAL_KINDS,
    NODE_COLUMNS,
    OPEN_STATUSES,
    check_dependency,
    check_move_keeps_dependencies,
    connect,
    encode,
    get_node,
    initialize_database,
    insert_node,
    is_descendant,
    next_position,
    prerequisite_graph,
    prerequisite_pair,
    project_root,
    record_event,
    status_side_effects,
    subtree_ids,
    utc_now,
)

FRONTEND = ROOT / "frontend"
DEPENDENCY_KINDS = ("depends_on", "blocks", "related")
PASSWORD_HASHER = PasswordHasher()
db_path = _db.db_path  # kept as main.db_path for tests and maintenance scripts
logger = logging.getLogger("disclosure")


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in ("error_type", "error_code", "retrying", "max_completion_tokens"):
            value = getattr(record, field, None)
            if value is not None:
                entry[field] = value
        return json.dumps(entry, separators=(",", ":"))


logging.basicConfig(level=logging.INFO, handlers=[logging.StreamHandler()])
for log_handler in logging.getLogger().handlers:
    log_handler.setFormatter(JsonLogFormatter())


async def _backup_scheduler() -> None:
    """Periodically create verified local backups (and remote copies if configured)."""
    while True:
        settings = load_settings()
        if settings.auto_backup_hours <= 0:
            return
        try:
            created = await asyncio.to_thread(run_scheduled_backup, settings)
            if created is not None:
                logger.info("Automatic backup created")
        except Exception as exc:  # never let a backup failure stop the app
            logger.error("Automatic backup failed", extra={"error_type": type(exc).__name__})
        # Check hourly; run_scheduled_backup only backs up when the newest is stale.
        await asyncio.sleep(min(3600, settings.auto_backup_hours * 3600))


@asynccontextmanager
async def lifespan(_: FastAPI):
    load_settings(validate=True)
    initialize_database()
    scheduler = asyncio.create_task(_backup_scheduler())
    try:
        yield
    finally:
        scheduler.cancel()
        try:
            await scheduler
        except (asyncio.CancelledError, Exception):
            pass


initial_settings = load_settings()
app = FastAPI(
    title="DISCLOSURE — Personal Goal Tracker",
    version="0.2.0",
    lifespan=lifespan,
    docs_url=None if initial_settings.production else "/docs",
    redoc_url=None if initial_settings.production else "/redoc",
    openapi_url=None if initial_settings.production else "/openapi.json",
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(initial_settings.allowed_hosts))


def _validate_iso_date(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ValueError("dates must use the YYYY-MM-DD format") from exc


class NodeCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    node_type: str = Field(default="goal", min_length=1, max_length=80)
    parent_id: str | None = None
    position: int | None = None
    status: Literal[
        "not_started", "in_progress", "blocked", "completed", "paused", "cancelled"
    ] = "not_started"
    progress_override: float | None = Field(default=None, ge=0, le=100)
    priority: int = Field(default=3, ge=1, le=5)
    start_date: str | None = None
    due_date: str | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=10000)
    attachments: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    metadata: dict[str, Any] = Field(default_factory=dict, max_length=100)
    canvas_x: float | None = Field(default=None, ge=0, le=100000)
    canvas_y: float | None = Field(default=None, ge=0, le=100000)
    estimate_hours: float | None = Field(default=None, ge=0, le=100000)
    actual_hours: float | None = Field(default=None, ge=0, le=100000)

    @model_validator(mode="after")
    def title_not_blank(self):
        if not self.title.strip():
            raise ValueError("title cannot be blank")
        if self.start_date and self.due_date and self.start_date > self.due_date:
            raise ValueError("start_date cannot be after due_date")
        return self

    @field_validator("start_date", "due_date")
    @classmethod
    def dates_are_iso(cls, value: str | None) -> str | None:
        return _validate_iso_date(value)

    @field_validator("tags")
    @classmethod
    def tags_are_bounded(cls, tags: list[str]) -> list[str]:
        if len(tags) > 50:
            raise ValueError("tags cannot contain more than 50 entries")
        if any(len(tag) > 100 for tag in tags):
            raise ValueError("each tag cannot exceed 100 characters")
        return tags

    @model_validator(mode="after")
    def metadata_and_attachments_are_bounded(self):
        encoded_metadata = encode(self.metadata)
        if len(encoded_metadata) > 65536:
            raise ValueError("metadata cannot exceed 64 KB")
        if len(encode(self.attachments)) > 65536:
            raise ValueError("attachments cannot exceed 64 KB")
        return self


class NodeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=5000)
    node_type: str | None = Field(default=None, min_length=1, max_length=80)
    parent_id: str | None = None
    position: int | None = None
    status: Literal[
        "not_started", "in_progress", "blocked", "completed", "paused", "cancelled"
    ] | None = None
    progress_override: float | None = Field(default=None, ge=0, le=100)
    priority: int | None = Field(default=None, ge=1, le=5)
    start_date: str | None = None
    due_date: str | None = None
    tags: list[str] | None = None
    notes: str | None = Field(default=None, max_length=10000)
    attachments: list[dict[str, Any]] | None = Field(default=None, max_length=100)
    metadata: dict[str, Any] | None = Field(default=None, max_length=100)
    canvas_x: float | None = Field(default=None, ge=0, le=100000)
    canvas_y: float | None = Field(default=None, ge=0, le=100000)
    estimate_hours: float | None = Field(default=None, ge=0, le=100000)
    actual_hours: float | None = Field(default=None, ge=0, le=100000)

    @model_validator(mode="after")
    def title_not_blank(self):
        if self.title is not None and not self.title.strip():
            raise ValueError("title cannot be blank")
        for field in (
            "title",
            "description",
            "node_type",
            "position",
            "status",
            "priority",
            "tags",
            "notes",
            "attachments",
            "metadata",
        ):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self

    @field_validator("start_date", "due_date")
    @classmethod
    def dates_are_iso(cls, value: str | None) -> str | None:
        return _validate_iso_date(value)

    @field_validator("tags")
    @classmethod
    def tags_are_bounded(cls, tags: list[str] | None) -> list[str] | None:
        if tags is not None:
            if len(tags) > 50:
                raise ValueError("tags cannot contain more than 50 entries")
            if any(len(tag) > 100 for tag in tags):
                raise ValueError("each tag cannot exceed 100 characters")
        return tags

    @model_validator(mode="after")
    def metadata_and_attachments_are_bounded(self):
        if self.metadata is not None and len(encode(self.metadata)) > 65536:
            raise ValueError("metadata cannot exceed 64 KB")
        if self.attachments is not None and len(encode(self.attachments)) > 65536:
            raise ValueError("attachments cannot exceed 64 KB")
        return self


class DependencyCreate(BaseModel):
    target_id: str
    kind: Literal["depends_on", "blocks", "related"] = "depends_on"


class LoginPayload(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


DEFAULT_BODY_LIMIT = 1024 * 1024
IMPORT_BODY_LIMIT = 16 * 1024 * 1024
PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/csrf",
    "/api/auth/session",
    "/api/auth/login",
    "/api/auth/logout",
}


def _set_auth_cookies(
    response: Response,
    session_token: str,
    csrf_token: str,
    secure: bool,
    max_age: int,
) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        session_token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )


def _refresh_auth_cookies(request: Request, response: Response, settings, max_age: int) -> None:
    """Re-issue the existing session/CSRF cookies with a renewed lifetime."""
    session_token = request.cookies.get(SESSION_COOKIE)
    csrf_token = request.cookies.get(CSRF_COOKIE)
    if session_token and csrf_token:
        _set_auth_cookies(response, session_token, csrf_token, settings.production, max_age)


def _delete_auth_cookies(response: Response, secure: bool) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=secure, samesite="lax")


def _add_security_headers(response: Response, settings) -> Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "base-uri 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "form-action 'self'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "style-src 'self'; "
        "script-src 'self'; "
        "connect-src 'self'"
    )
    if settings.production:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    return response


def _has_valid_csrf(request: Request, session: sqlite3.Row, secret: str) -> bool:
    cookie_token = request.cookies.get(CSRF_COOKIE)
    header_token = request.headers.get("X-CSRF-Token")
    return (
        csrf_matches(cookie_token, header_token)
        and hmac.compare_digest(
            token_digest(cookie_token or "", secret), session["csrf_hash"]
        )
    )


@app.middleware("http")
async def protect_private_api(request: Request, call_next):
    path = request.url.path
    settings = load_settings()
    if path.startswith("/api/") and request.method in {"POST", "PATCH", "PUT", "DELETE"}:
        body_limit = IMPORT_BODY_LIMIT if path == "/api/import" else DEFAULT_BODY_LIMIT
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > body_limit:
                    return _add_security_headers(JSONResponse(
                        status_code=413,
                        content={"detail": "Request body too large"},
                        headers={"Cache-Control": "no-store"},
                    ), settings)
            except ValueError:
                return _add_security_headers(JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid request body length"},
                    headers={"Cache-Control": "no-store"},
                ), settings)

        body = await request.body()
        if len(body) > body_limit:
            return _add_security_headers(JSONResponse(
                status_code=413,
                content={"detail": "Request body too large"},
                headers={"Cache-Control": "no-store"},
            ), settings)
        request._body = body

        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        if origin is not None or referer is not None:
            try:
                request_origin = (
                    normalize_origin(origin)
                    if origin is not None
                    else normalize_origin(referer or "", allow_referer_path=True)
                )
            except ValueError:
                request_origin = None
            if request_origin not in settings.trusted_origins:
                return _add_security_headers(JSONResponse(
                    status_code=403,
                    content={"detail": "Origin not allowed"},
                    headers={"Cache-Control": "no-store"},
                ), settings)
        # Originless clients still need valid CSRF proof in the route/session checks below.

    renewed_max_age: int | None = None
    if path.startswith("/api/") and path not in PUBLIC_API_PATHS:
        try:
            with connect() as connection:
                session = active_session(
                    connection,
                    request.cookies.get(SESSION_COOKIE),
                    settings.session_secret,
                )
                if session is None:
                    response = JSONResponse(
                        status_code=401, content={"detail": "Authentication required"}
                    )
                    _delete_auth_cookies(response, settings.production)
                    response.headers["Cache-Control"] = "no-store"
                    return _add_security_headers(response, settings)
                if request.method not in {"GET", "HEAD", "OPTIONS"} and not _has_valid_csrf(
                    request, session, settings.session_secret
                ):
                    response = JSONResponse(
                        status_code=403, content={"detail": "CSRF token missing or invalid"}
                    )
                    response.headers["Cache-Control"] = "no-store"
                    return _add_security_headers(response, settings)
                renewed_max_age = renew_session(
                    connection, session, settings.session_ttl_seconds
                )
        except sqlite3.Error as exc:
            logger.error(
                "Database operation failed",
                extra={"error_type": type(exc).__name__},
            )
            response = JSONResponse(
                status_code=503, content={"detail": "Database temporarily unavailable"}
            )
            response.headers["Cache-Control"] = "no-store"
            return _add_security_headers(response, settings)

    response = await call_next(request)
    if renewed_max_age is not None:
        _refresh_auth_cookies(request, response, settings, renewed_max_age)
    _add_security_headers(response, settings)
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(sqlite3.Error)
async def handle_database_error(_: Request, exc: sqlite3.Error) -> JSONResponse:
    logger.error(
        "Database operation failed",
        extra={"error_type": type(exc).__name__},
    )
    return JSONResponse(
        status_code=503, content={"detail": "Database temporarily unavailable"}
    )


def _login_client_key(request: Request, secret: str) -> str:
    address = request.client.host if request.client is not None else "unknown"
    return token_digest(address, secret)


def _account_login_key(secret: str) -> str:
    return token_digest("disclosure-single-account", secret)


CLIENT_LOGIN_WINDOW_SECONDS = 3600
ACCOUNT_LOGIN_WINDOW_SECONDS = 24 * 3600


def _record_login_attempt(
    connection: sqlite3.Connection,
    key: str,
    account_wide: bool,
    now: int,
) -> None:
    previous = connection.execute(
        "SELECT failures, window_started_at FROM login_attempts WHERE client_key_hash = ?",
        (key,),
    ).fetchone()
    window_seconds = (
        ACCOUNT_LOGIN_WINDOW_SECONDS if account_wide else CLIENT_LOGIN_WINDOW_SECONDS
    )
    if previous is None or now - previous["window_started_at"] >= window_seconds:
        failures = 1
        window_started_at = now
    else:
        failures = previous["failures"] + 1
        window_started_at = previous["window_started_at"]

    if account_wide:
        if failures >= 40:
            blocked_until = now + 3600
        elif failures >= 20:
            blocked_until = now + 1800
        elif failures >= 10:
            blocked_until = now + 900
        else:
            blocked_until = None
    else:
        blocked_until = now + 900 if failures >= 5 else None

    connection.execute(
        """INSERT INTO login_attempts
           (client_key_hash, failures, window_started_at, blocked_until)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(client_key_hash) DO UPDATE SET
               failures = excluded.failures,
               window_started_at = excluded.window_started_at,
               blocked_until = excluded.blocked_until""",
        (key, failures, window_started_at, blocked_until),
    )


def _reserve_login_attempt(
    client_key: str,
    account_key: str,
    now: int | None = None,
) -> int | None:
    """Atomically reserve a login attempt before the expensive password check."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            current_time = int(time.time()) if now is None else now
            connection.execute(
                "DELETE FROM login_attempts WHERE window_started_at <= ? "
                "AND (blocked_until IS NULL OR blocked_until <= ?)",
                (
                    current_time - ACCOUNT_LOGIN_WINDOW_SECONDS,
                    current_time,
                ),
            )
            keys = tuple(dict.fromkeys((client_key, account_key)))
            blocked_until = []
            for key in keys:
                row = connection.execute(
                    "SELECT blocked_until FROM login_attempts WHERE client_key_hash = ?",
                    (key,),
                ).fetchone()
                if (
                    row is not None
                    and row["blocked_until"] is not None
                    and row["blocked_until"] > current_time
                ):
                    blocked_until.append(row["blocked_until"])
            if blocked_until:
                retry_after = max(blocked_until) - current_time
                connection.rollback()
                return retry_after

            _record_login_attempt(connection, client_key, False, current_time)
            if account_key != client_key:
                _record_login_attempt(connection, account_key, True, current_time)
            connection.commit()
            return None
        except BaseException:
            connection.rollback()
            raise


def _reset_login_protection(
    connection: sqlite3.Connection, client_key: str, account_key: str
) -> None:
    connection.execute(
        "DELETE FROM login_attempts WHERE client_key_hash IN (?, ?)",
        (client_key, account_key),
    )


def _set_csrf_cookie(response: Response, token: str, secure: bool, max_age: int) -> None:
    response.set_cookie(
        CSRF_COOKIE,
        token,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )


@app.get("/api/auth/csrf")
def issue_csrf_token(response: Response) -> dict[str, str]:
    settings = load_settings()
    token = generate_token()
    _set_csrf_cookie(response, token, settings.production, settings.session_ttl_seconds)
    return {"csrf_token": token}


@app.get("/api/auth/session")
def read_session(request: Request, response: Response) -> dict[str, Any]:
    settings = load_settings()
    with connect() as connection:
        session = active_session(
            connection,
            request.cookies.get(SESSION_COOKIE),
            settings.session_secret,
        )
        if session is None:
            return {"authenticated": False}
        max_age = renew_session(connection, session, settings.session_ttl_seconds)
        if max_age is None:
            max_age = max(1, session["expires_at"] - int(time.time()))
        csrf_token = request.cookies.get(CSRF_COOKIE)
        if not csrf_token or not hmac.compare_digest(
            token_digest(csrf_token, settings.session_secret), session["csrf_hash"]
        ):
            csrf_token = generate_token()
            connection.execute(
                "UPDATE auth_sessions SET csrf_hash = ? WHERE token_hash = ?",
                (token_digest(csrf_token, settings.session_secret), session["token_hash"]),
            )
        _set_auth_cookies(
            response,
            request.cookies.get(SESSION_COOKIE) or "",
            csrf_token,
            settings.production,
            max_age,
        )
        return {"authenticated": True, "csrf_token": csrf_token}


@app.post("/api/auth/login")
def login(payload: LoginPayload, request: Request, response: Response) -> dict[str, bool | str]:
    settings = load_settings()
    csrf_cookie = request.cookies.get(CSRF_COOKIE)
    if not csrf_matches(csrf_cookie, request.headers.get("X-CSRF-Token")):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid")

    client_key = _login_client_key(request, settings.session_secret)
    account_key = _account_login_key(settings.session_secret)
    retry_after = _reserve_login_attempt(client_key, account_key)
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many sign-in attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    try:
        password_valid = PASSWORD_HASHER.verify(settings.password_hash, payload.password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        password_valid = False
    if not password_valid:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    now = int(time.time())
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _reset_login_protection(connection, client_key, account_key)
            # Rotate this browser's previous session; other devices stay signed in.
            previous_token = request.cookies.get(SESSION_COOKIE)
            if previous_token:
                connection.execute(
                    "DELETE FROM auth_sessions WHERE token_hash = ?",
                    (token_digest(previous_token, settings.session_secret),),
                )
            prune_sessions(connection, now, MAX_ACTIVE_SESSIONS - 1)
            session_token, csrf_token, expires_at = create_session(
                connection, settings.session_secret, now, settings.session_ttl_seconds
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    _set_auth_cookies(
        response,
        session_token,
        csrf_token,
        settings.production,
        expires_at - now,
    )
    return {"authenticated": True, "csrf_token": csrf_token}


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> Response:
    settings = load_settings()
    session_token = request.cookies.get(SESSION_COOKIE)
    with connect() as connection:
        session = active_session(connection, session_token, settings.session_secret)
        if session is not None:
            if not _has_valid_csrf(request, session, settings.session_secret):
                raise HTTPException(status_code=403, detail="CSRF token missing or invalid")
            connection.execute(
                "DELETE FROM auth_sessions WHERE token_hash = ?", (session["token_hash"],)
            )
        elif not csrf_matches(
            request.cookies.get(CSRF_COOKIE),
            request.headers.get("X-CSRF-Token"),
        ):
            raise HTTPException(status_code=403, detail="CSRF token missing or invalid")
    _delete_auth_cookies(response, settings.production)
    response.status_code = 204
    response.body = b""
    return response


def serialize_node(
    connection: sqlite3.Connection,
    node_id: str,
    aggregation: str = "equal",
    include_children: bool = True,
) -> dict[str, Any]:
    """Serialize one node (and optionally its subtree) from a single tree snapshot."""
    return NodeTree.load(connection, aggregation).serialize(node_id, include_children)


def node_response(
    connection: sqlite3.Connection, node_id: str, status_code: int = 200
) -> JSONResponse:
    return JSONResponse(serialize_node(connection, node_id), status_code=status_code)


def validate_node_hierarchy(connection: sqlite3.Connection) -> None:
    parent_by_id = {
        row["id"]: row["parent_id"]
        for row in connection.execute("SELECT id,parent_id FROM nodes").fetchall()
    }
    for node_id, parent_id in parent_by_id.items():
        if parent_id is not None and parent_id not in parent_by_id:
            raise HTTPException(
                status_code=500,
                detail=f"Stored node hierarchy has a missing parent for node {node_id}",
            )

    completed: set[str] = set()
    for node_id in parent_by_id:
        path: set[str] = set()
        current_id: str | None = node_id
        while current_id is not None and current_id not in completed:
            if current_id in path:
                raise HTTPException(
                    status_code=500,
                    detail="Stored node hierarchy contains a cycle",
                )
            path.add(current_id)
            current_id = parent_by_id[current_id]
        completed.update(path)


@app.get("/api/health")
def health() -> dict[str, str]:
    try:
        with connect() as connection:
            connection.execute("SELECT 1").fetchone()
    except sqlite3.Error as exc:
        logger.error(
            "Health check database query failed",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok"}


@app.get("/api/nodes")
def list_nodes(aggregation: Literal["leaves", "equal", "weighted"] = "equal") -> JSONResponse:
    # Returned directly: the nested tree is already plain JSON data, and skipping
    # response-model serialization is faster and has no nesting-depth limit.
    with connect() as connection:
        validate_node_hierarchy(connection)
        return JSONResponse(NodeTree.load(connection, aggregation).roots())


@app.post("/api/nodes", status_code=201)
def create_node(payload: NodeCreate) -> JSONResponse:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if payload.parent_id is not None:
            get_node(connection, payload.parent_id)
        node_id = insert_node(
            connection,
            title=payload.title.strip(),
            description=payload.description,
            node_type=payload.node_type,
            parent_id=payload.parent_id,
            position=payload.position,
            status=payload.status,
            progress_override=payload.progress_override,
            priority=payload.priority,
            start_date=payload.start_date,
            due_date=payload.due_date,
            tags=payload.tags,
            notes=payload.notes,
            attachments=payload.attachments,
            metadata=payload.metadata,
            canvas_x=payload.canvas_x,
            canvas_y=payload.canvas_y,
            estimate_hours=payload.estimate_hours,
            actual_hours=payload.actual_hours,
        )
        record_event(
            connection,
            node_id,
            payload.title.strip(),
            "node.created",
            to_value={
                "title": payload.title.strip(),
                "description": payload.description,
                "node_type": payload.node_type,
                "parent_id": payload.parent_id,
            },
        )
        return node_response(connection, node_id, status_code=201)


@app.get("/api/nodes/{node_id}")
def read_node(node_id: str, aggregation: Literal["leaves", "equal", "weighted"] = "equal") -> dict[str, Any]:
    with connect() as connection:
        get_node(connection, node_id)
        result = serialize_node(connection, node_id, aggregation, include_children=False)
        result["dependencies"] = [
            dict(item)
            for item in connection.execute(
                """SELECT source_id, target_id, kind, created_at FROM dependencies
                   WHERE source_id = ? OR target_id = ? ORDER BY created_at""",
                (node_id, node_id),
            ).fetchall()
        ]
        return result


@app.patch("/api/nodes/{node_id}")
def update_node(node_id: str, payload: NodeUpdate) -> JSONResponse:
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="No fields provided")
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = get_node(connection, node_id)
        final_start = changes.get("start_date", current["start_date"])
        final_due = changes.get("due_date", current["due_date"])
        if ({"start_date", "due_date"} & changes.keys()) and final_start and final_due and final_start > final_due:
            raise HTTPException(status_code=422, detail="Start date cannot be after the due date")
        moved = "parent_id" in changes and changes["parent_id"] != current["parent_id"]
        old_project = project_root(connection, node_id) if moved else None
        if "parent_id" in changes:
            parent_id = changes["parent_id"]
            if parent_id is not None:
                get_node(connection, parent_id)
                if is_descendant(connection, parent_id, node_id):
                    raise HTTPException(status_code=409, detail="A node cannot be moved under itself or its descendants")
            if moved:
                check_move_keeps_dependencies(connection, node_id, parent_id)
            if moved and "position" not in changes:
                changes["position"] = next_position(connection, parent_id)
        if "title" in changes:
            changes["title"] = changes["title"].strip()
        for field in ("tags", "attachments", "metadata"):
            if field in changes:
                changes[field] = encode(changes[field])
        tracked = {
            "status": "status.changed",
            "progress_override": "progress.updated",
            "due_date": "deadline.changed",
        }
        for field, event_type in tracked.items():
            if field in changes and changes[field] != current[field]:
                record_event(
                    connection,
                    node_id,
                    current["title"],
                    event_type,
                    from_value=current[field],
                    to_value=changes[field],
                )
        canvas_fields = {"canvas_x", "canvas_y"} & changes.keys()
        if canvas_fields and any(changes[field] != current[field] for field in canvas_fields):
            record_event(
                connection,
                node_id,
                current["title"],
                "map.position.changed",
                from_value={"x": current["canvas_x"], "y": current["canvas_y"]},
                to_value={
                    "x": changes.get("canvas_x", current["canvas_x"]),
                    "y": changes.get("canvas_y", current["canvas_y"]),
                },
            )
        if "parent_id" in changes and changes["parent_id"] != current["parent_id"]:
            record_event(
                connection,
                node_id,
                current["title"],
                "node.moved",
                from_value=current["parent_id"],
                to_value=changes["parent_id"],
            )
        if "position" in changes and changes["position"] != current["position"]:
            record_event(
                connection,
                node_id,
                current["title"],
                "node.reordered",
                from_value=current["position"],
                to_value=changes["position"],
            )
        untracked = [
            field
            for field in changes
            if field not in tracked and field not in {"parent_id", "canvas_x", "canvas_y"}
        ]
        if untracked:
            record_event(connection, node_id, changes.get("title", current["title"]), "node.updated", to_value={field: changes[field] for field in untracked})
        changes["updated_at"] = utc_now()
        if "status" in changes:
            changes.update(status_side_effects(changes["status"], current["status"], changes["updated_at"]))
        assignments = ", ".join(f"{field} = ?" for field in changes)
        connection.execute(
            f"UPDATE nodes SET {assignments} WHERE id = ?",
            (*changes.values(), node_id),
        )
        if "position" in changes:
            siblings = connection.execute(
                "SELECT id FROM nodes WHERE parent_id IS ? ORDER BY position, created_at, id",
                (changes.get("parent_id", current["parent_id"]),),
            ).fetchall()
            sibling_ids = [row["id"] for row in siblings]
            sibling_ids.remove(node_id)
            new_position = max(0, min(int(changes["position"]), len(sibling_ids)))
            sibling_ids.insert(new_position, node_id)
            for position, sibling_id in enumerate(sibling_ids):
                connection.execute(
                    "UPDATE nodes SET position = ? WHERE id = ?",
                    (position, sibling_id),
                )
            if "parent_id" in changes and changes["parent_id"] != current["parent_id"]:
                old_siblings = connection.execute(
                    "SELECT id FROM nodes WHERE parent_id IS ? ORDER BY position, created_at, id",
                    (current["parent_id"],),
                ).fetchall()
                for position, sibling in enumerate(old_siblings):
                    connection.execute(
                        "UPDATE nodes SET position = ? WHERE id = ?",
                        (position, sibling["id"]),
                    )
        if moved:
            new_project = project_root(connection, node_id)
            if new_project != old_project:
                # Journal entries about the moved blocks follow them to their new project.
                moved_ids = subtree_ids(connection, node_id)
                placeholders = ",".join("?" for _ in moved_ids)
                connection.execute(
                    f"UPDATE journal_entries SET project_id = ? WHERE node_id IN ({placeholders})",
                    (new_project, *moved_ids),
                )
        return node_response(connection, node_id)


@app.delete("/api/nodes/{node_id}", status_code=204)
def delete_node(node_id: str) -> Response:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        node = get_node(connection, node_id)
        snapshot = _subtree_snapshot(connection, node_id)
        record_event(
            connection,
            node_id,
            node["title"],
            "node.deleted",
            from_value=snapshot,
            to_value={"subtree_root": node_id, "node_count": len(snapshot["nodes"])},
        )
        connection.execute("DELETE FROM nodes WHERE id = ?", (node_id,))
    return Response(status_code=204)


@app.post("/api/nodes/{node_id}/reset-layout")
def reset_node_layout(node_id: str) -> dict[str, int | str]:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        root = get_node(connection, node_id)
        pending = [node_id]
        subtree: list[sqlite3.Row] = []
        while pending:
            current_id = pending.pop()
            current = get_node(connection, current_id)
            subtree.append(current)
            pending.extend(
                row["id"]
                for row in connection.execute(
                    "SELECT id FROM nodes WHERE parent_id = ?", (current_id,)
                ).fetchall()
            )
        changed = 0
        now = utc_now()
        for node in subtree:
            if node["canvas_x"] is None and node["canvas_y"] is None:
                continue
            connection.execute(
                "UPDATE nodes SET canvas_x = NULL, canvas_y = NULL, updated_at = ? WHERE id = ?",
                (now, node["id"]),
            )
            record_event(
                connection,
                node["id"],
                node["title"],
                "map.layout.reset",
                from_value={"x": node["canvas_x"], "y": node["canvas_y"]},
                to_value={"x": None, "y": None},
            )
            changed += 1
        return {"project_id": root["id"], "nodes_reset": changed}


@app.get("/api/nodes/{node_id}/history")
def node_history(node_id: str) -> list[dict[str, Any]]:
    with connect() as connection:
        get_node(connection, node_id)
        rows = connection.execute(
            "SELECT * FROM events WHERE node_id = ? ORDER BY created_at DESC, id DESC",
            (node_id,),
        ).fetchall()
        return [
            {
                "id": row["id"],
                "node_id": row["node_id"],
                "node_title": row["node_title"],
                "event_type": row["event_type"],
                "from_value": None if row["from_value"] is None else json_value(row["from_value"]),
                "to_value": None if row["to_value"] is None else json_value(row["to_value"]),
                "note": row["note"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]


@app.post("/api/nodes/{node_id}/dependencies", status_code=201)
def add_dependency(node_id: str, payload: DependencyCreate) -> dict[str, str]:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        source = get_node(connection, node_id)
        target = get_node(connection, payload.target_id)
        check_dependency(connection, node_id, payload.target_id, payload.kind)
        created_at = utc_now()
        try:
            connection.execute(
                "INSERT INTO dependencies (source_id,target_id,kind,created_at) VALUES (?,?,?,?)",
                (node_id, payload.target_id, payload.kind, created_at),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="This relationship already exists") from exc
        record_event(
            connection,
            node_id,
            source["title"],
            "dependency.added",
            to_value={"target_id": target["id"], "target_title": target["title"], "kind": payload.kind},
        )
        return {"source_id": node_id, "target_id": payload.target_id, "kind": payload.kind}


@app.delete("/api/nodes/{node_id}/dependencies/{target_id}", status_code=204)
def remove_dependency(
    node_id: str,
    target_id: str,
    kind: Literal["depends_on", "blocks", "related"] = Query(default="depends_on"),
) -> Response:
    with connect() as connection:
        source = get_node(connection, node_id)
        target = get_node(connection, target_id)
        cursor = connection.execute(
            "DELETE FROM dependencies WHERE source_id = ? AND target_id = ? AND kind = ?",
            (node_id, target_id, kind),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Relationship not found")
        record_event(
            connection,
            node_id,
            source["title"],
            "dependency.removed",
            from_value={"target_id": target_id, "target_title": target["title"], "kind": kind},
        )
    return Response(status_code=204)


# --------------------------------------------------------------------------
# Trash: deleted subtrees are snapshotted in their node.deleted event so they
# can be restored with their original IDs, dependencies and history.
# --------------------------------------------------------------------------
TRASH_RETENTION_DAYS = 30


def _subtree_snapshot(connection: sqlite3.Connection, node_id: str) -> dict[str, Any]:
    tree = NodeTree.load(connection)
    ids = tree.subtree_ids(node_id)  # pre-order: parents precede children
    placeholders = ",".join("?" for _ in ids)
    dependencies = [
        dict(row)
        for row in connection.execute(
            f"""SELECT source_id, target_id, kind, created_at FROM dependencies
                WHERE source_id IN ({placeholders}) OR target_id IN ({placeholders})""",
            (*ids, *ids),
        )
    ]
    events = {
        row["id"]: row["node_id"]
        for row in connection.execute(
            f"SELECT id, node_id FROM events WHERE node_id IN ({placeholders})", ids
        )
    }
    journal = [
        dict(row)
        for row in connection.execute(
            f"SELECT * FROM journal_entries WHERE project_id IN ({placeholders})", ids
        )
    ]
    journal_links = {
        row["id"]: row["node_id"]
        for row in connection.execute(
            f"SELECT id, node_id FROM journal_entries WHERE node_id IN ({placeholders})", ids
        )
    }
    plan_items = [
        dict(row)
        for row in connection.execute(f"SELECT * FROM plan_items WHERE node_id IN ({placeholders})", ids)
    ]
    return {
        "nodes": [{column: tree.rows[item][column] for column in NODE_COLUMNS} for item in ids],
        "dependencies": dependencies,
        "events": events,
        "journal": journal,          # entries of a deleted project (removed with it)
        "journal_links": journal_links,  # entries elsewhere that pointed at a deleted block
        "plan_items": plan_items,
    }


def _trash_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=TRASH_RETENTION_DAYS)).isoformat()
    return connection.execute(
        """SELECT * FROM events WHERE event_type = 'node.deleted' AND created_at >= ?
           AND from_value IS NOT NULL ORDER BY created_at DESC LIMIT 200""",
        (cutoff,),
    ).fetchall()


@app.get("/api/trash")
def list_trash() -> list[dict[str, Any]]:
    with connect() as connection:
        existing = {row["id"] for row in connection.execute("SELECT id FROM nodes")}
        items = []
        for row in _trash_rows(connection):
            snapshot = json_value(row["from_value"])
            if not isinstance(snapshot, dict) or not snapshot.get("nodes"):
                continue
            root = snapshot["nodes"][0]
            if root["id"] in existing:
                continue  # already restored
            items.append({
                "event_id": row["id"],
                "node_id": root["id"],
                "title": row["node_title"],
                "node_count": len(snapshot["nodes"]),
                "was_project": root["parent_id"] is None,
                "parent_exists": root["parent_id"] in existing,
                "deleted_at": row["created_at"],
            })
            if len(items) >= 50:
                break
        return items


@app.post("/api/trash/{event_id}/restore")
def restore_from_trash(event_id: str) -> dict[str, Any]:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        event = connection.execute(
            "SELECT * FROM events WHERE id = ? AND event_type = 'node.deleted'", (event_id,)
        ).fetchone()
        if event is None or event["from_value"] is None:
            raise HTTPException(status_code=404, detail="Deleted item not found")
        snapshot = json_value(event["from_value"])
        nodes = snapshot.get("nodes") if isinstance(snapshot, dict) else None
        if not nodes:
            raise HTTPException(status_code=404, detail="Deleted item cannot be restored")
        ids = [item["id"] for item in nodes]
        placeholders = ",".join("?" for _ in ids)
        if connection.execute(f"SELECT 1 FROM nodes WHERE id IN ({placeholders})", ids).fetchone():
            raise HTTPException(status_code=409, detail="This item has already been restored")

        root = dict(nodes[0])
        if root["parent_id"] is not None and connection.execute(
            "SELECT 1 FROM nodes WHERE id = ?", (root["parent_id"],)
        ).fetchone() is None:
            root["parent_id"] = None  # original parent is gone: restore as a project
        now = utc_now()
        for index, item in enumerate([root, *nodes[1:]]):
            values = {column: item.get(column) for column in NODE_COLUMNS}
            if values["status"] == "completed" and not values["completed_at"]:
                values["completed_at"] = values["updated_at"]  # snapshot taken before V2
            if index == 0:
                values["updated_at"] = now
            connection.execute(
                f"INSERT INTO nodes ({','.join(NODE_COLUMNS)}) VALUES ({','.join('?' for _ in NODE_COLUMNS)})",
                tuple(values[column] for column in NODE_COLUMNS),
            )
        _renumber_siblings(connection, root["parent_id"], prefer_id=root["id"], prefer_position=root["position"])
        restored_dependencies = 0
        for dependency in snapshot.get("dependencies", []):
            cursor = connection.execute(
                """INSERT OR IGNORE INTO dependencies (source_id, target_id, kind, created_at)
                   SELECT ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM nodes WHERE id = ?)
                   AND EXISTS (SELECT 1 FROM nodes WHERE id = ?)""",
                (
                    dependency["source_id"], dependency["target_id"], dependency["kind"],
                    dependency["created_at"], dependency["source_id"], dependency["target_id"],
                ),
            )
            restored_dependencies += cursor.rowcount
        for entry in snapshot.get("journal", []):
            connection.execute(
                """INSERT OR IGNORE INTO journal_entries
                   (id, project_id, node_id, kind, body, created_at, updated_at)
                   SELECT ?,?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM nodes WHERE id = ?)""",
                (entry["id"], entry["project_id"], None, entry["kind"], entry["body"],
                 entry["created_at"], entry["updated_at"], entry["project_id"]),
            )
        journal_links = dict(snapshot.get("journal_links", {}))
        journal_links.update({entry["id"]: entry["node_id"] for entry in snapshot.get("journal", []) if entry["node_id"]})
        for entry_id, linked_node in journal_links.items():
            connection.execute(
                """UPDATE journal_entries SET node_id = ? WHERE id = ? AND node_id IS NULL
                   AND EXISTS (SELECT 1 FROM nodes WHERE id = ?)""",
                (linked_node, entry_id, linked_node),
            )
        for item in snapshot.get("plan_items", []):
            connection.execute(
                "INSERT OR IGNORE INTO plan_items (id, node_id, plan_date, position, created_at) VALUES (?,?,?,?,?)",
                (item["id"], item["node_id"], item["plan_date"], item["position"], item["created_at"]),
            )
        links = dict(snapshot.get("events", {}))
        links[event_id] = root["id"]
        for linked_event_id, node_id in links.items():
            connection.execute(
                "UPDATE events SET node_id = ? WHERE id = ? AND node_id IS NULL",
                (node_id, linked_event_id),
            )
        record_event(
            connection,
            root["id"],
            root["title"],
            "node.restored",
            to_value={"deleted_event_id": event_id, "node_count": len(nodes)},
        )
        return {
            "id": root["id"],
            "project_id": NodeTree.load(connection).project_of(root["id"]),
            "nodes_restored": len(nodes),
            "dependencies_restored": restored_dependencies,
        }


def _renumber_siblings(
    connection: sqlite3.Connection,
    parent_id: str | None,
    prefer_id: str | None = None,
    prefer_position: int | None = None,
) -> None:
    sibling_ids = [
        row["id"]
        for row in connection.execute(
            f"SELECT id FROM nodes WHERE parent_id IS ? {NODE_ORDER}", (parent_id,)
        )
    ]
    if prefer_id in sibling_ids and prefer_position is not None:
        sibling_ids.remove(prefer_id)
        sibling_ids.insert(max(0, min(int(prefer_position), len(sibling_ids))), prefer_id)
    for position, sibling_id in enumerate(sibling_ids):
        connection.execute("UPDATE nodes SET position = ? WHERE id = ?", (position, sibling_id))


# --------------------------------------------------------------------------
# Focus agenda: what needs attention across every project.
# --------------------------------------------------------------------------


def _agenda_item(tree: NodeTree, row: sqlite3.Row) -> dict[str, Any]:
    project_id = tree.project_of(row["id"])
    return {
        "id": row["id"],
        "title": row["title"],
        "status": row["status"],
        "priority": row["priority"],
        "due_date": row["due_date"],
        "progress": tree.progress(row["id"]),
        "project_id": project_id,
        "project_title": tree.rows[project_id]["title"],
        "path": " / ".join(tree.path(row["id"])[1:-1]),
    }


def _local_day(timestamp: str, offset: timedelta) -> date | None:
    try:
        return (datetime.fromisoformat(timestamp) - offset).date()
    except ValueError:
        return None


@app.get("/api/agenda")
def agenda(
    today: str | None = Query(default=None, max_length=10),
    days: int = Query(default=7, ge=1, le=90),
    tz_offset: int = Query(default=0, ge=-840, le=840, description="JavaScript getTimezoneOffset() minutes"),
    aggregation: Literal["leaves", "equal", "weighted"] = "equal",
) -> dict[str, Any]:
    offset = timedelta(minutes=tz_offset)
    try:
        current = date.fromisoformat(today) if today else (datetime.now(timezone.utc) - offset).date()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="today must use the YYYY-MM-DD format") from exc
    horizon = current + timedelta(days=days)

    with connect() as connection:
        tree = NodeTree.load(connection, aggregation)
        needs = prerequisite_graph(connection)
        overdue, due_soon, in_progress, blocked, waiting = [], [], [], [], []
        due_today = 0
        for row in tree.rows.values():
            if row["status"] not in OPEN_STATUSES:
                continue
            if row["status"] != "blocked" and (pending := workspace.waiting_on(tree, needs, row["id"])):
                waiting.append({**_agenda_item(tree, row), "waiting_on": [tree.rows[i]["title"] for i in pending]})
            try:
                due = date.fromisoformat(row["due_date"]) if row["due_date"] else None
            except ValueError:
                due = None
            if due is not None and due < current:
                overdue.append(_agenda_item(tree, row))
            elif due is not None and due <= horizon:
                due_soon.append(_agenda_item(tree, row))
                due_today += due == current
            elif row["status"] == "in_progress":
                in_progress.append(_agenda_item(tree, row))
            if row["status"] == "blocked":
                blocked.append(_agenda_item(tree, row))

        def by_due(item: dict[str, Any]) -> tuple:
            return (item["due_date"] or "9999-12-31", -item["priority"], item["title"].lower())

        def by_priority(item: dict[str, Any]) -> tuple:
            return (-item["priority"], item["due_date"] or "9999-12-31", item["title"].lower())

        week_start = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        completed_this_week = connection.execute(
            """SELECT COUNT(*) FROM events WHERE event_type = 'status.changed'
               AND to_value = '"completed"' AND created_at >= ?""",
            (week_start,),
        ).fetchone()[0]
        recent = []
        for row in connection.execute(
            "SELECT * FROM events ORDER BY created_at DESC, id DESC LIMIT 12"
        ):
            node_id = row["node_id"] if row["node_id"] in tree.rows else None
            recent.append({
                "id": row["id"],
                "node_id": node_id,
                "project_id": tree.project_of(node_id) if node_id else None,
                "node_title": row["node_title"],
                "event_type": row["event_type"],
                "to_value": json_value(row["to_value"]),
                "created_at": row["created_at"],
            })

        streak_start = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
        active_days = {
            day
            for (created_at,) in connection.execute(
                "SELECT created_at FROM events WHERE created_at >= ?", (streak_start,)
            )
            if (day := _local_day(created_at, offset)) is not None
        }
        streak = 0
        cursor_day = current if current in active_days else current - timedelta(days=1)
        while cursor_day in active_days:
            streak += 1
            cursor_day -= timedelta(days=1)

    open_nodes = sum(1 for row in tree.rows.values() if row["status"] in OPEN_STATUSES)
    return {
        "today": current.isoformat(),
        "horizon": horizon.isoformat(),
        "overdue": sorted(overdue, key=by_due),
        "due_soon": sorted(due_soon, key=by_due),
        "in_progress": sorted(in_progress, key=by_priority)[:20],
        "blocked": sorted(blocked, key=by_priority)[:20],
        "waiting": sorted(waiting, key=by_priority)[:20],
        "due_today": due_today,
        "recent_activity": recent,
        "stats": {
            "projects": sum(1 for row in tree.children.get(None, []) if row["node_type"] != "inbox"),
            "open": open_nodes,
            "in_progress": sum(1 for row in tree.rows.values() if row["status"] == "in_progress"),
            "completed": sum(1 for row in tree.rows.values() if row["status"] == "completed"),
            "overdue": len(overdue),
            "completed_this_week": completed_this_week,
            "streak_days": streak,
        },
    }


# --------------------------------------------------------------------------
# Export / import: own your data in a portable JSON file.
# --------------------------------------------------------------------------
EXPORT_FORMAT = "disclosure-export"
EXPORT_VERSION = 2  # 2 adds journal, plan_items, weekly_goals and effort fields


@app.get("/api/export")
def export_data(include_history: bool = True) -> JSONResponse:
    with connect() as connection:
        tree = NodeTree.load(connection)
        nodes = []
        for row in tree.rows.values():
            item = tree.serialize_row(row)
            item.pop("dependency_count")
            item.pop("progress")
            nodes.append(item)
        dependencies = [
            dict(row)
            for row in connection.execute(
                "SELECT source_id, target_id, kind, created_at FROM dependencies ORDER BY created_at"
            )
        ]
        history = []
        if include_history:
            history = [
                {
                    "id": row["id"],
                    "node_id": row["node_id"],
                    "node_title": row["node_title"],
                    "event_type": row["event_type"],
                    "from_value": json_value(row["from_value"]) if row["event_type"] != "node.deleted" else None,
                    "to_value": json_value(row["to_value"]),
                    "note": row["note"],
                    "created_at": row["created_at"],
                }
                for row in connection.execute("SELECT * FROM events ORDER BY created_at, id")
            ]
        journal = [dict(row) for row in connection.execute("SELECT * FROM journal_entries ORDER BY created_at, id")]
        plan_items = [dict(row) for row in connection.execute("SELECT * FROM plan_items ORDER BY plan_date, position")]
        weekly_goals = [
            {**dict(row), "done": bool(row["done"])}
            for row in connection.execute("SELECT * FROM weekly_goals ORDER BY week_start, position")
        ]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return JSONResponse(
        {
            "format": EXPORT_FORMAT,
            "version": EXPORT_VERSION,
            "exported_at": utc_now(),
            "nodes": nodes,
            "dependencies": dependencies,
            "events": history,
            "journal": journal,
            "plan_items": plan_items,
            "weekly_goals": weekly_goals,
        },
        headers={"Content-Disposition": f'attachment; filename="disclosure-export-{stamp}.json"'},
    )


class ImportNode(NodeCreate):
    id: str = Field(min_length=1, max_length=200)
    completed_at: str | None = Field(default=None, max_length=40)


class ImportDependency(BaseModel):
    source_id: str = Field(min_length=1, max_length=200)
    target_id: str = Field(min_length=1, max_length=200)
    kind: Literal["depends_on", "blocks", "related"] = "depends_on"


class ImportJournalEntry(BaseModel):
    project_id: str = Field(min_length=1, max_length=200)
    node_id: str | None = Field(default=None, max_length=200)
    kind: Literal[JOURNAL_KINDS] = "note"  # type: ignore[valid-type]
    body: str = Field(min_length=1, max_length=20000)
    created_at: str | None = Field(default=None, max_length=40)


class ImportPayload(BaseModel):
    format: str | None = None
    nodes: list[ImportNode] = Field(min_length=1, max_length=20000)
    dependencies: list[ImportDependency] = Field(default_factory=list, max_length=50000)
    journal: list[ImportJournalEntry] = Field(default_factory=list, max_length=50000)


@app.post("/api/import", status_code=201)
def import_data(payload: ImportPayload) -> dict[str, Any]:
    """Import projects from an export as new copies (fresh IDs, appended as projects)."""
    if payload.format not in (None, EXPORT_FORMAT):
        raise HTTPException(status_code=400, detail="Unsupported import format")
    by_id: dict[str, ImportNode] = {}
    for node in payload.nodes:
        if node.id in by_id:
            raise HTTPException(status_code=400, detail="Import contains duplicate node IDs")
        by_id[node.id] = node
    children: dict[str | None, list[ImportNode]] = {}
    for node in payload.nodes:
        parent = node.parent_id if node.parent_id in by_id else None
        if node.parent_id is not None and node.parent_id not in by_id:
            raise HTTPException(status_code=400, detail="Import references a parent that is not included")
        children.setdefault(parent, []).append(node)
    for siblings in children.values():
        siblings.sort(key=lambda item: (item.position if item.position is not None else 0))
    ordered: list[ImportNode] = []
    stack = list(reversed(children.get(None, [])))
    while stack:
        node = stack.pop()
        ordered.append(node)
        stack.extend(reversed(children.get(node.id, [])))
    if len(ordered) != len(payload.nodes):
        raise HTTPException(status_code=400, detail="Import hierarchy contains a cycle")

    id_map = {node.id: str(uuid.uuid4()) for node in ordered}
    now = utc_now()
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        next_root = connection.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM nodes WHERE parent_id IS NULL"
        ).fetchone()[0]
        positions: dict[str | None, int] = {}
        for node in ordered:
            parent = id_map.get(node.parent_id) if node.parent_id else None
            if parent is None:
                position = next_root
                next_root += 1
            else:
                position = positions.get(parent, 0)
                positions[parent] = position + 1
            insert_node(
                connection,
                id=id_map[node.id], title=node.title.strip(), description=node.description,
                node_type=node.node_type, parent_id=parent, position=position, status=node.status,
                progress_override=node.progress_override, priority=node.priority,
                start_date=node.start_date, due_date=node.due_date, tags=node.tags, notes=node.notes,
                attachments=node.attachments, metadata=node.metadata,
                estimate_hours=node.estimate_hours, actual_hours=node.actual_hours,
                completed_at=node.completed_at if node.status == "completed" else None,
                created_at=now, updated_at=now,
            )
            record_event(
                connection, id_map[node.id], node.title.strip(), "node.created",
                to_value={"title": node.title.strip(), "parent_id": parent}, note="imported",
            )
        imported_dependencies = skipped = 0
        needs = prerequisite_graph(connection)  # kept up to date locally: one query, not one per edge
        for dependency in payload.dependencies:
            source = id_map.get(dependency.source_id)
            target = id_map.get(dependency.target_id)
            if source is None or target is None:
                skipped += 1
                continue
            try:
                check_dependency(connection, source, target, dependency.kind, needs=needs)
            except HTTPException:
                skipped += 1  # cycles and parent/child prerequisites are not imported
                continue
            cursor = connection.execute(
                "INSERT OR IGNORE INTO dependencies (source_id,target_id,kind,created_at) VALUES (?,?,?,?)",
                (source, target, dependency.kind, now),
            )
            imported_dependencies += cursor.rowcount
            pair = prerequisite_pair(source, target, dependency.kind)
            if pair:
                needs.setdefault(pair[0], set()).add(pair[1])
        imported_journal = 0
        for entry in payload.journal:
            project = id_map.get(entry.project_id)
            if project is None or project not in {id_map[root.id] for root in children.get(None, [])}:
                continue
            connection.execute(
                """INSERT INTO journal_entries (id, project_id, node_id, kind, body, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (str(uuid.uuid4()), project, id_map.get(entry.node_id) if entry.node_id else None,
                 entry.kind, entry.body, entry.created_at or now, now),
            )
            imported_journal += 1
    return {
        "projects": [id_map[node.id] for node in children.get(None, [])],
        "nodes_imported": len(ordered),
        "dependencies_imported": imported_dependencies,
        "dependencies_skipped": skipped,
        "journal_imported": imported_journal,
    }


# --------------------------------------------------------------------------
# Insights (local ML, always available) and AI assistance (Claude or Groq, optional).
# Neither ever changes tracker data on its own: they return proposals that the
# user reviews and saves through the normal node endpoints.
# --------------------------------------------------------------------------
def _resolve_today(today: str | None, tz_offset: int) -> tuple[date, timedelta]:
    offset = timedelta(minutes=tz_offset)
    try:
        current = date.fromisoformat(today) if today else (datetime.now(timezone.utc) - offset).date()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="today must use the YYYY-MM-DD format") from exc
    return current, offset


class StatusChange(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    status: Literal["not_started", "in_progress", "blocked", "completed", "paused", "cancelled"]


class BulkStatusPayload(BaseModel):
    changes: list[StatusChange] = Field(min_length=1, max_length=1000)
    cascade: bool = False  # completing a block also completes its open sub-blocks


@app.post("/api/bulk/status")
def bulk_status(payload: BulkStatusPayload) -> dict[str, Any]:
    """Change the status of many blocks in one transaction (checklist, bulk marking, undo)."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        tree = NodeTree.load(connection)
        targets: dict[str, str] = {}
        for change in payload.changes:
            if change.id not in tree.rows:
                raise HTTPException(status_code=404, detail="One of the blocks no longer exists")
            targets[change.id] = change.status
        if payload.cascade:
            for change in payload.changes:
                if change.status != "completed":
                    continue
                for descendant in tree.subtree_ids(change.id)[1:]:
                    if descendant not in targets and tree.rows[descendant]["status"] in OPEN_STATUSES:
                        targets[descendant] = "completed"
        now = utc_now()
        changed = []
        note = "bulk update" if len(targets) > 1 else ""
        for node_id, status in targets.items():
            row = tree.rows[node_id]
            if row["status"] == status:
                continue
            record_event(connection, node_id, row["title"], "status.changed",
                         from_value=row["status"], to_value=status, note=note)
            extra = status_side_effects(status, row["status"], now)
            connection.execute(
                "UPDATE nodes SET status = ?, updated_at = ?, completed_at = ? WHERE id = ?",
                (status, now, extra.get("completed_at", row["completed_at"]), node_id),
            )
            changed.append({"id": node_id, "previous_status": row["status"], "status": status})
    return {"changed": changed}


@app.get("/api/insights")
def insights_overview(
    today: str | None = Query(default=None, max_length=10),
    tz_offset: int = Query(default=0, ge=-840, le=840),
    aggregation: Literal["leaves", "equal", "weighted"] = "equal",
) -> dict[str, Any]:
    current, offset = _resolve_today(today, tz_offset)
    with connect() as connection:
        engine = InsightEngine.load(connection, aggregation, today=current)
    return engine.overview(offset)


@app.get("/api/nodes/{node_id}/insights")
def node_insights(
    node_id: str,
    today: str | None = Query(default=None, max_length=10),
    tz_offset: int = Query(default=0, ge=-840, le=840),
    aggregation: Literal["leaves", "equal", "weighted"] = "equal",
) -> dict[str, Any]:
    current, _ = _resolve_today(today, tz_offset)
    with connect() as connection:
        get_node(connection, node_id)
        engine = InsightEngine.load(connection, aggregation, today=current)
    return engine.node_insights(node_id)


@app.get("/api/insights/suggest")
def suggest_for_text(
    title: str = Query(default="", max_length=300),
    description: str = Query(default="", max_length=2000),
    tags: str = Query(default="", max_length=2000),
    exclude_id: str | None = Query(default=None, max_length=200),
) -> dict[str, Any]:
    existing = [tag.strip() for tag in tags.split(",") if tag.strip()]
    if not (title.strip() or description.strip()):
        return {"tags": [], "similar": []}
    with connect() as connection:
        engine = InsightEngine.load(connection)
    return engine.suggest(f"{title} {title} {description} {' '.join(existing)}", exclude_id, existing)


def _load_ai_config() -> dict[str, Any]:
    with connect() as connection:
        return app_settings.read_all(connection, load_settings().session_secret)


ai.set_config_loader(_load_ai_config)
MODEL_ID_CHARACTERS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/-")


def _ai_settings_view() -> dict[str, Any]:
    stored = _load_ai_config()
    return {
        "provider": stored.get("ai_provider") or "auto",
        "model": stored.get("ai_model") or "",
        "keys": ai.key_status(stored),
        "defaults": {name: info["model"] for name, info in ai.PROVIDERS.items()},
        "status": ai_status(),
    }


@app.get("/api/settings/ai")
def get_ai_settings() -> JSONResponse:
    return JSONResponse(_ai_settings_view(), headers={"Cache-Control": "no-store"})


class AISettingsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Validated by hand so a rejected key is never echoed back in an error.
    provider: str | None = None
    model: str | None = None
    groq_api_key: str | None = None
    anthropic_api_key: str | None = None


@app.put("/api/settings/ai")
def update_ai_settings(payload: AISettingsPayload) -> JSONResponse:
    """Change the AI provider, model or keys. Omitted fields stay as they are; null or "" removes a value."""
    changes: dict[str, str | None] = {}
    fields = payload.model_fields_set
    if "provider" in fields:
        provider = (payload.provider or "auto").strip().lower()
        if provider not in {"auto", "groq", "anthropic", "off"}:
            raise HTTPException(status_code=422, detail="provider must be auto, groq, anthropic or off")
        changes["ai_provider"] = None if provider == "auto" else provider
    if "model" in fields:
        model = (payload.model or "").strip()
        if len(model) > 200 or not set(model) <= MODEL_ID_CHARACTERS:
            raise HTTPException(status_code=422, detail="Model IDs may only use letters, digits and . _ : / -")
        changes["ai_model"] = model or None
    for name, label in (("groq_api_key", "Groq"), ("anthropic_api_key", "Anthropic")):
        if name not in fields:
            continue
        key = (getattr(payload, name) or "").strip()
        if key and (len(key) < 20 or len(key) > 500 or not key.isascii() or any(ch.isspace() for ch in key)):
            raise HTTPException(status_code=422, detail=f"That doesn't look like a {label} API key")
        changes[name] = key or None
    if changes:
        secret = load_settings().session_secret
        with connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for name, value in changes.items():
                app_settings.write(connection, secret, name, value)
            connection.execute("COMMIT")
    return JSONResponse(_ai_settings_view(), headers={"Cache-Control": "no-store"})


@app.post("/api/settings/ai/test")
def test_ai_settings() -> dict[str, Any]:
    try:
        return ai.test_connection()
    except ai.AIError as exc:
        raise _ai_failure(exc) from exc


@app.get("/api/ai/status")
def ai_status() -> dict[str, Any]:
    settings = ai.ai_settings()
    return {
        "enabled": settings["enabled"],
        "provider": settings["provider"] if settings["enabled"] else None,
        "label": settings["label"] if settings["enabled"] else None,
        "model": settings["model"] if settings["enabled"] else None,
        "backup": settings["backup_label"],
        "reason": settings["reason"],
    }


def _ai_failure(exc: ai.AIError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


class QuickAddPayload(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    project_id: str | None = Field(default=None, max_length=200)
    today: str | None = Field(default=None, max_length=10)
    use_ai: bool = True


@app.post("/api/assist/parse")
def assist_parse(payload: QuickAddPayload) -> dict[str, Any]:
    """Turn one line of text into a draft block (AI provider when enabled, rules otherwise)."""
    current, _ = _resolve_today(payload.today, 0)
    candidates: list[dict[str, str]] = []
    with connect() as connection:
        tree = NodeTree.load(connection)
        if payload.project_id and payload.project_id in tree.rows:
            project_id = tree.project_of(payload.project_id)
            for node_id in tree.subtree_ids(project_id)[:150]:
                candidates.append({"id": node_id, "path": " / ".join(tree.path(node_id))})
    notice = None
    settings = ai.ai_settings()
    if payload.use_ai and settings["enabled"]:
        try:
            draft = ai.parse_quick_add(payload.text, current, candidates)
            return {"source": "ai", "provider": ai.served()["label"], "notice": ai.served()["notice"], "draft": draft}
        except ai.AIError as exc:
            notice = f"{exc.detail}. Used the offline parser instead."
    draft = parse_quick_add(payload.text, current)
    return {"source": "rules", "provider": None, "notice": notice, "draft": draft}


class BreakdownPayload(BaseModel):
    guidance: str = Field(default="", max_length=1000)
    today: str | None = Field(default=None, max_length=10)


@app.post("/api/ai/nodes/{node_id}/breakdown")
def ai_breakdown(node_id: str, payload: BreakdownPayload) -> dict[str, Any]:
    current, _ = _resolve_today(payload.today, 0)
    with connect() as connection:
        get_node(connection, node_id)
        tree = NodeTree.load(connection)
    row = tree.rows[node_id]
    context = {
        "title": row["title"],
        "description": row["description"],
        "status": row["status"],
        "due_date": row["due_date"],
        "path": " / ".join(tree.path(node_id)),
        "existing_children": [child["title"] for child in tree.children.get(node_id, [])],
    }
    try:
        return ai.propose_breakdown(context, payload.guidance.strip(), current)
    except ai.AIError as exc:
        raise _ai_failure(exc) from exc


class ReviewPayload(BaseModel):
    today: str | None = Field(default=None, max_length=10)
    tz_offset: int = Field(default=0, ge=-840, le=840)
    use_ai: bool = True


@app.post("/api/ai/review")
def ai_review(payload: ReviewPayload) -> dict[str, Any]:
    current, offset = _resolve_today(payload.today, payload.tz_offset)
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    with connect() as connection:
        engine = InsightEngine.load(connection, today=current)
        events = connection.execute(
            "SELECT event_type, node_id, node_title, to_value FROM events WHERE created_at >= ?", (week_ago,)
        ).fetchall()
    tree = engine.tree

    def label(node_id: str) -> str:
        project = tree.rows[tree.project_of(node_id)]["title"]
        title = tree.rows[node_id]["title"]
        return title if project == title else f"{title} ({project})"

    completed = sorted({
        label(event["node_id"]) for event in events
        if event["event_type"] == "status.changed" and event["to_value"] == '"completed"'
        and event["node_id"] in tree.rows and tree.rows[event["node_id"]]["status"] == "completed"
    })
    counts = Counter(event["event_type"] for event in events)
    overview = engine.overview(offset)
    overdue = [
        f"{label(node_id)} - due {row['due_date']}" for node_id, row in tree.rows.items()
        if row["status"] in OPEN_STATUSES and row["due_date"] and row["due_date"] < current.isoformat()
    ][:10]
    candidates = {item["id"]: item["title"] for item in overview["next_actions"]}
    candidate_lines = [
        f"{item['id']}: {item['title']} - {', '.join(item['reasons'])}" for item in overview["next_actions"]
    ]
    for node_id, row in tree.rows.items():
        if len(candidates) >= 12:
            break
        if row["status"] in OPEN_STATUSES and row["due_date"] and row["due_date"] < current.isoformat() \
                and node_id not in candidates:
            candidates[node_id] = row["title"]
            candidate_lines.append(f"{node_id}: {row['title']} - overdue")
    patterns = overview["patterns"]
    facts = {
        "completed": completed[:20],
        "activity_summary": (
            f"{counts['node.created']} blocks created, {counts['status.changed']} status changes, "
            f"{counts['progress.updated']} progress updates, {len(events)} recorded actions in total"
        ),
        "overdue": overdue,
        "stale": [f"{item['title']} - idle {item['idle_days']} days" for item in patterns["stale"]],
        "blocked": [label(node_id) for node_id, row in tree.rows.items() if row["status"] == "blocked"][:10],
        "forecasts": [
            f"{item['title']}: {round(item['progress'])}% done, risk {item['risk']}"
            + (f", projected finish {item['eta']}" if item["eta"] else "")
            + (f", due {item['due_date']}" if item["due_date"] else "")
            for item in overview["project_forecasts"]
        ],
        "patterns": (
            f"weekly completions (oldest first) {[week['completed'] for week in patterns['weekly_completions']]}; "
            f"best weekday {patterns['best_weekday'] or 'unknown'}; "
            f"on-time rate {patterns['on_time_rate'] if patterns['on_time_rate'] is not None else 'unknown'}; "
            f"median days to complete {patterns['median_days_to_complete'] or 'unknown'}"
        ),
        "candidates": candidate_lines,
        "candidate_ids": candidates,
    }
    settings = ai.ai_settings()
    review = None
    notice = None
    if payload.use_ai and settings["enabled"]:
        try:
            review = ai.weekly_review(facts, current)
            review.update(source="ai", provider=ai.served()["label"], notice=ai.served()["notice"])
        except ai.AIError as exc:
            notice = f"{exc.detail}. Showing the offline review instead."
    if review is None:
        review = _offline_review(facts, overview["next_actions"], counts)
        review.update(source="rules", provider=None, notice=notice)
    for item in review["focus"]:
        item["project_id"] = tree.project_of(item["node_id"])
    return review


def _offline_review(facts: dict[str, Any], next_actions: list[dict[str, Any]], counts: Counter) -> dict[str, Any]:
    """A weekly review built from the same facts without any AI: used when AI is off or fails."""
    done = len(facts["completed"])
    overdue, blocked, stale = facts["overdue"], facts["blocked"], facts["stale"]
    attention = len(overdue) + len(blocked)
    if done and not attention:
        headline = f"{done} block{'s' if done != 1 else ''} completed this week and nothing overdue or blocked."
    elif done:
        headline = f"{done} block{'s' if done != 1 else ''} completed this week; {attention} need{'s' if attention == 1 else ''} attention."
    elif sum(counts.values()):
        headline = f"No completions this week yet, but {sum(counts.values())} recorded actions. Pick one block to finish."
    else:
        headline = "A quiet week: nothing recorded yet. Start with one small block."
    focus = [{"node_id": item["id"], "title": item["title"], "why": ", ".join(item["reasons"]) or "ranked by urgency and priority"}
             for item in next_actions[:3]]
    if overdue:
        advice = "Clear or reschedule the overdue blocks first, so your deadlines reflect what is really possible."
    elif blocked:
        advice = "Unblock one blocked block before starting anything new: note what it is waiting for in its journal."
    elif stale:
        advice = "Some work has been idle for weeks: finish it, split it smaller, or put it on hold."
    else:
        advice = "Keep the momentum: plan tomorrow's first block today."
    questions = ["What slowed you down most this week, and how can you avoid it next week?",
                 "Which completed block mattered most, and why?",
                 "What is one thing you can drop or delegate next week?"]
    return {
        "headline": headline,
        "wins": facts["completed"][:8],
        "stuck": (overdue + [f"{item} - blocked" for item in blocked] + stale)[:8],
        "focus": focus,
        "advice": advice,
        "reflection_question": questions[date.today().isocalendar()[1] % len(questions)],
    }


class PlanRequest(BaseModel):
    node_id: str | None = Field(default=None, max_length=200)  # plan under an existing block
    title: str = Field(default="", max_length=300)
    description: str = Field(default="", max_length=5000)
    start_date: str | None = Field(default=None, max_length=10)
    due_date: str | None = Field(default=None, max_length=10)
    hours_per_week: float | None = Field(default=None, gt=0, le=168)
    guidance: str = Field(default="", max_length=2000)
    today: str | None = Field(default=None, max_length=10)


@app.post("/api/ai/plan")
def ai_plan(payload: PlanRequest) -> dict[str, Any]:
    """Generate a complete phased plan for a new goal or an existing block. Never saves."""
    current, _ = _resolve_today(payload.today, 0)
    context: dict[str, Any] = {
        "title": payload.title.strip(),
        "description": payload.description.strip(),
        "start_date": payload.start_date,
        "due_date": payload.due_date,
        "hours_per_week": payload.hours_per_week,
        "guidance": payload.guidance.strip(),
        "existing": [],
    }
    if payload.node_id:
        with connect() as connection:
            get_node(connection, payload.node_id)
            tree = NodeTree.load(connection)
        row = tree.rows[payload.node_id]
        path = tree.path(payload.node_id)
        context.update({
            "title": context["title"] or row["title"],
            "description": context["description"] or row["description"],
            "start_date": context["start_date"] or row["start_date"],
            "due_date": context["due_date"] or row["due_date"],
            "path": " / ".join(path[:-1]),
            "existing": [tree.rows[item]["title"] for item in tree.subtree_ids(payload.node_id)[1:]][:150],
        })
    if not context["title"]:
        raise HTTPException(status_code=422, detail="Describe the goal to plan")
    try:
        return ai.generate_plan(context, current)
    except ai.AIError as exc:
        raise _ai_failure(exc) from exc


class PlanSubtaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    estimated_days: float | None = Field(default=None, ge=0, le=3650)


class PlanTaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    node_type: str = Field(default="task", min_length=1, max_length=80)
    priority: int = Field(default=3, ge=1, le=5)
    estimated_days: float | None = Field(default=None, ge=0, le=3650)
    due_date: str | None = Field(default=None, max_length=10)
    subtasks: list[PlanSubtaskIn] = Field(default_factory=list, max_length=10)


class PlanPhaseIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    start_date: str | None = Field(default=None, max_length=10)
    due_date: str | None = Field(default=None, max_length=10)
    depends_on_previous: bool = False
    tasks: list[PlanTaskIn] = Field(default_factory=list, max_length=20)


class PlanProjectIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    start_date: str | None = Field(default=None, max_length=10)
    due_date: str | None = Field(default=None, max_length=10)


class PlanApplyPayload(BaseModel):
    parent_id: str | None = Field(default=None, max_length=200)
    project: PlanProjectIn | None = None
    phases: list[PlanPhaseIn] = Field(min_length=1, max_length=12)
    source: Literal["ai", "manual"] = "ai"


def _checked_dates(start: str | None, due: str | None) -> tuple[str | None, str | None]:
    try:
        start = _validate_iso_date(start) if start else None
        due = _validate_iso_date(due) if due else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if start and due and start > due:
        start = None  # keep the deadline, drop the inconsistent start
    return start, due


@app.post("/api/plans/apply", status_code=201)
def apply_plan(payload: PlanApplyPayload) -> dict[str, Any]:
    """Create a reviewed plan (optionally with a new project root) in one transaction."""
    if (payload.parent_id is None) == (payload.project is None):
        raise HTTPException(status_code=422, detail="Give either parent_id or project, not both")
    total = sum(1 + len(phase.tasks) + sum(len(task.subtasks) for task in phase.tasks) for phase in payload.phases)
    if total > 400:
        raise HTTPException(status_code=422, detail="A plan can create at most 400 blocks at once")
    now = utc_now()
    created: list[str] = []
    phase_ids: list[str] = []
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        def insert(title: str, parent_id: str | None, node_type: str, *, description: str = "",
                   priority: int = 3, start_date: str | None = None, due_date: str | None = None,
                   estimated_days: float | None = None) -> str:
            metadata: dict[str, Any] = {"source": payload.source}
            if estimated_days is not None:
                metadata["estimated_days"] = estimated_days
            start_date, due_date = _checked_dates(start_date, due_date)
            node_id = insert_node(
                connection, title=title.strip(), description=description, node_type=node_type,
                parent_id=parent_id, priority=priority, start_date=start_date, due_date=due_date,
                metadata=metadata, created_at=now, updated_at=now,
            )
            record_event(
                connection, node_id, title.strip(), "node.created",
                to_value={"title": title.strip(), "parent_id": parent_id, "node_type": node_type},
                note="ai plan" if payload.source == "ai" else "plan",
            )
            created.append(node_id)
            return node_id

        if payload.project is not None:
            project = payload.project
            root_id = insert(project.title, None, "project", description=project.description,
                             start_date=project.start_date, due_date=project.due_date)
        else:
            get_node(connection, payload.parent_id)
            root_id = payload.parent_id
        previous_phase: str | None = None
        previous_title = ""
        for phase in payload.phases:
            phase_id = insert(phase.title, root_id, "milestone", description=phase.description,
                              priority=4, start_date=phase.start_date, due_date=phase.due_date)
            phase_ids.append(phase_id)
            if phase.depends_on_previous and previous_phase:
                connection.execute(
                    "INSERT INTO dependencies (source_id,target_id,kind,created_at) VALUES (?,?,?,?)",
                    (phase_id, previous_phase, "depends_on", now),
                )
                record_event(connection, phase_id, phase.title.strip(), "dependency.added",
                             to_value={"target_id": previous_phase, "target_title": previous_title,
                                       "kind": "depends_on"}, note="ai plan")
            previous_phase, previous_title = phase_id, phase.title.strip()
            for task in phase.tasks:
                task_id = insert(task.title, phase_id, task.node_type.strip().lower() or "task",
                                 description=task.description, priority=task.priority,
                                 due_date=task.due_date, estimated_days=task.estimated_days)
                for subtask in task.subtasks:
                    insert(subtask.title, task_id, "task", estimated_days=subtask.estimated_days)
    return {
        "root_id": root_id,
        "project_id": root_id if payload.project is not None else None,
        "phase_ids": phase_ids,
        "created": created,
        "count": len(created),
    }


class BulkChild(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    node_type: str = Field(default="task", min_length=1, max_length=80)
    priority: int = Field(default=3, ge=1, le=5)
    estimated_days: float | None = Field(default=None, ge=0, le=3650)


class BulkChildrenPayload(BaseModel):
    blocks: list[BulkChild] = Field(min_length=1, max_length=50)
    source: Literal["ai", "manual"] = "manual"


@app.post("/api/nodes/{node_id}/children", status_code=201)
def create_children(node_id: str, payload: BulkChildrenPayload) -> dict[str, Any]:
    """Create several children at once (used to accept an AI breakdown)."""
    now = utc_now()
    created = []
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        get_node(connection, node_id)
        position = connection.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM nodes WHERE parent_id = ?", (node_id,)
        ).fetchone()[0]
        for block in payload.blocks:
            title = block.title.strip()
            if not title:
                raise HTTPException(status_code=422, detail="title cannot be blank")
            metadata: dict[str, Any] = {"source": payload.source}
            if block.estimated_days is not None:
                metadata["estimated_days"] = block.estimated_days
            child_id = insert_node(
                connection, title=title, description=block.description, node_type=block.node_type,
                parent_id=node_id, position=position, priority=block.priority, metadata=metadata,
                created_at=now, updated_at=now,
            )
            record_event(
                connection, child_id, title, "node.created",
                to_value={"title": title, "parent_id": node_id, "node_type": block.node_type},
                note="ai breakdown" if payload.source == "ai" else "",
            )
            created.append(child_id)
            position += 1
    return {"parent_id": node_id, "created": created}


app.include_router(workspace.router)
app.include_router(ai_routes.router)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

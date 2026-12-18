import json
import logging
import re
import sys
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from psycopg_pool import ConnectionPool, PoolTimeout
from starlette.concurrency import run_in_threadpool

from app import answers, ingest, migrate
from app.auth import Credential, extract_bearer, lookup_credential
from app.config import Settings, check_database_url, load_settings
from app.validation import ValidationFailed, parse_json_object, validate_answer_request, validate_event

log = logging.getLogger("procurement")


# Driver and pool errors can quote the connection string. Mask anything that
# looks like a password before it reaches the logs.
_URL_CREDENTIALS = re.compile(r"(postgres(?:ql)?://[^:/@\s]+):[^@\s]+@")
_KV_PASSWORD = re.compile(r"(password\s*=\s*)('[^']*'|\S+)", re.IGNORECASE)


def redact(text: str) -> str:
    text = _URL_CREDENTIALS.sub(r"\1:***@", text)
    return _KV_PASSWORD.sub(r"\1***", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {"ts": self.formatTime(record), "level": record.levelname, "msg": redact(record.getMessage())}
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)


def log_event(msg: str, **fields) -> None:
    # Only ids, statuses and counts go into logs. Never excerpts, tokens or
    # request bodies, because those may hold another team's restricted text.
    log.info(msg, extra={"fields": fields})


def error(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, **extra}})


class AuthError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def authenticate(conn: psycopg.Connection, request: Request, allowed_roles: tuple[str, ...]) -> Credential:
    token = extract_bearer(request.headers.get("authorization"))
    if token is None:
        raise AuthError(401, "unauthorized", "missing bearer token")
    cred = lookup_credential(conn, token)
    if cred is None:
        raise AuthError(401, "unauthorized", "unknown or disabled credential")
    if cred.role not in allowed_roles:
        raise AuthError(403, "forbidden", "this credential cannot use this endpoint")
    request.state.identity = cred.identity
    return cred


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    check_database_url(settings.database_url)
    configure_logging(settings.log_level)

    pool = ConnectionPool(
        settings.database_url,
        min_size=settings.pool_min_size,
        max_size=settings.pool_max_size,
        open=False,
        # Neon scales compute to zero and drops idle connections; check before use.
        check=ConnectionPool.check_connection,
        # autocommit so that every multi-statement unit is an explicit
        # conn.transaction(); prepare_threshold=None keeps us safe behind
        # PgBouncer in transaction mode.
        kwargs={"autocommit": True, "prepare_threshold": None},
        timeout=10,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool.open(wait=False)
        yield
        pool.close()

    app = FastAPI(title="Procurement evidence service", lifespan=lifespan)
    app.state.pool = pool

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        request.state.identity = None
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        log_event(
            "request",
            request_id=request_id,
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            identity=request.state.identity,
            ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return response

    def run_db(fn, *args):
        """Run fn(conn, *args) on a pooled connection and map failures to HTTP."""
        try:
            with pool.connection() as conn:
                return fn(conn, *args)
        except AuthError as exc:
            return error(exc.status, exc.code, exc.message)
        except ingest.EventConflict as exc:
            return error(409, exc.code, exc.message)
        except (psycopg.OperationalError, PoolTimeout, psycopg.errors.SerializationFailure,
                psycopg.errors.DeadlockDetected) as exc:
            log.warning("database unavailable", extra={"fields": {"error_type": type(exc).__name__}})
            return error(503, "database_unavailable", "temporary database problem, safe to retry", retryable=True)

    static = Path(__file__).parent / "static"

    # The browser playground. It holds no secrets: the user loads the demo
    # tokens file into the browser, which then calls the API like any client.
    @app.get("/", include_in_schema=False)
    def playground():
        return FileResponse(static / "play.html")

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    # Public sandbox: when PLAYGROUND_KEYS is set, visitors get keys for the two
    # sandbox companies, which hold no pilot data, so the page works with no setup.
    @app.get("/playground-keys", include_in_schema=False)
    def playground_keys():
        if not settings.playground_keys:
            return error(404, "not_found", "no public sandbox on this server")
        return JSONResponse(settings.playground_keys, headers={"Cache-Control": "no-store"})

    @app.get("/readyz")
    def readyz():
        def check(conn):
            conn.execute("SELECT 1")
            row = conn.execute("SELECT coalesce(max(version), 0) FROM schema_migrations").fetchone()
            return row[0]

        try:
            with pool.connection(timeout=5) as conn:
                version = check(conn)
        except Exception as exc:
            log.warning("readiness failed", extra={"fields": {"error_type": type(exc).__name__}})
            return error(503, "not_ready", "database not reachable")
        expected = migrate.latest_version()
        if version < expected:
            return error(503, "not_ready", "database schema is behind", schema_version=version, expected=expected)
        return {"status": "ready", "database": "ok", "schema_version": version}

    @app.post("/events")
    async def post_event(request: Request):
        raw = await request.body()

        def handle(conn):
            cred = authenticate(conn, request, ("feed",))
            try:
                event = validate_event(parse_json_object(raw))
            except ValidationFailed as exc:
                return error(exc.status_code, exc.code, exc.message)
            try:
                result = ingest.record_event(conn, cred, event)
            except ingest.EventConflict as exc:
                log_event("event rejected", request_id=request.state.request_id, company=cred.company_id,
                          event_id=event.event_id, document_id=event.document_id,
                          revision=event.revision, code=exc.code)
                raise
            log_event("event recorded", request_id=request.state.request_id, company=cred.company_id,
                      event_id=event.event_id, document_id=event.document_id,
                      revision=event.revision, status=result.status)
            body = {
                "status": result.status,
                "event_id": result.event_id,
                "document_id": result.document_id,
                "revision": result.revision,
            }
            if result.original_status:
                body["original_status"] = result.original_status
            if result.current_revision is not None:
                body["current_revision"] = result.current_revision
            return JSONResponse(status_code=200, content=body)

        return await run_in_threadpool(run_db, handle)

    @app.post("/answers")
    async def post_answer(request: Request):
        raw = await request.body()

        def handle(conn):
            cred = authenticate(conn, request, ("operations", "finance"))
            try:
                req = validate_answer_request(parse_json_object(raw))
            except ValidationFailed as exc:
                return error(exc.status_code, exc.code, exc.message)
            result = answers.answer_payment_terms(conn, cred, req.supplier)
            log_event("answer", request_id=request.state.request_id, company=cred.company_id,
                      role=cred.role, status=result["status"], citations=len(result["citations"]))
            return JSONResponse(status_code=200, content=result)

        return await run_in_threadpool(run_db, handle)

    return app
# Run with: uvicorn app.main:create_app --factory

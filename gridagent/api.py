"""HTTP 接入层。仅受理和查询，任务由独立 runner 推进。"""

import asyncio
import re
import sqlite3
import time
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import Actor, authorize, verify
from .aftercare import close_local, reconcile_manual
from .contracts import EventRequest, OutageRequest, QARequest, ReviewRequest, TaskAccepted
from .dataio import DataFormatError, parse_json
from .db import BusinessError, StorageUnavailable, encode, fetch_task
from .imports import LIMIT, enqueue, report
from .llm import LLMClient
from .qa import answer
from .service import review, submit, task_details


class RequestLimit:
    """先限制收到的字节总数，再交给 JSON 或 multipart 解析器。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        cap = LIMIT + 65536 if scope["path"].rstrip("/") == "/api/v1/imports" else 1024**2
        buf = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            buf.extend(msg.get("body", b""))
            if len(buf) > cap:
                return await JSONResponse({"code": "BODY_TOO_LARGE"}, 413)(scope, receive, send)
            if not msg.get("more_body"):
                break
        media_type = (
            dict(scope["headers"]).get(b"content-type", b"").split(b";", 1)[0].strip().lower()
        )
        if buf and (media_type in {b"application/json", b""} or media_type.endswith(b"+json")):
            try:
                parse_json(bytes(buf))
            except DataFormatError as exc:
                return await JSONResponse({"code": exc.code}, 422)(scope, receive, send)
        pending = True

        async def replay():
            nonlocal pending
            if pending:
                pending = False
                return {"type": "http.request", "body": bytes(buf), "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)


class Buckets:
    def __init__(self):
        self.lock = Lock()
        self.entries = {}

    def take(self, actor, qa):
        rate = 10 if qa else 5
        key = (actor, qa)
        with self.lock:
            now = time.monotonic()
            amount, last = self.entries.get(key, (rate * 2, now))
            available = min(rate * 2, amount + (now - last) * rate)
            if available < 1:
                raise BusinessError("RATE_LIMIT", 429)
            self.entries[key] = (available - 1, now)


def create_app(store, *, simulation: bool = False):
    app = FastAPI(title="GridAgent · 配网主动研判（本地模拟）", version="3.0.0")
    app.add_middleware(RequestLimit)
    source = store.source()
    llm = LLMClient()
    public_key = (store.home / "public.pem").read_bytes()
    limiter = Buckets()
    prefix = "/api/v1"
    bearer = HTTPBearer(auto_error=False)
    if simulation:
        from .sim_api import build_sim_router

        app.add_middleware(
            TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
        )
        app.include_router(build_sim_router(store, llm, source))

        @app.get("/mysql-console.js", include_in_schema=False)
        def mysql_console_script():
            return FileResponse(
                Path(__file__).resolve().parent / "static" / "mysql.js",
                media_type="text/javascript",
                headers={"Cache-Control": "no-store"},
            )

        @app.get("/", include_in_schema=False)
        @app.get("/ui", include_in_schema=False)
        def ui_home():
            ui_path = Path(__file__).resolve().parent / "static" / "index.html"
            return FileResponse(
                ui_path,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
            )

    @app.exception_handler(BusinessError)
    async def business_error(request, exc):
        return JSONResponse(
            {"code": exc.code},
            exc.status,
            headers={"Retry-After": "1"} if exc.status == 429 else None,
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse(
            {
                "code": "VALIDATION",
                "errors": [{"field": e["loc"], "type": e["type"]} for e in exc.errors()],
            },
            422,
        )

    @app.exception_handler(StorageUnavailable)
    @app.exception_handler(sqlite3.Error)
    async def unavailable(request, exc):
        return JSONResponse({"code": "STORAGE_UNAVAILABLE"}, 503)

    def identity(
        request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)
    ):
        if not credentials:
            raise BusinessError("AUTH_REQUIRED", 401)
        actor = verify(public_key, credentials.credentials)
        if request.method == "POST":
            limiter.take(actor, request.url.path.endswith("/qa"))
        return actor

    if store.backend == "mysql":
        from .mysql.routes import router_for

        app.include_router(router_for(store, identity))

    def accept(req, actor, key, request):
        trace = request.headers.get("X-Request-ID", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", trace):
            trace = uuid4().hex
        with store.session(True) as db:
            if store.backend == "mysql":
                from .mysql.routes import validate_request

                validate_request(db, actor, req)
            return submit(db, actor, req, key, trace)

    idem = Header(alias="Idempotency-Key", min_length=16, max_length=128, pattern=r"^[!-~]+$")

    @app.post(prefix + "/outage/tasks", status_code=202, response_model=TaskAccepted)
    def outage(
        req: OutageRequest, request: Request, actor: Actor = Depends(identity), key: str = idem
    ):
        return accept(req, actor, key, request)

    @app.post(prefix + "/events", status_code=202, response_model=TaskAccepted)
    def events(
        req: EventRequest, request: Request, actor: Actor = Depends(identity), key: str = idem
    ):
        return accept(req, actor, key, request)

    @app.get(prefix + "/tasks/{task_id}")
    def details(task_id: str, actor: Actor = Depends(identity)):
        with store.session() as db:
            return task_details(db, actor, task_id)

    @app.get(prefix + "/tasks/{task_id}/events")
    async def watch(
        task_id: str,
        actor: Actor = Depends(identity),
        last_event_id: int = Header(0, ge=0),
        credentials: HTTPAuthorizationCredentials = Depends(bearer),
    ):
        def read(cursor):
            verify(public_key, credentials.credentials)
            with store.session() as db:
                task = fetch_task(db, actor.tenant_id, task_id)
                authorize(db, actor, "task:read", task["area_id"])
                rows = db.execute(
                    """SELECT seq,event_type,payload FROM task_events
                         WHERE tenant_id=? AND task_id=? AND seq>? ORDER BY seq""",
                    (actor.tenant_id, task_id, cursor),
                ).fetchall()
                return rows, task["status"]

        first = await run_in_threadpool(read, last_event_id)

        async def stream():
            cursor = last_event_id
            rows, status = first
            heartbeat = time.monotonic() + 15
            while True:
                for row in rows:
                    cursor = row["seq"]
                    yield f"id: {cursor}\nevent: {row['event_type']}\ndata: {row['payload']}\n\n"
                if status not in ("QUEUED", "RUNNING", "DISPATCH_UNKNOWN", "WAITING_REVIEW"):
                    return
                if time.monotonic() >= heartbeat:
                    yield ": heartbeat\n\n"
                    heartbeat = time.monotonic() + 15
                await asyncio.sleep(0.5)
                try:
                    rows, status = await run_in_threadpool(read, cursor)
                except (BusinessError, StorageUnavailable, sqlite3.Error):
                    return

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post(prefix + "/drafts/{draft_id}/review", status_code=202, response_model=TaskAccepted)
    def decide(draft_id: str, req: ReviewRequest, actor: Actor = Depends(identity)):
        with store.session(True) as db:
            return review(db, actor, draft_id, req)

    @app.post(prefix + "/tasks/{task_id}/reconcile")
    def reconcile(task_id: str, actor: Actor = Depends(identity)):
        return reconcile_manual(store, actor, task_id)

    @app.post(prefix + "/orders/{order_id}/close")
    def close_order(order_id: str, actor: Actor = Depends(identity)):
        return close_local(store, actor, order_id, source)

    @app.get(prefix + "/orders/{order_id}")
    def order(order_id: str, actor: Actor = Depends(identity)):
        with store.session() as db:
            row = db.execute(
                """SELECT i.external_order_id,i.status,i.task_id,i.event_id,i.draft_id,i.version,t.area_id,c.closed_at
              FROM dispatch_intents i JOIN tasks t ON t.task_id=i.task_id AND t.tenant_id=i.tenant_id
              LEFT JOIN order_closures c ON c.task_id=i.task_id
              WHERE i.tenant_id=? AND i.external_order_id=?""",
                (actor.tenant_id, order_id),
            ).fetchone()
            if not row:
                raise BusinessError("ORDER_NOT_FOUND", 404)
            authorize(db, actor, "order:read", row["area_id"])
            return dict(row)

    @app.post(prefix + "/imports", status_code=202)
    def upload(file: UploadFile, actor: Actor = Depends(identity)):
        data = file.file.read(LIMIT + 1)
        with store.session(True) as db:
            return enqueue(db, actor, file.filename or "", data)

    @app.get(prefix + "/imports/{batch_id}")
    def batch(batch_id: str, actor: Actor = Depends(identity)):
        with store.session() as db:
            return report(db, actor, batch_id)

    @app.post(prefix + "/qa")
    def qa(req: QARequest, request: Request, actor: Actor = Depends(identity)):
        with store.session() as db:
            authorize(db, actor, "qa:read")
        result = answer(source, actor, req.query, llm=llm)
        if "text/event-stream" in request.headers.get("accept", ""):
            return StreamingResponse(
                iter([f"event: answer\ndata: {encode(result)}\n\n"]), media_type="text/event-stream"
            )
        return result

    @app.get("/health")
    def health():
        with store.session() as db:
            db.execute("SELECT 1 FROM tasks LIMIT 1")
        if store.backend == "mysql":
            return {
                "status": "ok",
                "backend": "mysql",
                "workspace": store.workspace,
                "mode": "replay-console" if simulation else "replay-api",
            }
        return {"status": "ok", "mode": "simulation" if simulation else "local-api"}

    return app

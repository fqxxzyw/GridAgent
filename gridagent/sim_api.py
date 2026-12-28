"""本地演示与全业务模拟控制台路由（挂载于 /api/sim）。

设计说明：
- 仅用于本机回环模拟与 UI 交互演练，不放宽 /api/v1 的任何鉴权、幂等或限流约束。
- 按所选后端访问运行库和独立提交的模拟工单回执。
"""

import json
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .adapters import FileSource, Receipt
from .contracts import Snapshot
from .db import BusinessError, fetch_task
from .demo import TENANT, token, write_json
from .imports import process_batch
from .runner import Runner
from .scenarios import build_scenario, list_scenarios, reset_demo_state


class TokenRequest(BaseModel):
    user_id: Literal["U001", "U002", "INGEST"] = "U001"
    use_current_version: bool = True


class WorkerStepRequest(BaseModel):
    fault_mode: Literal[
        "none", "timeout_after_commit", "unknown", "reject", "source_unavailable"
    ] = "none"
    max_steps: int = Field(1, ge=1, le=20)


class LLMConfigRequest(BaseModel):
    api_key: str | None = Field(None, max_length=256)
    base_url: str | None = Field(None, max_length=256)
    model: str | None = Field(None, max_length=128)
    enabled: bool | None = None


class _FaultyOrders:
    def __init__(self, gateway, mode: str):
        self.gateway = gateway
        self.mode = mode

    def submit(self, key, draft):
        if self.mode == "unknown":
            raise TimeoutError("simulated timeout before receipt")
        if self.mode == "reject":
            return Receipt("REJECTED")
        self.gateway.submit(key, draft)
        if self.mode == "timeout_after_commit":
            raise TimeoutError("simulated timeout after commit")
        return self.gateway.query(key)

    def query(self, key):
        if self.mode == "unknown":
            raise ConnectionError("simulated query failure")
        return self.gateway.query(key)


class _UnavailableSource:
    def read(self, *_):
        raise TimeoutError("simulated source unavailable")

    def policy(self, *_):
        raise TimeoutError("simulated policy unavailable")


def build_sim_router(store, llm, source: FileSource) -> APIRouter:
    def local_only(request: Request):
        if (
            store.backend == "mysql"
            and request.method not in ("GET", "HEAD")
            and (
                request.url.path.rstrip("/") in ("/api/sim/reset", "/api/sim/snapshot")
                or request.url.path.startswith("/api/sim/scenarios/")
            )
        ):
            raise BusinessError("READ_ONLY_DATASET", 403)
        if not request.client or request.client.host not in ("127.0.0.1", "::1", "testclient"):
            raise BusinessError("LOCAL_ONLY", 403)
        if (
            request.method not in ("GET", "HEAD")
            and request.headers.get("X-GridAgent-Simulation") != "1"
        ):
            raise BusinessError("SIMULATION_HEADER_REQUIRED", 403)

    router = APIRouter(
        prefix="/api/sim", tags=["simulation-console"], dependencies=[Depends(local_only)]
    )

    @router.get("/bootstrap")
    def bootstrap():
        with store.session() as db:
            users = [
                {
                    "tenant_id": r["tenant_id"],
                    "user_id": r["user_id"],
                    "status": r["status"],
                    "auth_version": r["auth_version"],
                    "permissions": json.loads(r["permissions"]),
                }
                for r in db.execute("SELECT * FROM users ORDER BY user_id").fetchall()
            ]
        req_path = store.home / "request.json"
        default_req = (
            json.loads(req_path.read_text(encoding="utf-8"))
            if store.backend == "sqlite" and req_path.exists()
            else None
        )
        return {
            "tenant_id": TENANT,
            "users": users,
            "backend": store.backend,
            "scenarios": list_scenarios() if store.backend == "sqlite" else [],
            "llm": llm.status(),
            "default_request": default_req,
            "snapshot_exists": store.backend == "mysql"
            or (store.home / TENANT / "T001.json").exists(),
        }

    @router.post("/token")
    def issue_token(req: TokenRequest):
        ver = 1
        if req.use_current_version:
            with store.session() as db:
                row = db.execute(
                    "SELECT auth_version FROM users WHERE tenant_id=? AND user_id=?",
                    (TENANT, req.user_id),
                ).fetchone()
                if row:
                    ver = row["auth_version"]
        return {
            "user_id": req.user_id,
            "auth_version": ver,
            "token": token(store, req.user_id, auth_version=ver),
            "note": "仅本地回环演示使用；不签发 DISPATCH 登录令牌",
        }

    @router.get("/overview")
    def overview():
        with store.session() as db:
            tasks = [
                {
                    "task_id": r["task_id"],
                    "event_id": r["event_id"],
                    "revision": r["revision"],
                    "area_id": r["area_id"],
                    "kind": r["kind"],
                    "user_id": r["user_id"],
                    "status": r["status"],
                    "reason": r["reason"],
                    "attempts": r["attempts"],
                    "created_at": r["created_at"],
                    "result": json.loads(r["result"]) if r["result"] else {},
                }
                for r in db.execute(
                    "SELECT * FROM tasks ORDER BY created_at DESC LIMIT 100"
                ).fetchall()
            ]
            drafts = [
                {
                    "draft_id": r["draft_id"],
                    "version": r["version"],
                    "task_id": r["task_id"],
                    "event_id": r["event_id"],
                    "area_id": r["area_id"],
                    "status": r["status"],
                    "payload": json.loads(r["payload"]),
                }
                for r in db.execute(
                    "SELECT * FROM drafts ORDER BY draft_id DESC LIMIT 100"
                ).fetchall()
            ]
            orders = [
                dict(r)
                for r in db.execute(
                    """SELECT i.external_order_id,i.status,i.task_id,i.event_id,
                              i.draft_id,i.version,i.checks,i.dispatch_scope,t.area_id
                       FROM dispatch_intents i
                       JOIN tasks t ON t.task_id=i.task_id AND t.tenant_id=i.tenant_id
                       ORDER BY t.created_at DESC LIMIT 100"""
                ).fetchall()
            ]
            batches = [
                {
                    "batch_id": r["batch_id"],
                    "user_id": r["user_id"],
                    "status": r["status"],
                    "error": r["error"],
                    "rows": [
                        dict(rr)
                        for rr in db.execute(
                            """SELECT r.`row_number`,r.task_id,r.error,t.status,t.reason
                               FROM import_rows r
                               LEFT JOIN tasks t ON r.task_id=t.task_id AND t.tenant_id=r.tenant_id
                               WHERE r.tenant_id=? AND r.batch_id=? ORDER BY r.`row_number`""",
                            (r["tenant_id"], r["batch_id"]),
                        ).fetchall()
                    ],
                }
                for r in db.execute(
                    "SELECT * FROM import_batches ORDER BY batch_id DESC LIMIT 50"
                ).fetchall()
            ]
            users = [
                {
                    "tenant_id": r["tenant_id"],
                    "user_id": r["user_id"],
                    "status": r["status"],
                    "auth_version": r["auth_version"],
                    "permissions": json.loads(r["permissions"]),
                }
                for r in db.execute("SELECT * FROM users ORDER BY user_id").fetchall()
            ]
            totals = dict(db.execute("SELECT status,count(*) FROM tasks GROUP BY status"))
            counts = {
                k.lower(): totals.get(k, 0)
                for k in (
                    "QUEUED",
                    "WAITING_REVIEW",
                    "DISPATCH_UNKNOWN",
                    "MANUAL_REQUIRED",
                    "COMPLETED",
                )
            }
            counts["total_tasks"] = sum(totals.values())
            counts["confirmed_orders"] = db.execute(
                "SELECT count(*) FROM dispatch_intents WHERE status='CONFIRMED'"
            ).fetchone()[0]
        return {
            "counts": counts,
            "tasks": tasks,
            "drafts": drafts,
            "orders": orders,
            "batches": batches,
            "users": users,
            "llm": llm.status(),
            "server_time": time.time(),
        }

    @router.get("/scenarios")
    def scenarios():
        return {"scenarios": list_scenarios() if store.backend == "sqlite" else []}

    @router.post("/scenarios/{scenario_id}/apply")
    def apply_scenario(scenario_id: str):
        try:
            snapshot, policy, req = build_scenario(scenario_id)
        except KeyError as exc:
            raise BusinessError("SCENARIO_NOT_FOUND", 404) from exc
        folder = store.home / TENANT
        folder.mkdir(exist_ok=True)
        write_json(folder / "T001.json", snapshot)
        write_json(folder / "policy.json", policy)
        write_json(store.home / "request.json", req)
        return {
            "scenario_id": scenario_id,
            "request": req.model_dump(mode="json"),
            "snapshot": snapshot.model_dump(mode="json"),
        }

    @router.get("/snapshot")
    def get_snapshot():
        snap, policy = source.read(TENANT, "T001")
        return {
            "snapshot": snap.model_dump(mode="json"),
            "policy": policy.model_dump(mode="json"),
        }

    @router.put("/snapshot")
    def put_snapshot(snapshot: Snapshot):
        if (snapshot.tenant_id, snapshot.area_id) != (TENANT, "T001"):
            raise BusinessError("SNAPSHOT_SCOPE", 403)
        folder = store.home / TENANT
        folder.mkdir(exist_ok=True)
        write_json(folder / "T001.json", snapshot)
        return {"saved": True, "topology_version": snapshot.topology_version}

    @router.post("/worker/step")
    def worker_step(req: WorkerStepRequest):
        ran_imports = 0
        ran_tasks = 0
        orders = (
            _FaultyOrders(store.orders(), req.fault_mode)
            if req.fault_mode in ("timeout_after_commit", "unknown", "reject")
            else store.orders()
        )
        src = _UnavailableSource() if req.fault_mode == "source_unavailable" else source
        for _ in range(req.max_steps):
            imp = bool(process_batch(store))
            tsk = bool(Runner(store, source=src, orders=orders).once())
            ran_imports += int(imp)
            ran_tasks += int(tsk)
            if not imp and not tsk:
                break
        return {
            "fault_mode": req.fault_mode,
            "imports_processed": ran_imports,
            "tasks_processed": ran_tasks,
        }

    @router.post("/worker/fast-forward")
    def fast_forward():
        with store.session(True) as db:
            db.execute("UPDATE tasks SET due=0 WHERE status IN ('QUEUED','DISPATCH_UNKNOWN')")
            db.execute("UPDATE dispatch_intents SET sent_at=0 WHERE status='UNKNOWN'")
        return {"fast_forwarded": True}

    @router.post("/users/{user_id}/toggle")
    def toggle_user(user_id: str):
        with store.session(True) as db:
            row = db.execute(
                "SELECT status, auth_version FROM users WHERE tenant_id=? AND user_id=?",
                (TENANT, user_id),
            ).fetchone()
            if not row:
                raise BusinessError("USER_NOT_FOUND", 404)
            new_status = "REVOKED" if row["status"] == "ACTIVE" else "ACTIVE"
            new_version = row["auth_version"] + 1
            db.execute(
                "UPDATE users SET status=?, auth_version=? WHERE tenant_id=? AND user_id=?",
                (new_status, new_version, TENANT, user_id),
            )
        return {"user_id": user_id, "status": new_status, "auth_version": new_version}

    @router.get("/llm/status")
    def llm_status():
        return llm.status()

    @router.post("/llm/config")
    def llm_config(req: LLMConfigRequest):
        return llm.update(
            api_key=req.api_key,
            base_url=req.base_url,
            model=req.model,
            enabled=req.enabled,
        )

    @router.post("/tasks/{task_id}/summary")
    def task_summary(task_id: str):
        with store.session() as db:
            task = fetch_task(db, TENANT, task_id)
            draft_row = db.execute(
                "SELECT draft_id,version,status,payload FROM drafts"
                " WHERE tenant_id=? AND task_id=? ORDER BY version DESC LIMIT 1",
                (TENANT, task_id),
            ).fetchone()
            disp_row = db.execute(
                "SELECT external_order_id,status FROM dispatch_intents"
                " WHERE tenant_id=? AND task_id=?",
                (TENANT, task_id),
            ).fetchone()
        detail = {
            "task_id": task["task_id"],
            "status": task["status"],
            "reason": task["reason"],
            "result": json.loads(task["result"]) if task["result"] else {},
        }
        if draft_row:
            p = json.loads(draft_row["payload"])
            detail["draft"] = {
                "draft_id": draft_row["draft_id"],
                "version": draft_row["version"],
                "status": draft_row["status"],
                "risk_level": p.get("risk_level"),
            }
        if disp_row:
            detail["dispatch"] = dict(disp_row)
        return llm.summarize_task(detail)

    @router.get("/examples/xlsx")
    def download_example_xlsx():
        path = Path(__file__).resolve().parent.parent / "examples" / "工单导入示例.xlsx"
        if not path.exists():
            raise BusinessError("EXAMPLE_NOT_FOUND", 404)
        return FileResponse(
            path,
            filename="工单导入示例.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    @router.post("/reset")
    def reset():
        return reset_demo_state(store)

    return router

"""可恢复执行器。准备阶段可重算，SENDING 之后只允许查单。"""

import json
import logging
import random
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Event, Thread

from .access import Actor, authorize
from .adapters import OrderGateway, Receipt
from .assessment import GRAPH
from .contracts import ImportFields, OutageRequest, WorkOrderDraft
from .db import (
    BusinessError,
    StorageUnavailable,
    Store,
    digest,
    emit,
    encode,
    fetch_task,
    next_id,
    transition,
)

log = logging.getLogger(__name__)
DELAYS = (5, 15, 30)
RECHECK = {
    "INCOMPLETE_OR_CONFLICTING_READINGS",
    "ALARM_MISMATCH",
    "NO_NORMAL_NEIGHBOR",
    "SWITCH_UNVERIFIED",
}


class LostLease(Exception):
    pass


def claim(store):
    with store.session(True) as db:
        now = time.time()
        row = db.execute(
            """SELECT * FROM tasks WHERE
            (status IN ('QUEUED','DISPATCH_UNKNOWN') AND due<=?) OR
            (status='RUNNING' AND lease_until<=?)
            ORDER BY CASE WHEN status='QUEUED' THEN 1 ELSE 0 END,due,created_at LIMIT 1""",
            (now, now),
        ).fetchone()
        if not row:
            return None
        db.execute(
            """UPDATE tasks SET fence=fence+1,lease_until=?,status='RUNNING',
                    attempts=attempts+1 WHERE task_id=?""",
            (now + 60, row["task_id"]),
        )
        task = fetch_task(db, row["tenant_id"], row["task_id"])
        emit(db, task, "RUNNING", fence=task["fence"], previous=row["status"])
        return task


def own(db, task):
    current = fetch_task(db, task["tenant_id"], task["task_id"])
    if (
        current["status"] != "RUNNING"
        or current["fence"] != task["fence"]
        or current["lease_until"] <= time.time()
    ):
        raise LostLease()
    return current


@contextmanager
def heartbeat(store, task):
    """按当前 fence 续约，超出活跃预算后停止延长。任务结束立即唤醒并回收线程。"""
    stop = Event()
    deadline = time.monotonic() + 120

    def renew():
        while not stop.wait(10):
            try:
                with store.session(True) as db:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    now = time.time()
                    updated = db.execute(
                        """UPDATE tasks SET lease_until=? WHERE task_id=? AND fence=?
                           AND status='RUNNING' AND lease_until>?""",
                        (now + min(60, remaining), task["task_id"], task["fence"], now),
                    ).rowcount
                    if not updated:
                        return
            except (sqlite3.Error, StorageUnavailable):
                log.warning("lease renewal unavailable task=%s", task["task_id"])
                return

    thread = Thread(target=renew, name=f"lease-{task['task_id']}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=3)


def intent_for(db, task):
    return db.execute(
        "SELECT * FROM dispatch_intents WHERE tenant_id=? AND task_id=?",
        (task["tenant_id"], task["task_id"]),
    ).fetchone()


def check_creator(db, t):
    authorize(
        db, Actor(t["tenant_id"], t["user_id"], t["auth_version"]), t["permission"], t["area_id"]
    )


def require_approval(db, t, draft):
    check_creator(db, t)
    dispatcher = db.execute(
        "SELECT auth_version FROM users WHERE tenant_id=? AND user_id='DISPATCH'", (t["tenant_id"],)
    ).fetchone()
    if not dispatcher:
        raise BusinessError("DISPATCH_IDENTITY_UNAVAILABLE")
    authorize(db, Actor(t["tenant_id"], "DISPATCH", dispatcher[0]), "order:dispatch", t["area_id"])
    if draft.risk_level == "LOW":
        return
    row = db.execute(
        "SELECT * FROM reviews WHERE tenant_id=? AND draft_id=? AND version=?",
        (t["tenant_id"], draft.draft_id, draft.version),
    ).fetchone()
    if (
        draft.risk_level != "HIGH"
        or not row
        or row["status"] != "ACTIVE"
        or row["decision"] != "APPROVE"
        or row["reviewer_id"] == t["user_id"]
        or not 0 <= time.time() - row["decided_at"] < 1800
    ):
        raise BusinessError("APPROVAL_MISSING_OR_EXPIRED")
    authorize(
        db,
        Actor(t["tenant_id"], row["reviewer_id"], row["auth_version"]),
        "order:review",
        t["area_id"],
    )


def serializable(state):
    info = {
        k: state[k].model_dump(mode="json")
        for k in ("diagnosis", "topology", "draft", "rule_check")
        if k in state
    }
    info["evidence_ids"] = state["evidence_ids"]
    snap = state["snapshot"]
    node = info.get("draft", {}).get("suspected_node")
    # 量测允许更新。已审的资产、风险标记、适用条款和拓扑版本不得静默变化。
    if node:
        info["fact_hash"] = digest(
            [
                snap.devices[node].model_dump(mode="json", exclude={"sampled_at"}),
                snap.risk.model_dump(),
                state["policy"].model_dump(mode="json"),
                snap.topology_version,
                sorted(snap.edge_refs),
            ]
        )
    return info


def save_evidence(db, t, state, ids):
    s = state["snapshot"].model_dump(mode="json")
    items = [
        ("meter", s.pop("readings")),
        ("alarm", s.pop("alarms")),
        ("topology", s),
        ("policy", state["policy"].model_dump(mode="json")),
    ]
    for eid, (source, payload) in zip(ids, items, strict=True):
        version = state["policy"].policy_version if source == "policy" else s["topology_version"]
        db.execute(
            "INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?,?)",
            (
                t["tenant_id"],
                eid,
                t["task_id"],
                source,
                digest(payload),
                state["now"].timestamp(),
                "RAW",
                version,
                encode(payload),
            ),
        )


class Runner:
    def __init__(self, store: Store, source=None, orders: OrderGateway | None = None):
        self.store = store
        self.source = source or store.source()
        self.orders = orders or store.orders()

    def once(self):
        t = claim(self.store)
        if not t:
            return False
        try:
            try:
                with heartbeat(self.store, t):
                    self.process(t)
            except LostLease:
                raise
            except StorageUnavailable:
                # 提交结果可能不明，等待租约过期后从数据库检查点恢复。
                raise
            except BusinessError as exc:
                self.fail(t, exc.code)
            except Exception as exc:
                log.error(
                    "task=%s trace=%s exception=%s", t["task_id"], t["trace_id"], type(exc).__name__
                )
                self.fail(t, "UNEXPECTED", failed=True)
        except LostLease:
            log.warning("lease lost task=%s", t["task_id"])
        return True

    def fail(self, t, reason, failed=False):
        with self.store.session(True) as db:
            own(db, t)
            intent = intent_for(db, t)
            if intent and intent["status"] in ("SENDING", "UNKNOWN"):
                self.finish(db, t, Receipt("UNKNOWN"), query=False)
                return
            if intent and intent["status"] == "PREPARED":
                db.execute(
                    "UPDATE dispatch_intents SET status='REJECTED' WHERE task_id=?", (t["task_id"],)
                )
            transition(db, t, "FAILED" if failed else "MANUAL_REQUIRED", reason)

    def assess(self, t, draft_id, ids):
        model = ImportFields if t["kind"] == "IMPORT" else OutageRequest
        req = model.model_validate_json(t["request"])
        for n in range(3):
            try:
                if hasattr(self.source, "assessment_input"):
                    s, p, at = self.source.assessment_input(t["tenant_id"], t["area_id"], req)
                else:
                    s, p = self.source.read(t["tenant_id"], t["area_id"])
                    at = datetime.now(UTC)
                if (s.tenant_id, s.area_id, p.tenant_id) != (
                    t["tenant_id"],
                    t["area_id"],
                    t["tenant_id"],
                ):
                    raise BusinessError("EVIDENCE_SCOPE")
                state = GRAPH.invoke(
                    dict(
                        request=req,
                        now=at,
                        snapshot=s,
                        policy=p,
                        draft_id=draft_id,
                        version=1,
                        evidence_ids=ids,
                    ),
                    {"recursion_limit": 40},
                )
                if state.get("reason") not in RECHECK or n == 2:
                    return state
                reason = state["reason"]
            except OSError as exc:
                if n == 2:
                    raise BusinessError("SOURCE_UNAVAILABLE") from exc
                reason = "SOURCE_RETRY"
            with self.store.session(True) as db:
                own(db, t)
                emit(db, t, "SUPPLEMENT", attempt=n + 1, reason=reason)
            time.sleep(0.5 * 2**n + random.uniform(0, 0.1))
        raise RuntimeError("retry exhausted")

    def process(self, t):
        with self.store.session() as db:
            intent = intent_for(db, t)
        if intent and intent["status"] in ("SENDING", "UNKNOWN"):
            self.reconcile(t, intent)
            return
        if t["attempts"] > 5:
            raise BusinessError("RECOVERY_LIMIT")
        result = json.loads(t["result"])
        if not result:
            with self.store.session(True) as db:
                own(db, t)
                check_creator(db, t)
                draft_id = next_id(db, "DRAFT")
                ids = [next_id(db, "E") for _ in range(4)]
            state = self.assess(t, draft_id, ids)
            result = serializable(state)
            with self.store.session(True) as db:
                own(db, t)
                check_creator(db, t)
                save_evidence(db, t, state, ids)
                db.execute(
                    "UPDATE tasks SET result=? WHERE task_id=?", (encode(result), t["task_id"])
                )
                for key in ("diagnosis", "topology", "draft", "rule_check"):
                    if key in result:
                        emit(db, t, key.upper(), evidence_ids=ids)
                if "draft" in result:
                    db.execute(
                        "INSERT INTO drafts VALUES(?,?,?,?,?,?,?,?)",
                        (
                            t["tenant_id"],
                            draft_id,
                            1,
                            t["task_id"],
                            t["event_id"],
                            t["area_id"],
                            encode(result["draft"]),
                            state["outcome"],
                        ),
                    )
                if state["outcome"] != "READY":
                    transition(db, t, state["outcome"], state.get("reason"))
                    return
        draft = WorkOrderDraft.model_validate(result["draft"])
        key = self.prepare(t, draft)
        # PREPARED 可安全恢复。发送前重新取当前快照，严格比较已审事实。
        current = self.assess(t, draft.draft_id, draft.evidence_ids)
        if current["outcome"] not in ("WAITING_REVIEW", "READY") or serializable(current) != result:
            raise BusinessError(current.get("reason") or "FACTS_CHANGED")
        with self.store.session(True) as db:
            own(db, t)
            require_approval(db, t, draft)
            guard_time = current["now"] if self.store.backend == "mysql" else datetime.now(UTC)
            if not current["policy"].active(guard_time):
                raise BusinessError("POLICY_EXPIRED")
            snap = current["snapshot"]
            samples = [snap.devices[draft.suspected_node].sampled_at]
            affected = set(current["diagnosis"].affected_meters)
            latest = {}
            for r in snap.readings:
                if r.meter_id in affected:
                    latest[r.meter_id] = max(r.sampled_at, latest.get(r.meter_id, r.sampled_at))
            samples.extend(latest.values())
            if (guard_time - min(samples)).total_seconds() > 120:
                raise BusinessError("STALE_AT_DISPATCH")
            # 外部引用或客户端告警时间均不能把旧告警伪装成新的一次停电。
            last_closed = db.execute(
                """SELECT max(c.closed_at) FROM order_closures c
                   JOIN dispatch_intents i ON i.task_id=c.task_id
                   WHERE i.tenant_id=? AND i.dispatch_scope=?""",
                (t["tenant_id"], f"{t['area_id']}:{draft.suspected_node}"),
            ).fetchone()[0]
            if last_closed is not None:
                confirmed = set()
                for alarm in snap.alarms:
                    if (
                        alarm.type == "OUTAGE"
                        and alarm.cleared_at is None
                        and alarm.occurred_at.timestamp() > last_closed
                    ):
                        confirmed.update(alarm.meter_ids)
                if not affected <= confirmed:
                    raise BusinessError("PREVIOUS_INCIDENT_REPLAY")
            guard_ids = [next_id(db, "E") for _ in range(4)]
            save_evidence(db, t, current, guard_ids)
            own(db, t)
            updated = db.execute(
                """UPDATE dispatch_intents SET status='SENDING',sent_at=?
                       WHERE task_id=? AND dispatch_key=? AND status='PREPARED'""",
                (time.time(), t["task_id"], key),
            ).rowcount
            if updated != 1:
                raise BusinessError("INTENT_CONFLICT")
            emit(db, t, "SENDING", evidence_ids=guard_ids)
        try:
            receipt = self.orders.submit(key, draft)
        except OSError as exc:
            log.warning("submit uncertain task=%s error=%s", t["task_id"], type(exc).__name__)
            receipt = Receipt("UNKNOWN")
        with self.store.session(True) as db:
            own(db, t)
            self.finish(db, t, receipt, query=False)

    def prepare(self, t, draft):
        tenant = t["tenant_id"]
        scope = f"{t['area_id']}:{draft.suspected_node}"
        key = digest([tenant, t["event_id"], scope])
        with self.store.session(True) as db:
            own(db, t)
            require_approval(db, t, draft)
            saved = db.execute(
                "SELECT payload FROM drafts WHERE tenant_id=? AND task_id=? AND version=?",
                (tenant, t["task_id"], draft.version),
            ).fetchone()
            if not saved or json.loads(saved["payload"]) != draft.model_dump(mode="json"):
                raise BusinessError("DRAFT_CONFLICT")
            other = db.execute(
                """SELECT 1 FROM dispatch_intents i
                   LEFT JOIN order_closures c ON i.task_id=c.task_id
                   WHERE i.tenant_id=? AND i.dispatch_scope=? AND i.task_id<>?
                   AND i.status<>'REJECTED' AND (c.closed_at IS NULL OR c.closed_at>=?)""",
                (
                    tenant,
                    scope,
                    t["task_id"],
                    t["created_at"]
                    if t["kind"] == "IMPORT"
                    else OutageRequest.model_validate_json(t["request"]).alarm_time.timestamp(),
                ),
            ).fetchone()
            if other:
                raise BusinessError("DUPLICATE_SCOPE")
            prev = intent_for(db, t)
            if prev:
                if prev["status"] != "PREPARED" or prev["dispatch_key"] != key:
                    raise BusinessError("INTENT_CONFLICT")
            else:
                db.execute(
                    """INSERT INTO dispatch_intents(tenant_id,event_id,dispatch_scope,dispatch_key,
                          task_id,draft_id,version,status) VALUES(?,?,?,?,?,?,?,'PREPARED')""",
                    (
                        tenant,
                        t["event_id"],
                        scope,
                        key,
                        t["task_id"],
                        draft.draft_id,
                        draft.version,
                    ),
                )
                emit(db, t, "PREPARED")
        return key

    def reconcile(self, t, intent):
        if time.time() < intent["sent_at"] + DELAYS[intent["checks"]]:
            with self.store.session(True) as db:
                own(db, t)
                self.finish(db, t, Receipt("UNKNOWN"), query=False)
            return
        try:
            receipt = self.orders.query(intent["dispatch_key"])
        except Exception as exc:
            log.warning("query task=%s error=%s", t["task_id"], type(exc).__name__)
            receipt = Receipt("UNKNOWN")
        with self.store.session(True) as db:
            own(db, t)
            self.finish(db, t, receipt, query=True)

    @staticmethod
    def finish(db, t, receipt, query):
        intent = intent_for(db, t)
        checks = intent["checks"] + int(query)
        if receipt.status == "CONFIRMED" and receipt.external_order_id:
            status, task_status, reason = "CONFIRMED", "COMPLETED", None
        elif receipt.status == "REJECTED":
            status, task_status, reason = "REJECTED", "REJECTED", "EXTERNAL_REJECTED"
        else:
            status, reason = "UNKNOWN", "RECEIPT_UNKNOWN"
            task_status = "DISPATCH_UNKNOWN" if checks < len(DELAYS) else "MANUAL_REQUIRED"
        due = intent["sent_at"] + DELAYS[checks] if task_status == "DISPATCH_UNKNOWN" else 0
        db.execute(
            "UPDATE dispatch_intents SET status=?,external_order_id=?,checks=? WHERE task_id=?",
            (
                status,
                receipt.external_order_id if status == "CONFIRMED" else None,
                checks,
                t["task_id"],
            ),
        )
        emit(db, t, "RECEIPT", status=status, checks=checks)
        transition(db, t, task_status, reason, due)

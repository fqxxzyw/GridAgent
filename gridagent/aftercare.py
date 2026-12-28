"""派发后跟进。人工查单永远不创建工单，归档只解除本地的重复派单拦截。"""

import json
import time
from collections import defaultdict
from datetime import UTC, datetime

from .access import authorize
from .adapters import OrderGateway
from .assessment import fresh, meter_state
from .db import BusinessError, emit, fetch_task, next_id
from .runner import Runner, intent_for
from .topology import Forest, InvalidTree


def _unknown(db, actor, task_id):
    task = fetch_task(db, actor.tenant_id, task_id)
    authorize(db, actor, "order:reconcile", task["area_id"])
    intent = intent_for(db, task)
    if not intent:
        raise BusinessError("NO_INTENT")
    if intent["status"] in ("CONFIRMED", "REJECTED"):
        return task, intent
    if (
        task["status"] != "MANUAL_REQUIRED"
        or intent["status"] != "UNKNOWN"
        or task["reason"] != "RECEIPT_UNKNOWN"
    ):
        raise BusinessError("NOT_MANUAL_RECONCILIATION")
    return task, intent


def reconcile_manual(store, actor, task_id, gateway: OrderGateway | None = None):
    """自动查单耗尽后仅允许有权限的人员按原键再查；结果不明确时保留原状态。"""
    with store.session() as db:
        task, intent = _unknown(db, actor, task_id)
    if intent["status"] == "UNKNOWN":
        try:
            receipt = (gateway or store.orders()).query(intent["dispatch_key"])
        except OSError as exc:
            raise BusinessError("ORDER_QUERY_UNAVAILABLE", 503) from exc
        with store.session(True) as db:
            task, current = _unknown(db, actor, task_id)
            if current["dispatch_key"] != intent["dispatch_key"]:
                raise BusinessError("INTENT_CHANGED")
            if current["status"] == "UNKNOWN":
                emit(db, task, "MANUAL_RECONCILIATION", operator=actor.user_id)
                Runner.finish(db, task, receipt, query=True)
            intent = intent_for(db, task)
    return {
        "task_id": task_id,
        "dispatch_status": intent["status"],
        "external_order_id": intent["external_order_id"],
    }


def _lookup(db, actor, order_id):
    row = db.execute(
        """SELECT i.*, t.area_id,t.result,c.closed_at,c.evidence_id
                    FROM dispatch_intents i JOIN tasks t ON i.task_id=t.task_id
                    LEFT JOIN order_closures c ON c.task_id=i.task_id
                    WHERE i.tenant_id=? AND i.external_order_id=? AND i.status='CONFIRMED'""",
        (actor.tenant_id, order_id),
    ).fetchone()
    if not row:
        raise BusinessError("ORDER_NOT_FOUND", 404)
    authorize(db, actor, "order:close", row["area_id"])
    return row


def _recovery(snapshot, row):
    result = json.loads(row["result"])
    node = result["draft"]["suspected_node"]
    if node in snapshot.active_order_nodes:
        raise BusinessError("EXTERNAL_ORDER_STILL_ACTIVE")
    if result["topology"]["topology_version"] != snapshot.topology_version:
        raise BusinessError("TOPOLOGY_CHANGED")
    targets = set(result["diagnosis"]["affected_meters"])
    try:
        if not targets or Forest(snapshot).downstream(node) != targets:
            raise BusinessError("SCOPE_CHANGED")
    except InvalidTree as exc:
        raise BusinessError("INVALID_TOPOLOGY") from exc
    now = datetime.now(UTC)
    recovered = {}
    samples = defaultdict(list)
    for alarm in snapshot.alarms:
        covered = set(alarm.meter_ids) & targets
        if not covered:
            continue
        if alarm.occurred_at > now or (
            alarm.cleared_at and not alarm.occurred_at <= alarm.cleared_at <= now
        ):
            raise BusinessError("ALARM_TIME_CONFLICT")
        if alarm.type in ("OUTAGE", "COMMUNICATION_FAILURE") and alarm.cleared_at is None:
            raise BusinessError("ALARM_STILL_ACTIVE")
        if alarm.type not in ("OUTAGE", "RECOVERY"):
            continue
        at = alarm.cleared_at if alarm.type == "OUTAGE" else alarm.occurred_at
        if at and at.timestamp() > row["sent_at"] and fresh(at, now):
            for meter in covered:
                recovered[meter] = max(at, recovered.get(meter, at))
    if targets != recovered.keys():
        raise BusinessError("RECOVERY_NOT_CONFIRMED")
    for r in snapshot.readings:
        if r.meter_id in targets and r.sampled_at >= recovered[r.meter_id]:
            samples[r.meter_id].append(r)
    if any(meter_state(samples[m], now) != "normal" for m in targets):
        raise BusinessError("RECOVERY_READINGS_INCOMPLETE")
    return max(recovered.values()).timestamp()


def close_local(store, actor, order_id, source=None):
    """核查恢复后本地归档。保留派单意图、回执和全部历史记录。"""
    with store.session() as db:
        row = _lookup(db, actor, order_id)
    if row["closed_at"] is not None:
        return {
            "order_id": order_id,
            "closed_at": row["closed_at"],
            "evidence_id": row["evidence_id"],
        }
    snap, _ = (source or store.source()).read(actor.tenant_id, row["area_id"])
    if (snap.tenant_id, snap.area_id) != (actor.tenant_id, row["area_id"]):
        raise BusinessError("SNAPSHOT_SCOPE", 403)
    recovered_at = _recovery(snap, row)
    payload = snap.model_dump_json()
    with store.session(True) as db:
        current = _lookup(db, actor, order_id)
        if current["dispatch_key"] != row["dispatch_key"]:
            raise BusinessError("INTENT_CHANGED")
        if current["closed_at"] is not None:
            return {
                "order_id": order_id,
                "closed_at": current["closed_at"],
                "evidence_id": current["evidence_id"],
            }
        now = time.time()
        if now - recovered_at > 120:
            raise BusinessError("RECOVERY_STALE")
        evidence = next_id(db, "E")
        db.execute(
            "INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?,?)",
            (
                actor.tenant_id,
                evidence,
                row["task_id"],
                "recovery",
                order_id,
                now,
                "VERIFIED",
                snap.topology_version,
                payload,
            ),
        )
        db.execute(
            "INSERT INTO order_closures VALUES(?,?,?,?,?,?)",
            (row["task_id"], actor.tenant_id, actor.user_id, evidence, recovered_at, now),
        )
        emit(db, row, "ORDER_CLOSED", operator=actor.user_id, evidence_id=evidence)
    return {"order_id": order_id, "closed_at": now, "evidence_id": evidence}

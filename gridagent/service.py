"""短事务业务服务。HTTP 重放、来源告警、事件版本和派单各有独立的去重边界。"""

import json
import time
from uuid import uuid4

from .access import authorize
from .contracts import EventRequest, ImportFields, OutageRequest
from .db import BusinessError, digest, emit, encode, fetch_task, next_id, transition


def accepted(task):
    return {"task_id": task["task_id"], "status": task["status"]}


def submit(db, actor, req, key, trace=None):
    tenant = actor.tenant_id
    automatic = isinstance(req, EventRequest)
    imported = isinstance(req, ImportFields)
    route = "order:import" if imported else ("event:ingest" if automatic else "outage:create")
    authorize(db, actor, route, req.area_id)
    payload = req.model_dump(mode="json")
    fingerprint = digest(payload)
    idem = (tenant, actor.user_id, route, key)
    existing = db.execute(
        """SELECT * FROM idempotency WHERE tenant_id=? AND user_id=?
                         AND route=? AND request_key=?""",
        idem,
    ).fetchone()
    if existing:
        if existing["request_hash"] != fingerprint:
            raise BusinessError("IDEMPOTENCY_CONFLICT")
        return accepted(fetch_task(db, tenant, existing["task_id"]))
    source = None
    if automatic:
        source = (tenant, req.area_id, req.source_event_id)
        row = db.execute(
            "SELECT * FROM sources WHERE tenant_id=? AND area_id=? AND source_event_id=?", source
        ).fetchone()
        if row:
            if row["request_hash"] != fingerprint:
                raise BusinessError("SOURCE_CONFLICT")
            db.execute(
                "INSERT INTO idempotency VALUES(?,?,?,?,?,?)", (*idem, fingerprint, row["task_id"])
            )
            return accepted(fetch_task(db, tenant, row["task_id"]))
        payload.pop("source_event_id")
    now = time.time()
    event_id = req.external_ref if imported else req.event_id
    alarm_time = now if imported else req.alarm_time.timestamp()
    previous = db.execute(
        """SELECT * FROM tasks WHERE tenant_id=? AND event_id=?
                        ORDER BY revision DESC LIMIT 1""",
        (tenant, event_id),
    ).fetchone()
    revision = 1
    due = now
    task_id = None
    if previous:
        if previous["area_id"] != req.area_id:
            raise BusinessError("EVENT_CONFLICT")
        if previous["request"] == encode(payload):
            task_id = previous["task_id"]
        elif automatic and previous["permission"] == route:
            # 仅同一个业务事件内合并。不同事件不能仅凭时间相近强行合并。
            prior = OutageRequest.model_validate_json(previous["request"])
            start = prior.alarm_time.timestamp()
            if not start <= alarm_time <= start + 60 or prior.alarm_type != req.alarm_type:
                raise BusinessError("WINDOW_CONFLICT")
            merged = sorted(set(prior.meter_ids) | set(req.meter_ids))
            if len(merged) > 500:
                raise BusinessError("METER_LIMIT", 422)
            if merged == prior.meter_ids:
                task_id = previous["task_id"]
            elif previous["status"] != "QUEUED" or previous["attempts"]:
                raise BusinessError("EVENT_ALREADY_PROCESSING")
            else:
                revision = previous["revision"] + 1
                payload = prior.model_dump(mode="json")
                payload["meter_ids"] = merged
                alarm_time = start
                transition(db, previous, "CANCELLED", "SUPERSEDED")
        else:
            raise BusinessError("EVENT_CONFLICT")
    if not task_id:
        if db.execute("SELECT count(*) FROM tasks WHERE status='QUEUED'").fetchone()[0] >= 200:
            raise BusinessError("QUEUE_FULL", 429)
        if not imported:
            db.execute(
                "INSERT INTO outage_events VALUES(?,?,?,?,?,?,?)",
                (
                    tenant,
                    event_id,
                    revision,
                    req.area_id,
                    alarm_time,
                    digest(payload),
                    encode(payload),
                ),
            )
        if automatic:
            due = max(now, min(now + 60, alarm_time + 60))
        task_id = next_id(db, "TASK")
        db.execute(
            """INSERT INTO tasks(task_id,tenant_id,user_id,auth_version,trace_id,kind,permission,
                    area_id,event_id,revision,request,created_at,due,status)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'QUEUED')""",
            (
                task_id,
                tenant,
                actor.user_id,
                actor.auth_version,
                trace or uuid4().hex,
                "IMPORT" if imported else "OUTAGE",
                route,
                req.area_id,
                event_id,
                revision,
                encode(payload),
                now,
                due,
            ),
        )
        emit(db, fetch_task(db, tenant, task_id), "QUEUED", event_id=event_id, revision=revision)
    db.execute("INSERT INTO idempotency VALUES(?,?,?,?,?,?)", (*idem, fingerprint, task_id))
    if source:
        db.execute("INSERT INTO sources VALUES(?,?,?,?,?)", (*source, fingerprint, task_id))
    return accepted(fetch_task(db, tenant, task_id))


def review(db, actor, draft_id, req):
    identity = (actor.tenant_id, draft_id, req.version)
    draft = db.execute(
        "SELECT * FROM drafts WHERE tenant_id=? AND draft_id=? AND version=?", identity
    ).fetchone()
    if not draft:
        raise BusinessError("DRAFT_VERSION_NOT_FOUND", 404)
    authorize(db, actor, "order:review", draft["area_id"])
    task = fetch_task(db, actor.tenant_id, draft["task_id"])
    if task["user_id"] == actor.user_id:
        raise BusinessError("SELF_REVIEW", 403)
    prior = db.execute(
        "SELECT * FROM reviews WHERE tenant_id=? AND draft_id=? AND version=?", identity
    ).fetchone()
    if prior:
        if (prior["reviewer_id"], prior["decision"], prior["comment"]) == (
            actor.user_id,
            req.decision,
            req.comment,
        ):
            return accepted(task)
        raise BusinessError("ALREADY_REVIEWED")
    if task["status"] != "WAITING_REVIEW" or draft["status"] != "WAITING_REVIEW":
        raise BusinessError("NOT_REVIEWABLE")
    db.execute(
        "INSERT INTO reviews VALUES(?,?,?,?,?,?,?,?,?)",
        (
            *identity,
            actor.user_id,
            actor.auth_version,
            req.decision,
            time.time(),
            req.comment,
            "ACTIVE",
        ),
    )
    db.execute(
        "UPDATE drafts SET status=? WHERE tenant_id=? AND draft_id=? AND version=?",
        (req.decision, *identity),
    )
    emit(db, task, "REVIEW", reviewer_id=actor.user_id, decision=req.decision, version=req.version)
    status = "QUEUED" if req.decision == "APPROVE" else "REJECTED"
    transition(db, task, status)
    return {"task_id": task["task_id"], "status": status}


def task_details(db, actor, task_id):
    t = fetch_task(db, actor.tenant_id, task_id)
    authorize(db, actor, "task:read", t["area_id"])
    info = {
        k: t[k]
        for k in (
            "task_id",
            "event_id",
            "area_id",
            "kind",
            "revision",
            "trace_id",
            "status",
            "reason",
            "created_at",
        )
    }
    info.update(json.loads(t["result"]))
    info["events"] = [
        dict(row)
        for row in db.execute(
            "SELECT seq,event_type,payload,created_at FROM task_events WHERE tenant_id=? AND task_id=? ORDER BY seq",
            (actor.tenant_id, task_id),
        )
    ]
    intent = db.execute(
        """SELECT i.status,i.external_order_id,i.checks,c.closed_at FROM dispatch_intents i LEFT JOIN order_closures c ON i.task_id=c.task_id WHERE i.task_id=?""",
        (task_id,),
    ).fetchone()
    if intent:
        info["dispatch"] = dict(intent)
    return info

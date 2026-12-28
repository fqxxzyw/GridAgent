"""带权限的业务日目录、量测与告警受理。"""

from fastapi import APIRouter, Depends, Header

from ..access import Actor, authorize
from ..contracts import ID, EventRequest, TaskAccepted
from ..db import BusinessError
from ..service import submit
from .source import alarm_group, utc


def validate_request(db, actor, req):
    automatic = isinstance(req, EventRequest)
    authorize(db, actor, "event:ingest" if automatic else "outage:create", req.area_id)
    _, _, canonical = alarm_group(db, actor.tenant_id, req.area_id)
    if not canonical:
        raise BusinessError("NO_ALARM", 404)
    if req.model_dump(exclude={"source_event_id"}) != canonical.model_dump():
        raise BusinessError("ALARM_REQUEST_MISMATCH")


def router_for(store, identity):
    router = APIRouter(prefix="/api/v1", tags=["mysql-replay"])
    source = store.source()

    @router.get("/areas")
    def areas(actor: Actor = Depends(identity)):
        with store.session() as db:
            authorize(db, actor, "task:read")
            rows = db.execute(
                """SELECT a.area_id,a.area_name,a.team_id,a.feeder_id,a.meter_count,a.as_of,
                  e.event_id,e.alarm_time,e.reported_count,e.alarm_type,t.task_id,t.status
               FROM sim_areas a JOIN area_acl x ON x.tenant_id=a.tenant_id AND x.area_id=a.area_id
               LEFT JOIN sim_events e ON e.tenant_id=a.tenant_id AND e.area_id=a.area_id
               LEFT JOIN tasks t ON t.tenant_id=a.tenant_id AND t.event_id=e.event_id AND t.area_id=a.area_id
               WHERE a.tenant_id=? AND x.user_id=? ORDER BY a.area_id""",
                (actor.tenant_id, actor.user_id),
            )
            items = [
                {**dict(r), "as_of": utc(r["as_of"]), "alarm_time": utc(r["alarm_time"])}
                for r in rows
            ]
            return {
                "workspace": store.workspace,
                "areas": items,
                "meter_count": sum(a["meter_count"] for a in items),
                "alarm_count": sum(a["reported_count"] or 0 for a in items),
            }

    @router.get("/areas/{area_id}")
    def area_snapshot(area_id: ID, actor: Actor = Depends(identity)):
        with store.session() as db:
            authorize(db, actor, "task:read", area_id)
        snap, _, at, req = source.load(actor.tenant_id, area_id)
        return {"snapshot": snap, "as_of": at, "request": req}

    @router.get("/meters/{meter_id}/history")
    def history(meter_id: ID, actor: Actor = Depends(identity)):
        with store.session() as db:
            meter = db.execute(
                "SELECT * FROM sim_meter_directory WHERE tenant_id=? AND meter_id=?",
                (actor.tenant_id, meter_id),
            ).fetchone()
            if not meter:
                raise BusinessError("METER_NOT_FOUND", 404)
            authorize(db, actor, "task:read", meter["area_id"])
            rows = db.execute(
                "SELECT * FROM sim_meter_history WHERE meter_id=? ORDER BY sampled_at", (meter_id,)
            )
            samples = [
                {
                    **dict(r),
                    "sampled_at": utc(r["sampled_at"]),
                    "local_time": r["local_time"].isoformat() + "+08:00",
                }
                for r in rows
            ]
            if len(samples) != 96:
                raise BusinessError("INCOMPLETE_METER_DATA")
            return {"meter": dict(meter), "readings": samples}

    @router.post("/alarms/{event_id}/tasks", status_code=202, response_model=TaskAccepted)
    def start(
        event_id: ID,
        actor: Actor = Depends(identity),
        key: str = Header(
            alias="Idempotency-Key", min_length=16, max_length=128, pattern=r"^[!-~]+$"
        ),
    ):
        with store.session(True) as db:
            row = db.execute(
                "SELECT area_id FROM sim_events WHERE tenant_id=? AND event_id=?",
                (actor.tenant_id, event_id),
            ).fetchone()
            if not row:
                raise BusinessError("ALARM_NOT_FOUND", 404)
            authorize(db, actor, "outage:create", row[0])
            _, _, req = alarm_group(db, actor.tenant_id, row[0])
            if not req or req.event_id != event_id:
                raise BusinessError("ALARM_REQUEST_MISMATCH")
            return submit(db, actor, req, key)

    return router

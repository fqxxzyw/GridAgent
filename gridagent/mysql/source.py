"""只从原始台账、量测与告警构造输入。禁止读取 sim_labels、历史任务或预制工单。"""

from datetime import UTC, timedelta

from pydantic import ValidationError

from ..contracts import Alarm, Device, OutageRequest, Policy, Reading, RiskFlags, Snapshot
from ..db import BusinessError
from ..topology import Forest


def utc(at):
    return at.replace(tzinfo=UTC) if at else None


def flag(value):
    if value not in (None, 0, 1):
        raise BusinessError("INVALID_FLAG", 422)
    return None if value is None else bool(value)


def policy_for(db, tenant):
    row = db.execute(
        "SELECT policy FROM runtime_meta WHERE id=1 AND tenant_id=?", (tenant,)
    ).fetchone()
    if not row:
        raise BusinessError("POLICY_UNAVAILABLE", 503)
    try:
        policy = Policy.model_validate_json(row[0])
    except ValidationError as exc:
        raise BusinessError("INVALID_POLICY_DATA", 422) from exc
    if policy.tenant_id != tenant:
        raise BusinessError("POLICY_SCOPE", 403)
    return policy


def alarm_group(db, tenant, area):
    events = db.execute(
        "SELECT * FROM sim_events WHERE tenant_id=? AND area_id=?", (tenant, area)
    ).fetchall()
    if not events:
        return None, [], None
    if len(events) != 1:
        raise BusinessError("AMBIGUOUS_EVENT")
    event = events[0]
    rows = db.execute(
        """SELECT a.*,m.area_id,c.important_user FROM sim_alarms a
        JOIN sim_meters m ON m.meter_id=a.meter_id JOIN sim_customers c ON m.customer_id=c.customer_id
        WHERE m.area_id=c.area_id AND a.event_id=? ORDER BY a.occurred_at,a.alarm_id""",
        (event["event_id"],),
    ).fetchall()
    if (
        not rows
        or len(rows) != event["reported_count"]
        or rows[0]["occurred_at"] != event["alarm_time"]
    ):
        raise BusinessError("INCOMPLETE_ALARM_GROUP")
    if any(
        r["area_id"] != area
        or r["source"] != "AMI"
        or r["occurred_at"] > min(event["alarm_time"] + timedelta(seconds=60), event["as_of"])
        for r in rows
    ):
        raise BusinessError("ALARM_SCOPE_CONFLICT")
    if (
        event["important_user"] is not None
        and max(r["important_user"] for r in rows) != event["important_user"]
    ):
        raise BusinessError("RISK_CONFLICT")
    try:
        request = OutageRequest(
            event_id=event["event_id"],
            area_id=area,
            meter_ids=[r["meter_id"] for r in rows],
            alarm_type=event["alarm_type"],
            alarm_time=utc(event["alarm_time"]),
        )
    except ValidationError as exc:
        raise BusinessError("INVALID_ALARM_DATA", 422) from exc
    return event, rows, request


def samples(db, area, slot, at):
    meters = []
    readings = []
    rows = db.execute(
        """SELECT m.meter_id, t.sampled_at, r.voltage, r.`current`, r.quality, r.online,
                   o.sampled_at, o.voltage, o.`current`, o.quality, o.online
       FROM sim_meters m JOIN sim_readings r ON r.meter_id=m.meter_id AND r.slot=?
       JOIN sim_nodes n ON n.node_id=m.meter_id AND n.area_id=m.area_id AND n.parent_id=m.box_id AND n.node_type='METER'
       JOIN sim_nodes b ON b.node_id=m.box_id AND b.area_id=m.area_id AND b.parent_id=m.branch_id AND b.node_type='BOX'
       JOIN sim_nodes f ON f.node_id=m.branch_id AND f.parent_id=m.area_id AND f.area_id=m.area_id AND f.node_type='BRANCH'
       JOIN sim_time_slots t ON t.slot=r.slot JOIN sim_observations o ON o.meter_id=m.meter_id
       WHERE m.area_id=? ORDER BY m.meter_id""",
        (slot, area),
    )
    for row in rows:
        meters.append(row[0])
        if utc(row[1]) + timedelta(seconds=12) != at or utc(row[6]) + timedelta(seconds=4) != at:
            raise BusinessError("SAMPLE_TIME_CONFLICT")
        for pos in (1, 6):
            ts, v, i, q, on = row[pos : pos + 5]
            readings.append(
                Reading(
                    meter_id=row[0],
                    sampled_at=utc(ts),
                    voltage=v,
                    current=i,
                    quality=q,
                    online=flag(on),
                )
            )
    return meters, readings


def snapshot_from_db(db, tenant, area):
    info = db.execute(
        "SELECT * FROM sim_areas WHERE tenant_id=? AND area_id=?", (tenant, area)
    ).fetchone()
    if not info:
        raise BusinessError("AREA_NOT_FOUND", 404)
    at = utc(info["as_of"])
    event, rows, request = alarm_group(db, tenant, area)
    if event and utc(event["as_of"]) != at:
        raise BusinessError("SNAPSHOT_TIME_CONFLICT")
    meters, readings = samples(db, area, event["slot"] if event else 40, at)
    if len(meters) != info["meter_count"]:
        raise BusinessError("INCOMPLETE_METER_DATA")
    nodes = {}
    edges = []
    for n in db.execute("SELECT * FROM sim_nodes WHERE area_id=? ORDER BY node_id", (area,)):
        if n["parent_id"]:
            edges.append((n["parent_id"], n["node_id"]))
        if n["assigned_team"] and n["assigned_team"] != info["team_id"]:
            raise BusinessError("TEAM_CONFLICT")
        # 对应生成器的设备快照协议，设备采集落后于研判时点两秒。
        nodes[n["node_id"]] = Device(
            open_closed=n["open_closed"],
            quality="VALID",
            sampled_at=at - timedelta(seconds=2),
            ownership=n["ownership"],
            verified=flag(n["verified"]),
            owner_org=tenant if n["assigned_team"] else None,
            assigned_team=n["assigned_team"],
            version="V001",
            standard_address=n["standard_address"],
            address_id=n["address_id"],
        )
    alarms = []
    flags = RiskFlags(important_user=False, complaint=False, plan_adjustment=False)
    records = set()
    if event:
        records = {
            x[0]
            for x in db.execute(
                "SELECT record_type FROM sim_service_records WHERE event_id=? AND area_id=?",
                (event["event_id"], area),
            )
        }
        flags = RiskFlags(**{k: flag(event[k]) for k in RiskFlags.model_fields})
        if (flags.complaint is not None and flags.complaint != ("COMPLAINT" in records)) or (
            flags.plan_adjustment is not None
            and flags.plan_adjustment != ("PLAN_CHANGE" in records)
        ):
            raise BusinessError("SERVICE_RECORD_CONFLICT")
        extra = db.execute(
            "SELECT * FROM sim_protection_alarms WHERE event_id=? ORDER BY alarm_id",
            (event["event_id"],),
        )
        for r in [*rows, *extra]:
            alarms.append(
                Alarm(
                    alarm_id=r["alarm_id"],
                    type=r["type"],
                    source=r["source"],
                    occurred_at=utc(r["occurred_at"]),
                    cleared_at=utc(dict(r).get("cleared_at")),
                    meter_ids=[r["meter_id"]],
                )
            )
    snap = Snapshot(
        tenant_id=tenant,
        area_id=area,
        topology_version=info["topology_version"],
        root_ids=[area],
        node_refs=list(nodes),
        edge_refs=edges,
        meters=meters,
        readings=readings,
        alarms=alarms,
        devices=nodes,
        risk=flags,
        active_order_nodes=[],
    )
    if "ACTIVE_ORDER" in records:
        snap.active_order_nodes.append(Forest(snap).lca(request.meter_ids))
    return snap, policy_for(db, tenant), at, request


class MySQLSource:
    def __init__(self, store):
        self.store = store

    def policy(self, tenant):
        with self.store.session() as db:
            return policy_for(db, tenant)

    def load(self, tenant, area):
        try:
            with self.store.session() as db:
                return snapshot_from_db(db, tenant, area)
        except ValidationError as exc:
            raise BusinessError("INVALID_SNAPSHOT_DATA", 422) from exc

    def read(self, tenant, area):
        return self.load(tenant, area)[:2]

    def assessment_input(self, tenant, area, req):
        snapshot, policy, at, canonical = self.load(tenant, area)
        if isinstance(req, OutageRequest) and req != canonical:
            raise BusinessError("ALARM_REQUEST_MISMATCH")
        return snapshot, policy, at

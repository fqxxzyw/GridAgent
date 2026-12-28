"""从供电路径分配户表，再按户型和日内负荷生成量测。"""

from dataclasses import dataclass
from datetime import timedelta
from random import Random

from ..contracts import Alarm, Device, Reading, RiskFlags, Snapshot
from .plan import DISTRICTS, TENANT, Incident, team_for, team_id, utc


def partition(n, limit, rng):
    """平衡分组，数量之和严格等于 n。"""
    if not n:
        return []
    groups = (n + limit - 1) // limit
    parts = [n // groups + int(k < n % groups) for k in range(groups)]
    rng.shuffle(parts)
    return parts


def wiring(size, plan, rng):
    """每个列表是一条分支，元素是各表箱的户数。首段的异常范围由情景预先确定。"""
    result = []
    if plan:
        n = plan.count
        if plan.kind == "BASELINE":
            result = [[2, 1]]
        elif n == 1:
            result = [[rng.randint(5, 9), 7, 6, 8]]
        elif plan.kind in {"BRANCH", "CONFLICT"} or n > 10:
            width = n + int(plan.kind == "CONFLICT")
            result = [partition(width, min(9, width - 1), rng)]
        else:
            result = [[n, 6, 8, rng.randint(5, 9)]]
    left = size - sum(map(sum, result))
    for count in partition(left, rng.randint(30, 48), rng):
        result.append(partition(count, rng.randint(7, 12), rng))
    return result


@dataclass(frozen=True)
class Meter:
    meter_id: str
    contract_kw: float
    profile: str
    phase: str
    branch: str
    scale: float


@dataclass
class Area:
    number: int
    size: int
    first: int
    plan: Incident | None
    seed: int

    @property
    def code(self):
        return f"T{self.number:03d}"

    @property
    def team(self):
        return team_id(team_for(self.number))

    @property
    def slot(self):
        return self.plan.slot if self.plan else 40

    @property
    def kind(self):
        return self.plan.kind if self.plan else "NORMAL"

    @property
    def population(self):
        return self.plan.count if self.plan else 0

    @property
    def target(self):
        if not self.plan:
            return None
        if self.plan.count == 1:
            return f"M{self.first:03d}"
        if self.plan.count > 10 or self.kind in ("BRANCH", "BASELINE", "CONFLICT"):
            return self.equipment("F", 1)
        return self.equipment("B", 1)

    def equipment(self, prefix, i):
        return f"{prefix}{i:02d}" if self.number == 1 else f"{self.code}-{prefix}{i:02d}"


def register(db, area, as_of):
    rng = Random(area.seed)
    district = team_for(area.number)
    name = f"模拟县{DISTRICTS[district]}片区{(area.number - 1) % 10 + 1:02d}号台区"
    typ = "乡村" if area.size < 160 else ("城镇" if area.size >= 240 else "商住混合")
    version = f"TOPO-V{area.number:03d}"
    feeder = f"FD{(area.number - 1) // 5 + 1:03d}"
    db.execute(
        "INSERT INTO areas VALUES(?,?,?,?,?,?,?,?,?)",
        (area.code, TENANT, name, feeder, area.team, typ, area.size, version, utc(as_of)),
    )
    records = {}
    edges = []
    meters = []

    def node(uid, parent, category, address):
        selected = uid == area.target
        ownership = "UTILITY"
        if selected and area.kind in {"CUSTOMER", "LEAKAGE", "OVERCURRENT"}:
            ownership = "CUSTOMER"
        elif selected and area.kind == "UNKNOWN_OWNER":
            ownership = "UNKNOWN"
        elif category == "METER" and not selected and rng.random() < 0.14:
            ownership = "CUSTOMER"
        team = area.team if ownership == "UTILITY" else None
        status = "OPEN" if selected and area.kind == "OPEN" else "CLOSED"
        addr_id = f"ADDR-{uid}"
        if selected and area.kind == "NO_ADDRESS":
            address = addr_id = None
        verified = ownership != "UNKNOWN"
        records[uid] = Device(
            open_closed=status,
            quality="VALID",
            sampled_at=as_of - timedelta(seconds=2),
            ownership=ownership,
            verified=verified,
            owner_org=TENANT if team else None,
            assigned_team=team,
            version="V001",
            standard_address=address,
            address_id=addr_id,
        )
        if parent:
            edges.append((parent, uid))
        db.execute(
            "INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uid, area.code, parent, category, ownership, verified, team, addr_id, address, status),
        )

    node(area.code, None, "TRANSFORMER", name + "配电变压器")
    box_no = 0
    for i, boxes in enumerate(wiring(area.size, area.plan, rng), 1):
        branch = area.equipment("F", i)
        prefix = f"{name}第{i}分支"
        node(branch, area.code, "BRANCH", "T001台区F01分支箱" if branch == "F01" else prefix + "箱")
        for width in boxes:
            box_no += 1
            box = area.equipment("B", box_no)
            box_address = f"{prefix}第{box_no}表箱"
            node(box, branch, "BOX", box_address)
            for position in range(1, width + 1):
                idx = len(meters)
                sequence = area.first + idx
                uid = f"M{sequence:03d}"
                cid = f"C{sequence:05d}"
                address = f"{box_address}{position:02d}号用电点"
                node(uid, box, "METER", address)
                important = area.kind == "IMPORTANT" and idx == 0
                if idx >= area.population:
                    important = rng.random() < 0.004
                profile = (
                    "PUBLIC"
                    if important
                    else rng.choices(
                        ["HOME", "SHOP", "WORKSHOP"],
                        weights={"乡村": [90, 5, 5], "商住混合": [68, 25, 7], "城镇": [82, 15, 3]}[
                            typ
                        ],
                    )[0]
                )
                kw = {"HOME": 6, "SHOP": 10, "WORKSHOP": 15, "PUBLIC": 12}[profile]
                phase = "ABC"[(sequence + i) % 3]
                meters.append(Meter(uid, kw, profile, phase, branch, rng.uniform(0.55, 1.15)))
                db.execute(
                    "INSERT INTO customers VALUES(?,?,?,?,?)",
                    (cid, area.code, profile, important, address),
                )
                db.execute(
                    "INSERT INTO meters VALUES(?,?,?,?,?,?,?)",
                    (uid, area.code, cid, box, branch, phase, kw),
                )
    return meters, records, edges, version


def load_fraction(profile, slot):
    hour = slot / 4
    if profile == "HOME":
        return (
            0.038
            + 0.17 * max(0, 1 - abs(hour - 7.5) / 2)
            + 0.27 * max(0, 1 - abs(hour - 19.5) / 4)
            + 0.07 * max(0, 1 - abs(hour - 12) / 2)
        )
    if profile == "SHOP":
        return 0.32 if 8 <= hour < 21 else 0.045
    if profile == "WORKSHOP":
        return 0.48 if 7 <= hour < 17 and not 12 <= hour < 13 else 0.06
    return 0.21 if 6 <= hour < 22 else 0.13


def sampled(area, meter, index, slot, rng, base, branch_drop, second=False):
    """公用电压波动 + 分支压降 + 分相差 + 负荷相关压降 + 表端噪声。"""
    if (
        area.plan
        and index < area.population
        and slot >= area.slot
        and (slot - area.slot) * 15 < area.plan.duration
    ):
        kind = area.kind
        if kind == "COMMUNICATION" or (kind == "MISSING" and index == 0):
            return (None, None, "MISSING", False)
        if kind == "INVALID" and index == 0:
            return (0.0, None, "INVALID", True)
        if kind == "LOW_VOLTAGE":
            return (round(rng.uniform(167, 184), 1), round(rng.uniform(0.2, 2.1), 2), "VALID", True)
        return (0.0, 0.0, "VALID", True)
    power = (
        meter.contract_kw
        * meter.scale
        * load_fraction(meter.profile, slot)
        * rng.uniform(0.83, 1.17)
    )
    voltage = round(
        base - branch_drop + (ord(meter.phase) - 66) * 0.55 - power * 0.25 + rng.uniform(-0.8, 0.8),
        1,
    )
    if area.number == 1 and slot == 40 and index in (3, 4):
        voltage = 220.0 if second else (221.0 if index == 3 else 219.0)
    return (voltage, round(power * 1000 / (voltage * 0.96), 2), "VALID", True)


def telemetry(db, area, meters, tick):
    rng = Random(area.seed + 1)
    # 96 个公共时点。18 至 21 点的晚峰对同台区多个户表共同生效。
    base = [rng.uniform(223.0, 225.0) - 4 * max(0, 1 - abs(s / 4 - 19) / 3) for s in range(96)]
    drops = {branch: rng.uniform(0.4, 3.8) for branch in sorted({m.branch for m in meters})}
    readings = []
    for index, m in enumerate(meters):
        series = [
            sampled(area, m, index, slot, rng, base[slot], drops[m.branch]) for slot in range(96)
        ]
        db.executemany(
            "INSERT INTO readings VALUES(?,?,?,?,?,?)",
            ((m.meter_id, slot, *values) for slot, values in enumerate(series)),
        )
        second = sampled(area, m, index, area.slot, rng, base[area.slot], drops[m.branch], True)
        for offset, values in [(0, series[area.slot]), (8, second)]:
            v, current, quality, online = values
            instant = tick + timedelta(seconds=offset)
            readings.append(
                Reading(
                    meter_id=m.meter_id,
                    voltage=v,
                    current=current,
                    quality=quality,
                    online=online,
                    sampled_at=instant,
                )
            )
            if offset:
                db.execute(
                    "INSERT INTO observations VALUES(?,?,?,?,?,?)",
                    (m.meter_id, utc(instant), *values),
                )
    return readings


def snapshot(db, area, start):
    tick = start + timedelta(minutes=15 * area.slot)
    as_of = tick + timedelta(seconds=12)
    meters, records, edges, version = register(db, area, as_of)
    readings = telemetry(db, area, meters, tick)
    ids = [m.meter_id for m in meters]
    alarms = []
    if area.plan:
        origin = tick - timedelta(seconds=area.plan.lead)
        for index, meter in enumerate(ids[: area.population]):
            # 每户有独立采集报文，保留同一事件中的到达时差。
            at = origin + timedelta(seconds=0 if area.number == 1 else index * 7 % 10)
            alarms.append(
                Alarm(
                    alarm_id=f"A{area.plan.number:03d}-{index + 1:03d}",
                    meter_ids=[meter],
                    type="COMMUNICATION_FAILURE" if area.kind == "COMMUNICATION" else "OUTAGE",
                    source="AMI",
                    occurred_at=at,
                    cleared_at=tick - timedelta(seconds=3) if area.kind == "RESTORED" else None,
                )
            )
        if area.kind in ("LEAKAGE", "OVERCURRENT"):
            alarms.append(
                Alarm(
                    alarm_id=f"PROT-{area.code}",
                    type=area.kind,
                    source="PROTECTION",
                    meter_ids=ids[:1],
                    occurred_at=origin - timedelta(seconds=1),
                )
            )
    priority = {
        r[0]
        for r in db.execute(
            """SELECT m.meter_id FROM customers c JOIN meters m USING(customer_id)
        WHERE m.area_id=? AND c.important_user=1""",
            (area.code,),
        )
    }
    important = bool(priority.intersection(ids[: area.population]))
    return Snapshot(
        tenant_id=TENANT,
        area_id=area.code,
        topology_version=version,
        root_ids=[area.code],
        node_refs=list(records),
        edge_refs=edges,
        meters=ids,
        readings=readings,
        alarms=alarms,
        devices=records,
        risk=RiskFlags(
            important_user=None if area.kind == "UNKNOWN_RISK" else important,
            complaint=area.kind in {"COMPLAINT", "REVIEW_REJECT", "REVIEW_PENDING"},
            plan_adjustment=area.kind == "PLAN",
        ),
        active_order_nodes=[area.target] if area.kind == "EXISTING" else [],
    ), as_of

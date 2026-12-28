"""全业务预设场景工厂（仅用于本地合成演示，全部生成带当前 UTC 时间戳的快照）。"""

from datetime import UTC, datetime, timedelta

from .contracts import OutageRequest, Policy, Snapshot
from .demo import TENANT, fixtures

SCENARIO_META = [
    {
        "id": "normal_auto",
        "title": "正常单分支停电（自动派单）",
        "badge": "闭环基准",
        "description": "M001–M003 连续失压，M004–M005 正常；定位 F01 → TEAM007 → WO001。",
        "expected": "COMPLETED / WO001",
    },
    {
        "id": "high_risk_review",
        "title": "高风险停电（人工审核挂起）",
        "badge": "人审流",
        "description": "important_user 与 complaint 为 True，生成草稿后停在 WAITING_REVIEW。",
        "expected": "WAITING_REVIEW → U002 审批",
    },
    {
        "id": "transient_alarm",
        "title": "瞬时故障告警（不自动派单）",
        "badge": "规则分支",
        "description": "alarm_type=TRANSIENT，验证非持续停电不直接创建派单意图。",
        "expected": "COMPLETED / NO_DISPATCH 或人工观察",
    },
    {
        "id": "voltage_abnormal",
        "title": "低电压异常（非失压）",
        "badge": "量测分支",
        "description": "M001–M003 电压跌落至 178V（低于 200V 但未失压）。",
        "expected": "UNKNOWN / MANUAL_REQUIRED",
    },
    {
        "id": "cross_branch_normal",
        "title": "候选节点混入正常户（反例阻断）",
        "badge": "拓扑反例",
        "description": "上报 M001、M003，但同属 F01 的 M002 正常供电，阻断自动派单。",
        "expected": "MANUAL_REQUIRED（反例拦截）",
    },
    {
        "id": "ownership_unknown",
        "title": "设备产权不明（转人工核查）",
        "badge": "产权边界",
        "description": "F01 ownership=UNKNOWN 且 verified=False，禁止自动派发外部工单。",
        "expected": "MANUAL_REQUIRED / OWNERSHIP_UNVERIFIED",
    },
    {
        "id": "device_open",
        "title": "上游开关断开/状态异常",
        "badge": "台账核验",
        "description": "F01 open_closed=OPEN，触发开关状态校验阻断。",
        "expected": "拦截自动派单",
    },
    {
        "id": "stale_telemetry",
        "title": "量测数据时效过期（>120s）",
        "badge": "时效校验",
        "description": "户表采样时间超过本地 120s 新鲜度阈值，拒用过期快照。",
        "expected": "MANUAL_REQUIRED（证据不足/过期）",
    },
    {
        "id": "missing_risk_flag",
        "title": "风险标记缺值（禁止放行）",
        "badge": "风控兜底",
        "description": "important_user=None，缺值时禁止走自动派单通道。",
        "expected": "MANUAL_REQUIRED / UNKNOWN_RISK",
    },
]


def list_scenarios() -> list[dict]:
    return [dict(item) for item in SCENARIO_META]


def build_scenario(
    scenario_id: str, now: datetime | None = None
) -> tuple[Snapshot, Policy, OutageRequest]:
    now = now or datetime.now(UTC)
    snapshot, policy, req = fixtures(now)

    def ago(seconds: int) -> datetime:
        return now - timedelta(seconds=seconds)

    if scenario_id == "normal_auto":
        return snapshot, policy, req

    if scenario_id == "high_risk_review":
        snapshot.risk.important_user = True
        snapshot.risk.complaint = True
        req.event_id = "EVT-HR-001"
        return snapshot, policy, req

    if scenario_id == "transient_alarm":
        req.event_id = "EVT-TR-001"
        req.alarm_type = "TRANSIENT"
        snapshot.alarms[0].cleared_at = ago(4)
        for r in snapshot.readings:
            if r.meter_id in ("M001", "M002", "M003"):
                r.voltage = 220.0
        return snapshot, policy, req

    if scenario_id == "voltage_abnormal":
        req.event_id = "EVT-VA-001"
        req.alarm_type = "VOLTAGE_ABNORMAL"
        for r in snapshot.readings:
            if r.meter_id in ("M001", "M002", "M003"):
                r.voltage = 178.0
        return snapshot, policy, req

    if scenario_id == "cross_branch_normal":
        req.event_id = "EVT-CB-001"
        req.meter_ids = ["M001", "M003"]
        snapshot.alarms[0].meter_ids = ["M001", "M003"]
        for r in snapshot.readings:
            if r.meter_id == "M002":
                r.voltage = 220.0
        return snapshot, policy, req

    if scenario_id == "ownership_unknown":
        req.event_id = "EVT-OW-001"
        snapshot.devices["F01"].ownership = "UNKNOWN"
        snapshot.devices["F01"].verified = False
        return snapshot, policy, req

    if scenario_id == "device_open":
        req.event_id = "EVT-OP-001"
        snapshot.devices["F01"].open_closed = "OPEN"
        return snapshot, policy, req

    if scenario_id == "stale_telemetry":
        req.event_id = "EVT-ST-001"
        for r in snapshot.readings:
            r.sampled_at -= timedelta(seconds=600)
        return snapshot, policy, req

    if scenario_id == "missing_risk_flag":
        req.event_id = "EVT-MR-001"
        snapshot.risk.important_user = None
        return snapshot, policy, req

    raise KeyError(scenario_id)


def reset_demo_state(store) -> dict:
    """清空运行态业务表并恢复默认演示用户与 normal_auto 场景。"""
    from contextlib import closing

    from .adapters import LocalOrders
    from .db import BusinessError, encode
    from .demo import USERS, seed

    orders = LocalOrders(store.home)
    orders.init()
    with store.session(True) as db:
        if (
            db.execute("SELECT 1 FROM tasks WHERE status='RUNNING'").fetchone()
            or db.execute("SELECT 1 FROM import_batches WHERE status='PARSING'").fetchone()
        ):
            raise BusinessError("SIMULATION_BUSY")
        for table in (
            "order_closures",
            "task_events",
            "dispatch_intents",
            "reviews",
            "drafts",
            "evidence",
            "import_rows",
            "import_batches",
            "idempotency",
            "sources",
            "tasks",
            "outage_events",
            "counters",
        ):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM area_acl")
        db.execute("DELETE FROM users")
        for user, permissions in USERS.items():
            db.execute(
                "INSERT INTO users VALUES(?,?,'ACTIVE',1,?)",
                (TENANT, user, encode(permissions)),
            )
            db.execute("INSERT INTO area_acl VALUES(?,?,?)", (TENANT, user, "T001"))
    with closing(orders.connect()) as odb, odb:
        odb.execute("DELETE FROM orders")
        odb.execute("DELETE FROM counters")
        odb.commit()
    req = seed(store)
    return {"reset": True, "request": req.model_dump(mode="json")}

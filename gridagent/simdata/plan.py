"""先定义事件及其预期，再生成原始记录。预期不依赖被测研判图。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from random import Random

from ..datasets import Expectation

TENANT = "ORG001"
LOCAL = timezone(timedelta(hours=8))
DISTRICTS = ["青岚", "云坪", "柳岸", "松溪", "荷塘", "枫阳", "锦河", "石桥", "新岭", "南湾"]
MULTI = "SUSPECTED_MULTI_USER_OUTAGE"
SINGLE = "SUSPECTED_SINGLE_USER_OUTAGE"
PEAK = [24, 27, 20, 32, 22, 18, 35, 26, 28, 23, 21, 24]
REASONS = {
    "CONFLICT": "NORMAL_DOWNSTREAM",
    "CUSTOMER": "CUSTOMER_SERVICE",
    "LEAKAGE": "CUSTOMER_SERVICE",
    "OVERCURRENT": "CUSTOMER_SERVICE",
    "UNKNOWN_OWNER": "OWNERSHIP_UNVERIFIED",
    "NO_ADDRESS": "INCOMPLETE_ASSET",
    "OPEN": "SWITCH_UNVERIFIED",
    "UNKNOWN_RISK": "UNKNOWN_RISK",
    "EXISTING": "ACTIVE_ORDER",
    "MISSING": "INCOMPLETE_OR_CONFLICTING_READINGS",
    "INVALID": "INCOMPLETE_OR_CONFLICTING_READINGS",
    "LOW_VOLTAGE": "INCOMPLETE_OR_CONFLICTING_READINGS",
}
HIGH = {"IMPORTANT", "COMPLAINT", "PLAN", "REVIEW_PENDING", "REVIEW_REJECT"}
UNRELIABLE = {"MISSING", "INVALID", "LOW_VOLTAGE"}
NO_ORDER = {"RESTORED", "COMMUNICATION"}


def utc(dt):
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def team_for(area_no):
    return (area_no - 1) // 10


def team_id(index):
    return f"TEAM{(index + 6) % 10 + 1:03d}"


@dataclass(frozen=True)
class Incident:
    number: int
    kind: str
    count: int
    slot: int
    lead: int
    duration: int

    @property
    def event_id(self):
        return f"EVT{self.number:03d}"

    def expected(self, node):
        n = self.count
        fault = SINGLE if n == 1 else MULTI
        risk = None
        candidate = None
        reason = REASONS.get(self.kind)
        if self.kind in NO_ORDER:
            fault = "TRANSIENT_INTERRUPTION" if self.kind == "RESTORED" else "COMMUNICATION_FAILURE"
            outcome, reason, n = "COMPLETED", fault, 0
        elif self.kind in UNRELIABLE:
            outcome, fault = "MANUAL_REQUIRED", "UNKNOWN"
            n = 0 if self.kind == "LOW_VOLTAGE" else n - 1
        elif reason:
            outcome = "MANUAL_REQUIRED"
            if self.kind == "UNKNOWN_RISK":
                candidate, risk = node, "UNKNOWN"
        else:
            candidate = node
            risk = "HIGH" if self.kind in HIGH else "LOW"
            outcome = "WAITING_REVIEW" if risk == "HIGH" else "READY"
        return Expectation(
            outcome=outcome,
            reason=reason,
            fault_type=fault,
            affected_count=n,
            suspected_node=candidate,
            risk_level=risk,
        )


def design(seed):
    rng = Random(seed)
    # 每对互补以满足总规模，打散后不按台区编号递增。
    sizes = []
    for _ in range(50):
        delta = rng.randint(8, 104)
        sizes.extend((200 - delta, 200 + delta))
    rng.shuffle(sizes)
    plans = {1: Incident(1, "BASELINE", 3, 40, 0, 48)}
    burst = [
        "BRANCH",
        "BRANCH",
        "PLAN",
        "OPEN",
        "IMPORTANT",
        "BRANCH",
        "BRANCH",
        "COMMUNICATION",
        "COMPLAINT",
        "CONFLICT",
        "UNKNOWN_OWNER",
        "RESTORED",
    ]
    singles = [
        "SINGLE",
        "CUSTOMER",
        "LEAKAGE",
        "OVERCURRENT",
        "IMPORTANT",
        "SINGLE",
        "CUSTOMER",
        "RESTORED",
        "SINGLE",
    ]
    groups = [
        "BOX",
        "MISSING",
        "REVIEW_REJECT",
        "COMPLAINT",
        "UNKNOWN_OWNER",
        "COMMUNICATION",
        "RESTORED",
        "LOW_VOLTAGE",
        "IMPORTANT",
        "PLAN",
        "NO_ADDRESS",
        "CONFLICT",
        "BOX",
        "EXISTING",
        "REVIEW_PENDING",
        "INVALID",
        "BOX",
        "RESTORED",
        "UNKNOWN_RISK",
        "COMMUNICATION",
        "BRANCH",
        "OPEN",
        "MISSING",
        "COMPLAINT",
        "BOX",
        "LOW_VOLTAGE",
        "BRANCH",
        "BOX",
    ]
    # 每个片区选择五个不同台区，另五个整日作为正常对照。
    targets = rng.sample(range(2, 11), 4)
    for group in range(1, 10):
        targets += rng.sample(range(group * 10 + 1, group * 10 + 11), 5)
    # 同一降雨高峰窗口覆盖相邻片区，其余事件分散于不同时间。
    daily = (
        list(zip(burst, PEAK, strict=True))
        + [(kind, 1) for kind in singles]
        + list(zip(groups, [4, 5, 6, 7, 8, 9, 8] * 4, strict=True))
    )
    for i, (area, (kind, count)) in enumerate(zip(targets, daily, strict=True), 2):
        slot = 73 if i <= 13 else rng.choice([k for k in range(9, 88) if k not in (40, 73)])
        lead = rng.randint(17, 52)
        duration = rng.randint(17, 88)
        if kind == "RESTORED":
            duration = 0
        plans[area] = Incident(i, kind, count, slot, lead, duration)
    return sizes, plans


def midnight(day):
    return datetime.combine(day, datetime.min.time(), tzinfo=LOCAL)

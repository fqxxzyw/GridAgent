"""无副作用的业务图。审核、落库和外部调用由 runner 在图外控制。"""

from collections import defaultdict
from datetime import datetime
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .contracts import (
    DiagnosisResult,
    ImportFields,
    OutageRequest,
    Policy,
    RuleCheckResult,
    Snapshot,
    TopologyResult,
    WorkOrderDraft,
)
from .topology import Forest, InvalidTree

MULTI = "SUSPECTED_MULTI_USER_OUTAGE"
SINGLE = "SUSPECTED_SINGLE_USER_OUTAGE"


class State(TypedDict, total=False):
    now: datetime
    request: OutageRequest | ImportFields
    snapshot: Snapshot
    policy: Policy
    evidence_ids: list[str]
    draft_id: str
    version: int
    tree: Forest
    diagnosis: DiagnosisResult
    topology: TopologyResult
    draft: WorkOrderDraft
    rule_check: RuleCheckResult
    reason: str
    outcome: str


def manual(reason):
    return {"outcome": "MANUAL_REQUIRED", "reason": reason}


def fresh(at, now):
    return 0 <= (now - at).total_seconds() <= 120


def meter_state(samples, now):
    if len(samples) < 2:
        return "unknown"
    ordered = sorted(samples, key=lambda x: x.sampled_at)
    a, b = ordered[-2:]
    if len(ordered) > 2 and ordered[-3].sampled_at == a.sampled_at:
        return "unknown"
    if any(
        not x.online or x.quality != "VALID" or x.voltage is None or not fresh(x.sampled_at, now)
        for x in (a, b)
    ):
        return "unknown"
    if (b.sampled_at - a.sampled_at).total_seconds() < 5:
        return "unknown"
    if max(a.voltage, b.voltage) <= 5:
        return "affected"
    # 合成数据的正常观测区间。区间外不得用作正常户反证。
    if all(200 <= x.voltage <= 240 for x in (a, b)):
        return "normal"
    return "unknown"


def prepare(st: State):
    s = st["snapshot"]
    try:
        tree = Forest(s)
        req = st["request"]
        if isinstance(req, ImportFields):
            if not tree.downstream(req.device_id):
                return manual("NO_DOWNSTREAM")
        elif not set(req.meter_ids) <= tree.meters:
            return manual("UNKNOWN_METER")
        if any(r.meter_id not in tree.meters for r in s.readings):
            return manual("READING_SCOPE_CONFLICT")
        if any(not set(a.meter_ids) <= tree.meters for a in s.alarms):
            return manual("ALARM_SCOPE_CONFLICT")
        return {"tree": tree}
    except InvalidTree as exc:
        return manual(str(exc))


def diagnose(st: State):
    req, s, tree, now = st["request"], st["snapshot"], st["tree"], st["now"]
    imported = isinstance(req, ImportFields)
    targets = tree.downstream(req.device_id) if imported else set(req.meter_ids)
    samples = defaultdict(list)
    for r in s.readings:
        samples[r.meter_id].append(r)
    groups = defaultdict(set)
    for m in tree.meters:
        groups[meter_state(samples[m], now)].add(m)
    affected = targets & groups["affected"]
    normal, unknown = groups["normal"], groups["unknown"]
    alarms = defaultdict(set)
    errors = []
    if not imported and req.alarm_time > now:
        errors.append("FUTURE_ALARM")
    if len({a.alarm_id for a in s.alarms}) != len(s.alarms):
        errors.append("DUPLICATE_ALARM_ID")
    for a in s.alarms:
        overlap = set(a.meter_ids) & targets
        if not overlap:
            continue
        if a.occurred_at > now or (a.cleared_at and not a.occurred_at <= a.cleared_at <= now):
            errors.append("ALARM_TIME_CONFLICT")
            continue
        if a.cleared_at:
            if a.type == "OUTAGE" and fresh(a.cleared_at, now):
                alarms["RECOVERY"].update(overlap)
            continue
        if a.type == "OUTAGE":
            if not imported and abs((req.alarm_time - a.occurred_at).total_seconds()) > 60:
                continue
            for meter in overlap & affected:
                last = max(r.sampled_at for r in samples[meter])
                if last < a.occurred_at:
                    errors.append("READINGS_BEFORE_ALARM")
        elif not fresh(a.occurred_at, now):
            continue
        alarms[a.type].update(overlap)
    fault = "UNKNOWN"
    if (
        alarms["COMMUNICATION_FAILURE"] >= targets
        and targets <= unknown
        and not alarms["OUTAGE"]
        and not alarms["RECOVERY"]
        and not any(
            r.online and r.quality == "VALID" and r.voltage is not None and fresh(r.sampled_at, now)
            for m in targets
            for r in samples[m]
        )
    ):
        fault = "COMMUNICATION_FAILURE"
    elif targets <= normal and alarms["RECOVERY"] >= targets and not alarms["OUTAGE"]:
        fault = "TRANSIENT_INTERRUPTION"
    elif affected != targets or not affected:
        errors.append("INCOMPLETE_OR_CONFLICTING_READINGS")
    elif not affected <= alarms["OUTAGE"] or alarms["RECOVERY"] or alarms["COMMUNICATION_FAILURE"]:
        errors.append("ALARM_MISMATCH")
    elif len(affected) == 1:
        m = next(iter(affected))
        if not normal & tree.downstream(tree.parent[m]):
            errors.append("NO_NORMAL_NEIGHBOR")
        else:
            fault = SINGLE
    else:
        fault = MULTI
    if errors:
        fault = "UNKNOWN"
    d = DiagnosisResult(
        fault_type=fault,
        affected_meters=sorted(affected),
        normal_meters=sorted(normal),
        unknown_meters=sorted(unknown),
        evidence_ids=st["evidence_ids"][:2],
        evidence_sufficient=not errors,
        uncertainty_reasons=sorted(set(errors)),
        protection_tags=[t for t in ("OVERCURRENT", "LEAKAGE") if alarms[t] & affected],
    )
    result = {"diagnosis": d}
    if errors:
        result.update(manual(errors[0]))
    elif fault in {"COMMUNICATION_FAILURE", "TRANSIENT_INTERRUPTION"}:
        result.update(outcome="COMPLETED", reason=fault)
    elif imported and req.fault_type not in (fault, "OUTAGE"):
        result.update(manual("IMPORTED_FAULT_CONFLICT"))
    return result


def locate(st: State):
    tree, s, d, req = st["tree"], st["snapshot"], st["diagnosis"], st["request"]
    try:
        node = tree.lca(d.affected_meters)
    except InvalidTree as exc:
        return manual(str(exc))
    downstream = tree.downstream(node)
    device = s.devices.get(node)
    reasons = []
    if isinstance(req, ImportFields) and req.device_id != node:
        reasons.append("IMPORTED_DEVICE_MISMATCH")
    if downstream & set(d.normal_meters):
        reasons.append("NORMAL_DOWNSTREAM")
    if downstream != set(d.affected_meters):
        reasons.append("INCOMPLETE_DOWNSTREAM")
    if (
        not device
        or device.quality != "VALID"
        or device.open_closed != "CLOSED"
        or not fresh(device.sampled_at, st["now"])
    ):
        reasons.append("SWITCH_UNVERIFIED")
    if not device or not device.verified or device.ownership == "UNKNOWN":
        reasons.append("OWNERSHIP_UNVERIFIED")
    elif device.ownership == "CUSTOMER":
        reasons.append("CUSTOMER_SERVICE")
    elif not (
        device.owner_org == s.tenant_id
        and device.assigned_team
        and device.standard_address
        and device.address_id
    ):
        reasons.append("INCOMPLETE_ASSET")
    if node in s.active_order_nodes:
        reasons.append("ACTIVE_ORDER")
    top = TopologyResult(
        common_ancestor=node,
        suspected_node=None if reasons else node,
        topology_version=s.topology_version,
        ownership=device.ownership if device else "UNKNOWN",
        ownership_verified=bool(device and device.verified),
        standard_address=device.standard_address if device else None,
        assigned_team=device.assigned_team if device else None,
        evidence_ids=st["evidence_ids"],
        uncertainty_reasons=reasons,
    )
    result = {"topology": top}
    if reasons:
        result.update(manual(reasons[0]))
    return result


def risk_level(s, imported):
    flags = s.risk.model_dump().values()
    if None in flags:
        return "UNKNOWN"
    return "HIGH" if imported or any(flags) else "LOW"


def compose(st: State):
    req, s, d, top = st["request"], st["snapshot"], st["diagnosis"], st["topology"]
    imported = isinstance(req, ImportFields)
    n = len(d.affected_meters)
    description = (
        req.description
        if imported
        else f"疑似停电，已确认失压量测 {n} 户。请核查候选设备 {top.suspected_node}，故障原因待现场确认。"
    )
    return {
        "draft": WorkOrderDraft(
            draft_id=st["draft_id"],
            version=st["version"],
            event_id=req.external_ref if imported else req.event_id,
            area_id=req.area_id,
            fault_type=d.fault_type,
            suspected_node=top.suspected_node,
            ownership=top.ownership,
            address=top.standard_address,
            affected_count=n,
            assigned_team=top.assigned_team,
            risk_level=risk_level(s, imported),
            description=description,
            evidence_ids=st["evidence_ids"],
        )
    }


def validate(st: State):
    draft, policy, top = st["draft"], st["policy"], st["topology"]
    refs = (
        [f"{c.doc_id}/{c.clause_id}" for c in policy.clauses if c.scope == "DISPATCH"]
        if policy.active(st["now"])
        else []
    )
    errors = []
    if not refs:
        errors.append("NO_ACTIVE_POLICY")
    if draft.risk_level == "UNKNOWN":
        errors.append("UNKNOWN_RISK")
    if (
        draft != compose(st)["draft"]
        or draft.ownership != "UTILITY"
        or not top.ownership_verified
        or top.uncertainty_reasons
        or not st["diagnosis"].evidence_sufficient
    ):
        errors.append("FACT_CONFLICT")
    high = draft.risk_level == "HIGH"
    flags = [k for k, v in st["snapshot"].risk.model_dump().items() if v]
    if isinstance(st["request"], ImportFields):
        flags.append("IMPORT")
    check = RuleCheckResult(
        decision="MANUAL" if errors else "PASS",
        violations=errors,
        requires_review=high,
        review_reason=",".join(flags) if high else None,
        rule_references=refs,
        checked_version=draft.version,
        policy_version=policy.policy_version,
    )
    result = {"rule_check": check, "outcome": "WAITING_REVIEW" if high else "READY"}
    if errors:
        result.update(manual(errors[0]))
    return result


def build_graph():
    builder = StateGraph(State)
    steps = [prepare, diagnose, locate, compose, validate]
    for fn in steps:
        builder.add_node(fn)
    builder.add_edge(START, "prepare")
    for fn, nxt in zip(steps[:-1], steps[1:], strict=True):
        builder.add_conditional_edges(
            fn.__name__,
            lambda state: "stop" if state.get("outcome") else "next",
            {"stop": END, "next": nxt.__name__},
        )
    builder.add_edge("validate", END)
    return builder.compile()


GRAPH = build_graph()

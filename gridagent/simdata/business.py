"""组装告警、研判证据、审核和回执。仅模拟业务状态，不启动 API 或执行派单。"""

from datetime import timedelta
from random import Random

from langsmith import tracing_context

from ..access import Actor
from ..assessment import GRAPH
from ..contracts import OutageRequest
from ..datasets import VERSION, Case, Expectation
from ..db import digest, encode
from ..qa import answer
from .plan import DISTRICTS, TENANT, team_for, team_id, utc


def organization(db, start):
    for idx, name in enumerate(DISTRICTS):
        code = team_id(idx)
        db.execute("INSERT INTO teams VALUES(?,?,?,?)", (code, TENANT, name, name + "抢修班"))
        for sub in range(2):
            db.execute(
                "INSERT INTO feeders VALUES(?,?,?)",
                (f"FD{idx * 2 + sub + 1:03d}", code, f"{name}{sub + 1}线"),
            )
        for offset, role in enumerate(("DISPATCHER", "REVIEWER", "SERVICE"), 1):
            db.execute("INSERT INTO staff VALUES(?,?,?)", (f"U{idx * 3 + offset:03d}", code, role))
    for slot in range(96):
        at = start + timedelta(minutes=slot * 15)
        db.execute("INSERT INTO time_slots VALUES(?,?,?)", (slot, utc(at), at.isoformat()))


def qa_samples(db, start, source, seed):
    """用已落盘的本地条款回答合成问题。与故障研判分流。"""
    rng = Random(seed)
    questions = [
        "产权不清怎么办",
        "表后由谁负责",
        "风险工单由谁审核",
        "高风险需要复核吗",
        "导入的工单能直接派发吗",
        "怎样确认设备产权",
        "涉及重要用户是否需要审核",
        "帮我派单",
        "查询工单",
        "如何修改个人头像",
    ]
    for index in range(300):
        actor = Actor(TENANT, f"U{index % 30 + 1:03d}", 1)
        at = start + timedelta(seconds=rng.randrange(7 * 3600, 22 * 3600))
        query = rng.choice(questions)
        response = answer(source, actor, query, as_of=at)
        db.execute(
            "INSERT INTO qa_requests VALUES(?,?,?,?,?,?,?)",
            (
                f"QA{index + 1:03d}",
                actor.user_id,
                utc(at),
                query,
                response["status"],
                response["answer"],
                encode(response["references"]),
            ),
        )


def record_event(db, area, s, as_of, policy, root):
    plan = area.plan
    if not plan:
        db.execute(
            "INSERT INTO labels VALUES(?,NULL,'NORMAL','NO_EVENT',NULL,NULL,NULL,0,NULL)",
            (area.code,),
        )
        return
    event = plan.event_id
    reports = [a for a in s.alarms if a.source == "AMI"]
    # 只按同台区、同一预置事件和 60 秒窗聚合，不能把同一峰值窗口的不同台区拼成一次事故。
    first = min(a.occurred_at for a in reports)
    if any((a.occurred_at - first).total_seconds() > 60 for a in reports):
        raise ValueError(f"{event} 告警关联超窗")
    alarm_type = {"RESTORED": "TRANSIENT", "LOW_VOLTAGE": "VOLTAGE_ABNORMAL"}.get(
        area.kind, "OUTAGE"
    )
    request = OutageRequest(
        event_id=event,
        area_id=area.code,
        meter_ids=[a.meter_ids[0] for a in reports],
        alarm_type=alarm_type,
        alarm_time=first,
    )
    expected = plan.expected(area.target)
    case = Case(
        schema_version=VERSION,
        case_id=event,
        request=request,
        snapshot=s,
        policy=policy,
        as_of=as_of,
        expected=expected,
    )
    path = f"cases/{event}.json"
    (root / path).write_text(case.model_dump_json(), encoding="utf8")
    end = reports[0].cleared_at or as_of - timedelta(seconds=12) + timedelta(minutes=plan.duration)
    complaint = f"CMP-{event}" if s.risk.complaint else None
    adjustment = f"PLAN-{event}" if s.risk.plan_adjustment else None
    db.execute(
        "INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            event,
            TENANT,
            area.code,
            alarm_type,
            utc(first),
            utc(as_of),
            plan.slot,
            area.kind,
            utc(end),
            len(reports),
            s.risk.important_user,
            s.risk.complaint,
            s.risk.plan_adjustment,
            complaint,
            adjustment,
            path,
        ),
    )
    for ref, typ, when in (
        (complaint, "COMPLAINT", first + timedelta(seconds=7)),
        (adjustment, "PLAN_CHANGE", first - timedelta(hours=1)),
        (
            f"EXISTING-{event}" if s.active_order_nodes else None,
            "ACTIVE_ORDER",
            first - timedelta(minutes=15),
        ),
    ):
        if ref:
            db.execute(
                "INSERT INTO service_records VALUES(?,?,?,?,?)",
                (ref, event, area.code, typ, utc(when)),
            )
    for alarm in s.alarms:
        if alarm.source == "AMI":
            db.execute(
                "INSERT INTO alarms VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"SRC-{alarm.alarm_id}",
                    event,
                    alarm.alarm_id,
                    alarm.meter_ids[0],
                    alarm.source,
                    alarm.type,
                    utc(alarm.occurred_at),
                    utc(alarm.cleared_at) if alarm.cleared_at else None,
                ),
            )
        else:
            db.execute(
                "INSERT INTO protection_alarms VALUES(?,?,?,?,?,?)",
                (
                    alarm.alarm_id,
                    event,
                    alarm.meter_ids[0],
                    alarm.type,
                    utc(alarm.occurred_at),
                    alarm.source,
                ),
            )
    db.execute(
        "INSERT INTO labels VALUES(?,?,?,?,?,?,?,?,?)",
        (
            area.code,
            event,
            area.kind,
            expected.outcome,
            expected.reason,
            expected.fault_type,
            expected.suspected_node,
            expected.affected_count,
            expected.risk_level,
        ),
    )
    process_task(db, area, case)


def process_task(db, area, case):
    n = area.plan.number
    uid = team_for(area.number) * 3 + 1
    task = f"TASK{n:03d}"
    refs = [f"E{4 * (n - 1) + i:03d}" for i in range(1, 5)]
    with tracing_context(enabled=False):
        state = GRAPH.invoke(
            {
                "request": case.request,
                "now": case.as_of,
                "snapshot": case.snapshot,
                "policy": case.policy,
                "evidence_ids": refs,
                "draft_id": f"DRAFT{n:03d}",
                "version": 1,
            },
            {"recursion_limit": 40},
        )
    diag = state["diagnosis"]
    top = state.get("topology")
    draft = state.get("draft")
    check = state.get("rule_check")
    candidate = top.suspected_node if top else None
    actual = Expectation(
        outcome=state["outcome"],
        reason=state.get("reason"),
        fault_type=diag.fault_type,
        affected_count=len(diag.affected_meters),
        suspected_node=candidate,
        risk_level=draft.risk_level if draft else None,
    )
    if case.expected != actual:
        raise ValueError(f"{task} 标签和研判不一致 {case.expected} / {actual}")
    review = None
    if actual.outcome == "WAITING_REVIEW" and area.kind != "REVIEW_PENDING":
        review = "REJECT" if area.kind == "REVIEW_REJECT" else "APPROVE"
    dispatched = actual.outcome == "READY" or review == "APPROVE"
    status = "COMPLETED" if dispatched else ("REJECTED" if review == "REJECT" else actual.outcome)
    db.execute(
        "INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            task,
            case.case_id,
            f"U{uid:03d}",
            1,
            utc(case.as_of),
            diag.fault_type,
            actual.affected_count,
            top.common_ancestor if top else None,
            candidate,
            actual.outcome,
            status,
            actual.reason,
            encode(diag.protection_tags),
        ),
    )
    for ref, (source, pointer) in zip(
        refs,
        [
            ("meter", "/snapshot/readings"),
            ("alarm", "/snapshot/alarms"),
            ("topology", "/snapshot"),
            ("policy", "/policy"),
        ],
        strict=True,
    ):
        db.execute("INSERT INTO evidence VALUES(?,?,?,?)", (ref, task, source, pointer))
    if draft:
        db.execute(
            "INSERT INTO drafts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                draft.draft_id,
                task,
                draft.version,
                draft.suspected_node,
                draft.assigned_team,
                draft.address,
                draft.risk_level,
                draft.affected_count,
                draft.description,
                check.decision,
                encode(check.rule_references),
                check.review_reason,
            ),
        )
    at = case.as_of + timedelta(seconds=5)
    if review:
        at += timedelta(seconds=26 + n % 44)
        db.execute(
            "INSERT INTO reviews VALUES(?,?,?,?,?)",
            (draft.draft_id, draft.version, f"U{uid + 1:03d}", review, utc(at)),
        )
    if dispatched:
        if (
            not draft
            or check.decision != "PASS"
            or (draft.risk_level == "HIGH" and review != "APPROVE")
        ):
            raise ValueError("禁止生成未通过准入的回执")
        scope = f"{area.code}:{candidate}"
        key = digest([TENANT, case.case_id, scope])
        db.execute(
            "INSERT INTO orders VALUES(?,?,?,?,?,?,?,?)",
            (
                f"WO{n:03d}",
                draft.draft_id,
                case.case_id,
                draft.assigned_team,
                candidate,
                key,
                utc(at + timedelta(seconds=1)),
                utc(at + timedelta(seconds=2)),
            ),
        )

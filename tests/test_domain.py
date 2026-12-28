import random
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from gridagent.assessment import GRAPH, meter_state, validate
from gridagent.contracts import OutageRequest
from gridagent.demo import fixtures
from gridagent.topology import Forest, InvalidTree


@pytest.fixture
def case():
    now = datetime.now(UTC)
    snapshot, policy, request = fixtures(now)
    return dict(
        now=now,
        snapshot=snapshot,
        policy=policy,
        request=request,
        version=1,
        evidence_ids=["E001", "E002", "E003", "E004"],
        draft_id="DRAFT001",
    )


def test_exact(case):
    state = GRAPH.invoke(case)
    assert state["outcome"] == "READY"
    assert state["diagnosis"].normal_meters == ["M004", "M005"]
    assert state["topology"].common_ancestor == "F01"
    assert state["draft"].assigned_team == "TEAM007"
    state["draft"].assigned_team = "TEAM999"
    assert validate(state)["outcome"] == "MANUAL_REQUIRED"


@pytest.mark.parametrize(
    "change",
    [
        {"meter_ids": []},
        {"meter_ids": ["M001", "M001"]},
        {"meter_ids": ["M"] * 501},
        {"tenant_id": "T002"},
        {"alarm_time": "2026-12-18T10:00:00"},
        {"event_id": "../unsafe"},
    ],
)
def test_contract(case, change):
    with pytest.raises(ValidationError):
        OutageRequest.model_validate({**case["request"].model_dump(), **change})


@pytest.mark.parametrize(
    "attr,value", [("online", False), ("quality", "INVALID"), ("voltage", None)]
)
def test_invalid_sample(case, attr, value):
    samples = case["snapshot"].readings[:2]
    setattr(samples[-1], attr, value)
    assert meter_state(samples, case["now"]) == "unknown"


def test_time_and_voltage_boundaries(case):
    samples = case["snapshot"].readings[:2]
    now = case["now"]
    for x in samples:
        x.voltage = 5
    samples[0].sampled_at = now - timedelta(seconds=5)
    samples[1].sampled_at = now
    assert meter_state(samples, now) == "affected"
    for offset in [1, -1, -121]:
        samples[1].sampled_at = now + timedelta(seconds=offset)
        assert meter_state(samples, now) == "unknown"


@pytest.mark.parametrize("ownership", ["CUSTOMER", "UNKNOWN"])
def test_no_utility_order(case, ownership):
    case["snapshot"].devices["F01"].ownership = ownership
    state = GRAPH.invoke(case)
    assert "draft" not in state and state["outcome"] == "MANUAL_REQUIRED"


@pytest.mark.parametrize(
    "issue,reason",
    [
        ("risk", "UNKNOWN_RISK"),
        ("policy", "NO_ACTIVE_POLICY"),
        ("normal", "NORMAL_DOWNSTREAM"),
        ("switch", "SWITCH_UNVERIFIED"),
        ("address", "INCOMPLETE_ASSET"),
        ("active", "ACTIVE_ORDER"),
    ],
)
def test_gate_failures(case, issue, reason):
    s = case["snapshot"]
    if issue == "risk":
        s.risk.complaint = None
    elif issue == "policy":
        case["policy"].effective_to = case["now"]
    elif issue == "normal":
        s.edge_refs.remove(("F02", "B03"))
        s.edge_refs.append(("F01", "B03"))
    elif issue == "switch":
        s.devices["F01"].open_closed = "OPEN"
    elif issue == "address":
        s.devices["F01"].standard_address = None
    else:
        s.active_order_nodes.append("F01")
    state = GRAPH.invoke(case)
    assert state["reason"] == reason and state["outcome"] == "MANUAL_REQUIRED"


def test_single_requires_neighbor(case):
    s = case["snapshot"]
    case["request"].meter_ids = ["M001"]
    s.alarms[0].meter_ids = ["M001"]
    assert GRAPH.invoke(case)["reason"] == "NO_NORMAL_NEIGHBOR"
    for sample in s.readings[2:4]:
        sample.voltage = 220
    s.devices["M001"] = s.devices["F01"].model_copy(update={"ownership": "CUSTOMER"})
    state = GRAPH.invoke(case)
    assert state["diagnosis"].fault_type == "SUSPECTED_SINGLE_USER_OUTAGE"
    assert state["reason"] == "CUSTOMER_SERVICE"


@pytest.mark.parametrize("fault", ["COMMUNICATION_FAILURE", "TRANSIENT_INTERRUPTION"])
def test_no_dispatch_completion(case, fault):
    s = case["snapshot"]
    if fault == "COMMUNICATION_FAILURE":
        s.readings = s.readings[6:]
        s.alarms[0].type = fault
    else:
        for r in s.readings[:6]:
            r.voltage = 220
        s.alarms[0].cleared_at = case["now"] - timedelta(seconds=11)
    state = GRAPH.invoke(case)
    assert state["outcome"] == "COMPLETED" and state["reason"] == fault and "draft" not in state


@pytest.mark.parametrize(
    "edges", [[("F01", "B01")], [("F02", "B01")], [("B01", "T001")], [("X", "F01")]]
)
def test_bad_graph(case, edges):
    case["snapshot"].edge_refs += edges
    with pytest.raises(InvalidTree):
        Forest(case["snapshot"])


def test_cycle_orphan_and_cross_root(case):
    s = case["snapshot"]
    s.edge_refs.remove(("T001", "F02"))
    s.edge_refs.append(("B03", "F02"))
    with pytest.raises(InvalidTree, match="CYCLE"):
        Forest(s)
    s.edge_refs.pop()
    with pytest.raises(InvalidTree, match="ORPHAN"):
        Forest(s)
    s.root_ids.append("F02")
    with pytest.raises(InvalidTree, match="CROSS_ROOT"):
        Forest(s).lca(["M001", "M004"])


def test_depth_limit_and_random_lca(case):
    s = case["snapshot"]
    nodes = [str(i) for i in range(66)]
    s.root_ids = ["0"]
    for n in (64, 65):
        s.node_refs = nodes[: n + 1]
        s.edge_refs = [(str(i - 1), str(i)) for i in range(1, n + 1)]
        s.meters = [str(n)]
        if n == 64:
            assert Forest(s).lca(["64", "63"]) == "63"
        else:
            with pytest.raises(InvalidTree, match="DEPTH"):
                Forest(s)
    rng = random.Random(123)
    for _ in range(50):
        s.edge_refs = [(str(rng.randrange(i)), str(i)) for i in range(1, 66)]
        tree = Forest(s)
        group = rng.sample(nodes, 5)
        common = set(nodes)
        for x in group:
            path = {x}
            while x != "0":
                x = tree.parent[x]
                path.add(x)
            common &= path
        assert tree.lca(group) == max(common, key=tree.depth.get)

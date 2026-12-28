"""UI 与全业务模拟控制台、DeepSeek 适配层（未配 Key 回退）测试。"""

import pytest
from fastapi.testclient import TestClient

from gridagent.api import create_app


@pytest.fixture
def client(store):
    with TestClient(
        create_app(store, simulation=True), headers={"X-GridAgent-Simulation": "1"}
    ) as c:
        yield c


def test_ui_home_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "GridAgent" in r.text
    assert client.get("/ui").status_code == 200


def test_bootstrap_and_default_llm_status(client):
    boot = client.get("/api/sim/bootstrap")
    assert boot.status_code == 200
    data = boot.json()
    assert len(data["scenarios"]) == 9
    assert {u["user_id"] for u in data["users"]} >= {"U001", "U002", "INGEST"}
    llm = data["llm"]
    assert llm["provider"] == "deepseek"
    assert llm["configured"] is False
    assert llm["mode"] == "fallback_deterministic"
    assert llm["local_backend"] == "reserved_commented_out"
    assert "api_key" not in llm


@pytest.mark.parametrize(
    "scenario_id",
    [
        "normal_auto",
        "high_risk_review",
        "transient_alarm",
        "voltage_abnormal",
        "cross_branch_normal",
        "ownership_unknown",
        "device_open",
        "stale_telemetry",
        "missing_risk_flag",
    ],
)
def test_all_scenarios_apply_cleanly(client, scenario_id):
    r = client.post(f"/api/sim/scenarios/{scenario_id}/apply")
    assert r.status_code == 200
    assert r.json()["scenario_id"] == scenario_id
    snap = client.get("/api/sim/snapshot")
    assert snap.status_code == 200


def test_end_to_end_sim_flow_and_summary(client):
    client.post("/api/sim/scenarios/normal_auto/apply")
    tok = client.post("/api/sim/token", json={"user_id": "U001"}).json()["token"]
    req = client.get("/api/sim/bootstrap").json()["default_request"]
    sub = client.post(
        "/api/v1/outage/tasks",
        headers={"Authorization": f"Bearer {tok}", "Idempotency-Key": "sim-ui-e2e-key-0001"},
        json=req,
    )
    assert sub.status_code == 202
    task_id = sub.json()["task_id"]

    step = client.post("/api/sim/worker/step", json={"fault_mode": "none", "max_steps": 1})
    assert step.status_code == 200
    assert step.json()["tasks_processed"] == 1

    ov = client.get("/api/sim/overview").json()
    assert ov["counts"]["completed"] == 1
    assert ov["counts"]["confirmed_orders"] == 1

    summary = client.post(f"/api/sim/tasks/{task_id}/summary")
    assert summary.status_code == 200
    sdata = summary.json()
    assert sdata["llm_used"] is False
    assert sdata["llm_reason"] == "API_KEY_EMPTY"
    assert task_id in sdata["summary"]


def test_fault_injection_reconciles_via_sim_api(client):
    client.post("/api/sim/scenarios/normal_auto/apply")
    tok = client.post("/api/sim/token", json={"user_id": "U001"}).json()["token"]
    req = client.get("/api/sim/bootstrap").json()["default_request"]
    client.post(
        "/api/v1/outage/tasks",
        headers={"Authorization": f"Bearer {tok}", "Idempotency-Key": "sim-ui-fault-key-01"},
        json=req,
    )
    client.post("/api/sim/worker/step", json={"fault_mode": "timeout_after_commit", "max_steps": 1})
    assert client.get("/api/sim/overview").json()["counts"]["dispatch_unknown"] == 1

    client.post("/api/sim/worker/fast-forward")
    client.post("/api/sim/worker/step", json={"fault_mode": "none", "max_steps": 2})
    ov = client.get("/api/sim/overview").json()
    assert ov["counts"]["completed"] == 1
    assert ov["counts"]["confirmed_orders"] == 1


def test_llm_config_never_echoes_secret_and_user_toggle(client):
    res = client.post(
        "/api/sim/llm/config",
        json={"api_key": "sk-test-secret-do-not-echo", "model": "deepseek-chat"},
    )
    assert res.status_code == 200
    assert res.json()["configured"] is True
    assert "sk-test-secret" not in res.text

    cleared = client.post("/api/sim/llm/config", json={"api_key": ""})
    assert cleared.json()["configured"] is False

    t1 = client.post("/api/sim/users/U001/toggle").json()
    assert t1["status"] == "REVOKED" and t1["auth_version"] == 2
    t2 = client.post("/api/sim/users/U001/toggle").json()
    assert t2["status"] == "ACTIVE" and t2["auth_version"] == 3

    reset = client.post("/api/sim/reset")
    assert reset.status_code == 200
    assert client.get("/api/sim/overview").json()["counts"]["total_tasks"] == 0

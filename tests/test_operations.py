import time
from datetime import UTC, datetime, timedelta
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from gridagent.access import Actor
from gridagent.adapters import FileSource, LocalOrders, Receipt
from gridagent.api import create_app
from gridagent.db import BusinessError
from gridagent.demo import fixtures, token, write_json
from gridagent.imports import COLUMNS, enqueue, process_batch, report
from gridagent.llm import LLMClient, LLMConfig
from gridagent.runner import Runner
from gridagent.scenarios import build_scenario
from gridagent.service import submit

ACTOR = Actor("ORG001", "U001", 1)
CLOSE = "/api/v1/orders/WO001/close"


def make_task(store):
    req = fixtures()[2]
    with store.session(True) as db:
        return submit(db, ACTOR, req, "outage-EVT001-request-01")


def headers(store):
    return {"Authorization": "Bearer " + token(store, "U002")}


def test_order_closure_new_incident_and_replay(store, client):
    make_task(store)
    Runner(store).once()
    assert client.post(CLOSE).status_code == 403
    auth = headers(store)
    assert client.post(CLOSE, headers=auth).json()["code"] == "ALARM_STILL_ACTIVE"
    snap, _ = FileSource(store.home).read("ORG001", "T001")
    now = datetime.now(UTC)
    # 把已完成的模拟派发置于恢复时刻之前，不修改系统时钟。
    with store.session(True) as db:
        db.execute("UPDATE dispatch_intents SET sent_at=?", (time.time() - 15,))
    snap.alarms[0].cleared_at = now - timedelta(seconds=11)
    path = store.home / "ORG001" / "T001.json"
    write_json(path, snap)
    assert client.post(CLOSE, headers=auth).json()["code"] == "RECOVERY_READINGS_INCOMPLETE"
    for r in snap.readings:
        r.voltage = 220
        r.sampled_at = now - timedelta(
            seconds=10 if r.sampled_at < snap.devices["F01"].sampled_at else 1
        )
    write_json(path, snap)
    response = client.post(CLOSE, headers=auth)
    assert response.status_code == 200, response.text
    assert client.post(CLOSE, headers=auth).json() == response.json()
    assert client.get("/api/v1/orders/WO001").json()["closed_at"]
    with store.session(True) as db:
        assert db.execute("SELECT count(*) FROM order_closures").fetchone()[0] == 1
        db.execute(
            "UPDATE order_closures SET closed_at=?,recovered_at=?",
            (time.time() - 30, time.time() - 31),
        )
    snap, _, req = fixtures()
    req.event_id = "EVT002"
    write_json(path, snap)
    with store.session(True) as db:
        submit(db, ACTOR, req, "outage-EVT002-request-01")
    Runner(store).once()
    assert client.get("/api/v1/orders/WO002").json()["event_id"] == "EVT002"


def test_manual_reconciliation_only_queries(store, client):
    class Delayed(LocalOrders):
        def submit(self, key, draft):
            super().submit(key, draft)
            return Receipt("UNKNOWN")

        def query(self, key):
            return Receipt("UNKNOWN")

    make_task(store)
    runner = Runner(store, orders=Delayed(store.home))
    runner.once()
    url = "/api/v1/tasks/TASK001/reconcile"
    auth = headers(store)
    assert client.post(url, headers=auth).status_code == 409
    for _ in range(3):
        with store.session(True) as db:
            db.execute("UPDATE tasks SET due=0")
            db.execute("UPDATE dispatch_intents SET sent_at=0")
        runner.once()
    assert client.post(url).status_code == 403
    for _ in range(2):
        assert client.post(url, headers=auth).json()["external_order_id"] == "WO001"
    with store.session() as db:
        assert (
            db.execute("SELECT count(*) FROM task_events WHERE event_type='SENDING'").fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM task_events WHERE event_type='MANUAL_RECONCILIATION'"
            ).fetchone()[0]
            == 1
        )


def test_batch_backpressure_preserves_rows(store):
    buf = BytesIO()
    book = Workbook()
    book.active.append(COLUMNS)
    for n in range(201):
        book.active.append([f"IMP{n}", "T001", "F01", "OUTAGE", "示例"])
    book.save(buf)
    book.close()
    with store.session(True) as db:
        enqueue(db, ACTOR, "input.xlsx", buf.getvalue())
    assert process_batch(store)
    with store.session(True) as db:
        result = report(db, ACTOR, "BATCH001")
        assert result["status"] == "PAUSED" and len(result["rows"]) == 200
        db.execute("UPDATE import_batches SET lease_until=0")
    Runner(store).once()
    assert process_batch(store)
    with store.session() as db:
        data = report(db, ACTOR, "BATCH001")
        assert data["status"] == "PARSED"
        assert len({r["task_id"] for r in data["rows"]}) == 201
        assert not any(r["error"] for r in data["rows"])
        assert db.execute("SELECT content FROM import_batches").fetchone()[0] is None


def test_simulation_is_opt_in(store, client):
    assert client.get("/api/sim/overview").status_code == 404
    assert client.post("/api/sim/reset").status_code == 404
    with TestClient(create_app(store, simulation=True)) as sim:
        assert sim.post("/api/sim/reset").status_code == 403
        assert sim.get("/api/sim/overview", headers={"Host": "example.com"}).status_code == 400
        headers = {"X-GridAgent-Simulation": "1"}
        assert (
            sim.put("/api/sim/snapshot", content=b"x" * 1048577, headers=headers).status_code == 413
        )


def test_llm_no_network_and_locked_endpoint(monkeypatch):
    client = LLMClient(LLMConfig(api_key="test-only"))
    with pytest.raises(BusinessError, match="ENDPOINT_LOCKED"):
        client.update(base_url="https://example.com")

    def fake(*args, **kwargs):
        return httpx.Response(
            200,
            request=httpx.Request("POST", "https://example.com"),
            json={"choices": [{"message": {"content": None}}]},
        )

    monkeypatch.setattr(httpx.Client, "post", fake)
    result = client.summarize_task(
        {
            "result": {
                "diagnosis": {"affected_meters": ["M001"]},
                "topology": {"suspected_node": "F01"},
            }
        }
    )
    assert not result["llm_used"] and "F01" in result["summary"]
    assert result["llm_reason"] == "INVALID_LLM_RESPONSE"


@pytest.mark.parametrize(
    "scenario,reason",
    [
        ("cross_branch_normal", "NORMAL_DOWNSTREAM"),
        ("transient_alarm", "TRANSIENT_INTERRUPTION"),
        ("ownership_unknown", "OWNERSHIP_UNVERIFIED"),
        ("missing_risk_flag", "UNKNOWN_RISK"),
    ],
)
def test_scenario_outcomes(store, scenario, reason):
    snapshot, _, req = build_scenario(scenario)
    write_json(store.home / "ORG001" / "T001.json", snapshot)
    with store.session(True) as db:
        submit(db, ACTOR, req, "scenario-request-test")
    Runner(store).once()
    with store.session() as db:
        assert db.execute("SELECT reason FROM tasks").fetchone()[0] == reason
        assert not db.execute("SELECT 1 FROM dispatch_intents").fetchone()

import json
from io import BytesIO

import pytest
from openpyxl import Workbook

from gridagent.adapters import FileSource
from gridagent.demo import token, write_json
from gridagent.imports import COLUMNS, process_batch
from gridagent.runner import Runner

BASE = "/api/v1"
CREATE = BASE + "/outage/tasks"
TASK = BASE + "/tasks/TASK001"
REVIEW = BASE + "/drafts/DRAFT001/review"
APPROVE = {"version": 1, "decision": "APPROVE", "comment": "已核查"}


def body(store):
    return json.loads((store.home / "request.json").read_bytes())


def auth(store, user="U002"):
    return {"Authorization": "Bearer " + token(store, user)}


def test_http_demo_and_sse(store, client):
    data = body(store)
    res = client.post(CREATE, json=data)
    assert res.status_code == 202 and res.json() == {"task_id": "TASK001", "status": "QUEUED"}
    assert client.post(CREATE, json=data).json() == res.json()
    assert client.post(CREATE, json={**data, "event_id": "EVT002"}).status_code == 409
    assert Runner(store).once()
    done = client.get(TASK).json()
    assert done["dispatch"]["external_order_id"] == "WO001"
    assert client.get(BASE + "/orders/WO001").json()["task_id"] == "TASK001"
    stream = client.get(TASK + "/events", headers={"Last-Event-ID": "8"}).text
    assert "id: 9" in stream and "id: 8" not in stream and "COMPLETED" in stream
    assert not Runner(store).once()


def test_access(store, client):
    data = body(store)
    assert (
        client.post(CREATE, json=data, headers={"Authorization": "Bearer wrong"}).status_code == 401
    )
    assert client.post(CREATE, json=data, headers=auth(store)).status_code == 403
    assert client.post(CREATE, json={**data, "area_id": "T002"}).status_code == 403
    assert client.post(CREATE, json={**data, "user_id": "U002"}).status_code == 422
    assert client.post(CREATE, content=b"a" * 1048577).status_code == 413
    with store.session(True) as db:
        db.execute("UPDATE users SET auth_version=2 WHERE user_id='U001'")
    assert client.post(CREATE, json=data).status_code == 403


def test_aggregate(store, client):
    data = body(store)
    client.headers.update(auth(store, "INGEST"))
    for i, meters in enumerate([["M001"], ["M002", "M003"]]):
        response = client.post(
            BASE + "/events",
            json={**data, "meter_ids": meters, "source_event_id": f"A{i}"},
            headers={"Idempotency-Key": f"auto-ingest-event-{i}"},
        )
        assert response.status_code == 202
    assert client.get(TASK).json()["status"] == "CANCELLED"
    assert not Runner(store).once()
    with store.session(True) as db:
        db.execute("UPDATE tasks SET due=0")
    assert Runner(store).once()
    result = client.get(BASE + "/tasks/TASK002").json()
    assert result["revision"] == 2 and result["draft"]["affected_count"] == 3


@pytest.mark.parametrize(
    "change,expected",
    [
        ("none", "COMPLETED"),
        ("reject", "REJECTED"),
        ("revoke", "MANUAL_REQUIRED"),
        ("expire", "MANUAL_REQUIRED"),
        ("team", "MANUAL_REQUIRED"),
        ("policy", "MANUAL_REQUIRED"),
        ("creator", "MANUAL_REQUIRED"),
    ],
)
def test_review(store, client, change, expected):
    snapshot, policy = FileSource(store.home).read("ORG001", "T001")
    snapshot.risk.complaint = True
    path = store.home / "ORG001" / "T001.json"
    write_json(path, snapshot)
    client.post(CREATE, json=body(store))
    runner = Runner(store)
    runner.once()
    assert client.get(TASK).json()["status"] == "WAITING_REVIEW"
    assert client.post(REVIEW, json=APPROVE).status_code == 403
    headers = auth(store)
    assert client.post(REVIEW, json={**APPROVE, "version": 2}, headers=headers).status_code == 404
    decision = {**APPROVE, "decision": "REJECT" if change == "reject" else "APPROVE"}
    for _ in range(2):
        assert client.post(REVIEW, json=decision, headers=headers).status_code == 202
    if change in ("revoke", "expire", "creator"):
        with store.session(True) as db:
            if change == "expire":
                db.execute("UPDATE reviews SET decided_at=0")
            else:
                db.execute(
                    "DELETE FROM area_acl WHERE user_id=?",
                    ("U002" if change == "revoke" else "U001",),
                )
    elif change == "team":
        snapshot.devices["F01"].assigned_team = "TEAM999"
        write_json(path, snapshot)
    elif change == "policy":
        policy.policy_version = "V002"
        write_json(path.with_name("policy.json"), policy)
    runner.once()
    with store.session() as db:
        assert db.execute("SELECT status FROM tasks").fetchone()[0] == expected
        assert db.execute(
            "SELECT count(*) FROM dispatch_intents WHERE status='CONFIRMED'"
        ).fetchone()[0] == int(expected == "COMPLETED")


def test_xlsx(store, client):
    wb = Workbook()
    ws = wb.active
    ws.append(COLUMNS)
    ws.append(["X001", "T001", "F01", "OUTAGE", "待核查"])
    ws.append(["X002", "T999", "F01", "OUTAGE", "越权"])
    ws.append(["X003", "T001", "F01", "OUTAGE", "=1+1"])
    ws.append(["X004", "T001", None, "OUTAGE", "缺设备"])
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    path = BASE + "/imports"
    for _ in range(2):
        res = client.post(path, files={"file": ("工单.xlsx", buf.getvalue())})
        assert res.json()["batch_id"] == "BATCH001"
    assert process_batch(store)
    Runner(store).once()
    rows = client.get(path + "/BATCH001").json()["rows"]
    assert rows[0]["status"] == "WAITING_REVIEW"
    assert [r["error"] for r in rows[1:]] == [
        "AREA_DENIED",
        "FORMULA_OR_ERROR",
        "INVALID_FIELD:device_id",
    ]
    assert client.post(REVIEW, json=APPROVE, headers=auth(store)).status_code == 202
    Runner(store).once()
    assert client.get(TASK).json()["status"] == "COMPLETED"


def test_qa_read_only(store, client):
    for query, status in [
        ("产权不明怎么办", "ANSWERED"),
        ("无关问题", "ABSTAIN"),
        ("帮我派单", "CLARIFY"),
    ]:
        out = client.post(BASE + "/qa", json={"query": query, "conversation_id": "C1"}).json()
        assert out["status"] == status and bool(out["references"]) == (status == "ANSWERED")
    assert not Runner(store).once()

"""MySQL 集成验收需显式指定以 check 开头的独立演练空间，不清库、不操作 rt 工作区。"""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gridagent.api import create_app
from gridagent.db import StorageUnavailable
from gridagent.mysql.store import MySQLStore
from gridagent.runner import Runner

SPACE = os.environ.get("GRID_TEST_MYSQL_SPACE", "")


@pytest.mark.parametrize("space", ["sim", "x.y", "", "rt-1", "UPPER"])
def test_namespace_guard(space, tmp_path):
    with pytest.raises(ValueError):
        MySQLStore(tmp_path, workspace=space)


def test_storage_unavailable(store, monkeypatch):
    def unavailable(*_):
        raise StorageUnavailable("disconnected")

    monkeypatch.setattr(store, "session", unavailable)
    with TestClient(create_app(store)) as api:
        response = api.get("/health")
        assert response.status_code == 503 and response.json() == {"code": "STORAGE_UNAVAILABLE"}


@pytest.mark.skipif(not SPACE.startswith("check"), reason="仅在独立 MySQL 验收空间运行")
def test_mysql_business_day():
    store = MySQLStore(Path(".runtime"), workspace=SPACE)
    store.init()
    with store.session() as db:
        assert not db.execute("SELECT 1 FROM tasks LIMIT 1").fetchone(), "请换用新的验收空间"
        labels = {
            r["event_id"]: dict(r)
            for r in db.execute("SELECT * FROM sim_labels WHERE event_id IS NOT NULL")
        }
    with pytest.raises(RuntimeError, match="rollback"):
        with store.session(True) as db:
            db.execute("INSERT INTO counters VALUES('ROLLBACK_DEMO',1)")
            raise RuntimeError("rollback")
    with store.session() as db:
        assert db.execute("SELECT 1 FROM counters WHERE prefix='ROLLBACK_DEMO'").fetchone() is None
    header = {"X-GridAgent-Simulation": "1"}
    with (
        TestClient(create_app(store, simulation=True), headers=header) as ui,
        TestClient(create_app(store)) as api,
    ):

        def login(user):
            res = ui.post("/api/sim/token", json={"user_id": user})
            return {"Authorization": "Bearer " + res.json()["token"]}

        operator = login("U001")
        # 越权台区导入，保留逐行错误记录，不能产生任务或工单。
        from io import BytesIO

        from openpyxl import Workbook

        from gridagent.imports import COLUMNS

        buf = BytesIO()
        book = Workbook()
        book.active.append(COLUMNS)
        book.active.append(["IMPORT001", "T999", "F01", "OUTAGE", "测试无权限台区"])
        book.save(buf)
        book.close()
        response = api.post(
            "/api/v1/imports", headers=operator, files={"file": ("demo.xlsx", buf.getvalue())}
        )
        batch = response.json()["batch_id"]
        assert ui.post("/api/sim/worker/step", json={}).json()["imports_processed"] == 1
        assert (
            api.get("/api/v1/imports/" + batch, headers=operator).json()["rows"][0]["error"]
            == "AREA_DENIED"
        )
        reviewer = login("U002")
        ingest = login("INGEST")
        assert api.get("/api/sim/overview").status_code == 404
        assert ui.post("/api/sim/reset").status_code == 403
        assert api.get("/api/v1/areas").status_code == 401
        catalog = api.get("/api/v1/areas", headers=operator).json()
        assert (len(catalog["areas"]), catalog["meter_count"], catalog["alarm_count"]) == (
            100,
            20000,
            500,
        )
        assert (
            len(api.get("/api/v1/meters/M001/history", headers=operator).json()["readings"]) == 96
        )
        total = 0
        requests = {}
        for a in catalog["areas"]:
            data = api.get("/api/v1/areas/" + a["area_id"], headers=operator).json()
            total += len(data["snapshot"]["meters"])
            if a["event_id"]:
                requests[a["event_id"]] = data["request"]
            else:
                assert data["request"] is None and not data["snapshot"]["alarms"]
        assert total == 20000 and len(requests) == 50

        def start(event):
            headers = {**operator, "Idempotency-Key": "mysql-acceptance-" + event}
            return api.post(f"/api/v1/alarms/{event}/tasks", headers=headers)

        with ThreadPoolExecutor(4) as pool:
            responses = list(pool.map(start, ["EVT001"] * 4))
        assert all(r.status_code == 202 for r in responses)
        assert len({r.json()["task_id"] for r in responses}) == 1
        first = responses[0].json()["task_id"]
        assert ui.post(
            "/api/sim/worker/step", json={"fault_mode": "timeout_after_commit"}
        ).is_success

        def details(task):
            return api.get("/api/v1/tasks/" + task, headers=operator).json()

        assert details(first)["status"] == "DISPATCH_UNKNOWN"
        assert ui.post("/api/sim/worker/fast-forward").is_success
        Runner(store).once()
        assert details(first)["dispatch"]["checks"] == 1
        assert details(first)["status"] == "COMPLETED"
        bad = {**requests["EVT002"], "meter_ids": ["M001"]}
        assert (
            api.post(
                "/api/v1/outage/tasks",
                json=bad,
                headers={**operator, "Idempotency-Key": "invalid-area-0001"},
            ).status_code
            == 409
        )
        ids = {"EVT001": first}
        for event in sorted(requests.keys() - ids.keys()):
            if event in {"EVT002", "EVT003"}:
                auto = event == "EVT002"
                payload = requests[event].copy()
                if auto:
                    payload["source_event_id"] = "GROUP-" + event
                r = api.post(
                    "/api/v1/events" if auto else "/api/v1/outage/tasks",
                    json=payload,
                    headers={
                        **(ingest if auto else operator),
                        "Idempotency-Key": "mysql-contract-" + event,
                    },
                )
            else:
                r = start(event)
            if r.status_code == 429:
                time.sleep(1)
                r = start(event)
            assert r.status_code == 202, r.text
            ids[event] = r.json()["task_id"]

        def drain():
            while Runner(store).once():
                pass

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: drain(), range(4)))
        for event, task in ids.items():
            label = labels[event]
            d = details(task)
            assert d["status"] == (
                "COMPLETED" if label["expected_outcome"] == "READY" else label["expected_outcome"]
            ), (event, d["status"], d["reason"])
            assert d["reason"] == label["expected_reason"]
            assert d["diagnosis"]["fault_type"] == label["expected_fault"]
            assert len(d["diagnosis"]["affected_meters"]) == label["expected_affected"]
            assert d.get("topology", {}).get("suspected_node") == label["expected_node"]
            assert d.get("draft", {}).get("risk_level") == label["expected_risk"]
            if d["status"] != "WAITING_REVIEW" or event == "EVT037":
                continue
            assert "dispatch" not in d
            path = "/api/v1/drafts/" + d["draft"]["draft_id"] + "/review"
            body = {
                "version": 1,
                "decision": "REJECT" if event == "EVT025" else "APPROVE",
                "comment": "合成业务日集成验收",
            }
            if event == "EVT004":
                assert api.post(path, headers=operator, json=body).status_code == 403
                assert (
                    api.post(path, headers=reviewer, json={**body, "version": 2}).status_code == 404
                )
            response = api.post(path, headers=reviewer, json=body)
            if response.status_code == 429:
                time.sleep(1)
                response = api.post(path, headers=reviewer, json=body)
            assert response.status_code == 202, response.text
        drain()
        overview = ui.get("/api/sim/overview").json()
        assert overview["counts"]["confirmed_orders"] == 23
        assert len(overview["tasks"]) == 50
        for row in overview["tasks"]:
            if row["event_id"] == "EVT037":
                assert row["status"] == "WAITING_REVIEW"
            elif row["event_id"] == "EVT025":
                assert row["status"] == "REJECTED"
            else:
                assert row["status"] in ("MANUAL_REQUIRED", "COMPLETED")
        for order in overview["orders"]:
            res = api.get("/api/v1/orders/" + order["external_order_id"], headers=operator)
            assert res.json()["task_id"] == order["task_id"] and res.json()["status"] == "CONFIRMED"
        with store.session() as db:
            assert db.execute("SELECT count(*) FROM gateway_orders").fetchone()[0] == 23
            assert db.execute("SELECT count(*) FROM reviews").fetchone()[0] == 9
            assert not db.execute("""SELECT i.task_id FROM dispatch_intents i JOIN tasks t USING(task_id)
               JOIN drafts d ON d.task_id=t.task_id LEFT JOIN reviews r ON d.draft_id=r.draft_id
               WHERE JSON_UNQUOTE(JSON_EXTRACT(d.payload,'$.risk_level'))='HIGH'
               AND (r.decision IS NULL OR r.decision<>'APPROVE' OR r.reviewer_id=t.user_id OR r.decided_at>i.sent_at)""").fetchone()

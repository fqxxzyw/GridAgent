"""故障注入使用独立模拟工单库。不执行真实派单。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from gridagent.access import Actor
from gridagent.adapters import LocalOrders, Receipt
from gridagent.contracts import OutageRequest
from gridagent.db import BusinessError
from gridagent.runner import LostLease, Runner, claim, own
from gridagent.service import submit, task_details

ACTOR = Actor("ORG001", "U001", 1)


def create(store, event="EVT001"):
    req = OutageRequest.model_validate_json((store.home / "request.json").read_bytes())
    req.event_id = event
    with store.session(True) as db:
        return submit(db, ACTOR, req, "outage-request-" + event)


def details(store):
    with store.session() as db:
        return task_details(db, ACTOR, "TASK001")


def fast_forward(store):
    with store.session(True) as db:
        db.execute("UPDATE tasks SET due=0,lease_until=0")
        db.execute("UPDATE dispatch_intents SET sent_at=0")


class FaultyOrders(LocalOrders):
    sends = 0
    queries = 0
    mode = "timeout_after_commit"

    def submit(self, key, draft):
        self.sends += 1
        if self.mode == "unknown":
            raise TimeoutError()
        if self.mode == "reject":
            return Receipt("REJECTED")
        super().submit(key, draft)
        if self.mode == "crash":
            raise SystemExit(1)
        raise TimeoutError()

    def query(self, key):
        self.queries += 1
        if self.mode == "unknown":
            raise ConnectionError()
        return super().query(key)


@pytest.mark.parametrize("mode", ["timeout_after_commit", "unknown", "reject", "crash"])
def test_uncertain_external_result(store, mode):
    create(store)
    orders = FaultyOrders(store.home)
    orders.mode = mode
    runner = Runner(store, orders=orders)
    if mode == "crash":
        with pytest.raises(SystemExit):
            runner.once()
        assert details(store)["dispatch"]["status"] == "SENDING"
    else:
        runner.once()
        if mode == "reject":
            assert details(store)["status"] == "REJECTED"
            assert orders.queries == 0
            return
        assert details(store)["status"] == "DISPATCH_UNKNOWN"
        assert not runner.once()
    for _ in range(4):
        fast_forward(store)
        Runner(store, orders=orders).once()
    final = details(store)
    assert orders.sends == 1
    if mode == "unknown":
        assert orders.queries == 3 and final["status"] == "MANUAL_REQUIRED"
    else:
        assert orders.queries == 1
        assert final["dispatch"]["external_order_id"] == "WO001"
        with closing(orders.connect()) as db:
            assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 1


def test_lease_fence(store):
    create(store)
    old = claim(store)
    assert not claim(store)
    fast_forward(store)
    current = claim(store)
    assert current["fence"] == old["fence"] + 1
    with store.session(True) as db, pytest.raises(LostLease):
        own(db, old)
    Runner(store).process(current)
    assert details(store)["status"] == "COMPLETED"


def test_concurrent_duplicate_requests_and_dispatch_scope(store):
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: create(store), range(16)))
        assert {r["task_id"] for r in results} == {"TASK001"}
        create(store, "EVT002")
        list(pool.map(lambda _: Runner(store).once(), range(8)))
    with store.session() as db:
        rows = db.execute("SELECT status,reason FROM tasks").fetchall()
        assert sorted(tuple(r) for r in rows) == [
            ("COMPLETED", None),
            ("MANUAL_REQUIRED", "DUPLICATE_SCOPE"),
        ]
        assert db.execute("SELECT count(*) FROM dispatch_intents").fetchone()[0] == 1


def test_rollback_and_tenant_scope(store):
    with pytest.raises(RuntimeError), store.session(True) as db:
        req = OutageRequest.model_validate_json((store.home / "request.json").read_bytes())
        submit(db, ACTOR, req, "will-rollback-event")
        raise RuntimeError()
    assert not Runner(store).once()
    assert create(store)["task_id"] == "TASK001"
    with store.session() as db, pytest.raises(BusinessError, match="TASK_NOT_FOUND"):
        task_details(db, Actor("ORG002", "U001", 1), "TASK001")


def test_failed_read_budget(store, monkeypatch):
    create(store)

    class MissingSource:
        reads = 0

        def read(self, *_):
            self.reads += 1
            raise TimeoutError()

    source = MissingSource()
    monkeypatch.setattr("gridagent.runner.time.sleep", lambda _: None)
    Runner(store, source=source).once()
    assert source.reads == 3
    assert details(store)["reason"] == "SOURCE_UNAVAILABLE"
    assert "dispatch" not in details(store)


def test_unavailable_policy(store):
    create(store)
    (store.home / "ORG001" / "policy.json").unlink()
    Runner(store).once()
    assert details(store)["reason"] == "POLICY_UNAVAILABLE"
    assert "dispatch" not in details(store)

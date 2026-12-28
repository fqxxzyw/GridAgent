"""本地权威快照和独立的模拟工单系统。外部调用不持有业务库事务。"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from pydantic import ValidationError

from .contracts import Policy, Snapshot, WorkOrderDraft
from .dataio import DataFormatError, load_json
from .db import BusinessError, next_id


class FileSource:
    def __init__(self, home: Path):
        self.home = home

    def policy(self, tenant):
        try:
            p = Policy.model_validate(load_json(self.home / tenant / "policy.json"))
        except FileNotFoundError as exc:
            raise BusinessError("POLICY_UNAVAILABLE", 503) from exc
        except (ValidationError, DataFormatError) as exc:
            raise BusinessError("INVALID_POLICY_DATA", 422) from exc
        if p.tenant_id != tenant:
            raise BusinessError("POLICY_SCOPE", 403)
        return p

    def assessment_input(self, tenant, area, req):
        from datetime import UTC, datetime

        snapshot, policy = self.read(tenant, area)
        return snapshot, policy, datetime.now(UTC)

    def read(self, tenant, area):
        try:
            s = Snapshot.model_validate(load_json(self.home / tenant / f"{area}.json"))
        except FileNotFoundError as exc:
            raise BusinessError("SNAPSHOT_UNAVAILABLE", 503) from exc
        except (ValidationError, DataFormatError) as exc:
            raise BusinessError("INVALID_SNAPSHOT_DATA", 422) from exc
        if (s.tenant_id, s.area_id) != (tenant, area):
            raise BusinessError("SNAPSHOT_SCOPE", 403)
        return s, self.policy(tenant)


@dataclass(frozen=True)
class Receipt:
    status: Literal["CONFIRMED", "UNKNOWN", "REJECTED"]
    external_order_id: str | None = None


class OrderGateway(Protocol):
    def submit(self, key: str, draft: WorkOrderDraft) -> Receipt: ...
    def query(self, key: str) -> Receipt: ...


class LocalOrders:
    def __init__(self, home):
        self.path = home / "external.sqlite"

    def init(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS orders(dispatch_key TEXT PRIMARY KEY, order_id TEXT UNIQUE,payload TEXT);
            CREATE TABLE IF NOT EXISTS counters(prefix TEXT PRIMARY KEY,n INTEGER);
            """)

    def connect(self):
        return sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5)

    def submit(self, key, draft):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT order_id FROM orders WHERE dispatch_key=?", (key,)).fetchone()
            if row:
                return Receipt("CONFIRMED", row[0])
            order = next_id(db, "WO")
            db.execute("INSERT INTO orders VALUES(?,?,?)", (key, order, draft.model_dump_json()))
            return Receipt("CONFIRMED", order)

    def query(self, key):
        with closing(self.connect()) as db:
            row = db.execute("SELECT order_id FROM orders WHERE dispatch_key=?", (key,)).fetchone()
            return Receipt("CONFIRMED", row[0]) if row else Receipt("UNKNOWN")

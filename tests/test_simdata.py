"""规模数据的确定性、运行边界和跨表业务规则。测试只使用本地 SQLite。"""

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from gridagent.demo import fixtures
from gridagent.simdata.build import DEFAULT_DATE, DEFAULT_SEED, generate
from gridagent.simdata.business import organization, record_event
from gridagent.simdata.mysql import TABLES, read_batch
from gridagent.simdata.network import Area, snapshot
from gridagent.simdata.plan import design, midnight
from gridagent.simdata.verify import CHECKS

SCHEMA = Path(__file__).resolve().parents[1] / "gridagent" / "simdata" / "schema.sql"


@pytest.mark.parametrize("seed", [1, 42, DEFAULT_SEED, 20261219])
def test_planning_is_reproducible(seed):
    sizes, plans = design(seed)
    assert (sizes, plans) == design(seed)
    assert len(sizes) == 100 and sum(sizes) == 20000 and len(set(sizes)) > 20
    assert len(plans) == len({p.event_id for p in plans.values()}) == 50
    assert sum(p.count for p in plans.values()) == 500
    assert sum(p.count for p in plans.values() if p.slot == 73) == 300
    assert all(0 < p.count < sizes[i - 1] for i, p in plans.items())


def test_trace_and_gate(tmp_path):
    sizes, plans = design(DEFAULT_SEED)
    day = midnight(DEFAULT_DATE)
    policy = fixtures(day)[1]
    (tmp_path / "cases").mkdir()
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA.read_text(encoding="utf8"))
        assert set(TABLES) == {
            r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        organization(db, day)
        for index, plan in plans.items():
            if plan.number != 1 and plan.kind not in (
                "REVIEW_REJECT",
                "COMMUNICATION",
                "LEAKAGE",
                "REVIEW_PENDING",
                "MISSING",
            ):
                continue
            area = Area(
                index,
                sizes[index - 1],
                sum(sizes[: index - 1]) + 1,
                plan,
                DEFAULT_SEED * 1000 + index * 2,
            )
            snap, at = snapshot(db, area, day)
            record_event(db, area, snap, at, policy, tmp_path)
        assert db.execute("PRAGMA foreign_key_check").fetchone() is None
        for label, query in CHECKS.items():
            assert db.execute(query).fetchone() is None, label
        assert db.execute("""SELECT event_id,common_ancestor,assigned_team,external_order_id FROM event_trace
                             WHERE external_order_id IS NOT NULL""").fetchall() == [
            ("EVT001", "F01", "TEAM007", "WO001")
        ]
        assert (
            db.execute(
                "SELECT count(*) FROM readings WHERE quality='MISSING' AND voltage IS NULL"
            ).fetchone()[0]
            > 0
        )
        assert (
            db.execute("SELECT count(*) FROM protection_alarms WHERE type='LEAKAGE'").fetchone()[0]
            == 1
        )
        db.execute("UPDATE orders SET assigned_team='TEAM001'")
        db.execute("UPDATE nodes SET assigned_team='TEAM001' WHERE node_id='F01'")
        assert db.execute(CHECKS["approval"]).fetchone() is not None
        db.execute("UPDATE drafts SET assigned_team='TEAM001'")
        assert db.execute(CHECKS["approval"]).fetchone() is not None


def test_existing_output_is_never_replaced(tmp_path):
    (tmp_path / "keep").write_text("ok")
    with pytest.raises(FileExistsError):
        generate(tmp_path)
    assert (tmp_path / "keep").read_text() == "ok"


def test_mysql_timestamp_conversion():
    with closing(sqlite3.connect(":memory:")) as db:
        c = db.execute("SELECT '2026-12-18T02:00:12Z','2026-12-18T10:00:12+08:00',NULL")
        assert list(read_batch(c, [0, 1, 2])) == [
            [(datetime(2026, 12, 18, 2, 0, 12), datetime(2026, 12, 18, 10, 0, 12), None)]
        ]

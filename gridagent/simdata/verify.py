"""只读核验。校验关系、样例、正常对照和派单门禁。"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from langsmith import tracing_context

from ..assessment import meter_state
from ..contracts import Snapshot
from ..datasets import Case, replay
from .build import DB_NAME, checksums
from .plan import TENANT, utc

EXPECTED = {
    "areas": 100,
    "customers": 20000,
    "meters": 20000,
    "time_slots": 96,
    "readings": 1920000,
    "observations": 20000,
    "staff": 30,
    "qa_requests": 300,
    "alarms": 500,
    "events": 50,
    "tasks": 50,
    "labels": 100,
    "evidence": 200,
}
# 两种数据库复用的反例检查。命中任何一行即视为失败。
CHECKS = {
    "daily_slots": "SELECT meter_id FROM readings GROUP BY meter_id HAVING count(*)<>96",
    "area_population": """SELECT a.area_id FROM areas a LEFT JOIN meters m ON a.area_id=m.area_id
                   GROUP BY a.area_id,a.meter_count HAVING count(m.meter_id)<>a.meter_count""",
    "wiring": """SELECT m.meter_id FROM meters m JOIN nodes t ON t.node_id=m.meter_id
       JOIN nodes b ON m.box_id=b.node_id JOIN nodes f ON m.branch_id=f.node_id
       JOIN customers c ON c.customer_id=m.customer_id
       WHERE t.parent_id<>b.node_id OR b.parent_id<>f.node_id OR f.parent_id<>m.area_id
          OR m.area_id<>c.area_id OR t.area_id<>m.area_id OR b.area_id<>m.area_id OR f.area_id<>m.area_id""",
    "report_scope": """SELECT a.alarm_id FROM alarms a JOIN events e ON e.event_id=a.event_id
       JOIN meters m ON m.meter_id=a.meter_id WHERE m.area_id<>e.area_id
       OR a.occurred_at<e.alarm_time OR a.occurred_at>e.as_of""",
    "report_count": """SELECT e.event_id FROM events e LEFT JOIN alarms a ON a.event_id=e.event_id
       GROUP BY e.event_id,e.reported_count HAVING count(a.alarm_id)<>e.reported_count""",
    "approval": """SELECT o.external_order_id FROM orders o JOIN drafts d ON o.draft_id=d.draft_id
       JOIN tasks t ON t.task_id=d.task_id JOIN nodes n ON n.node_id=o.device_id
       JOIN areas a ON a.area_id=n.area_id LEFT JOIN reviews r ON r.draft_id=d.draft_id
       WHERE d.decision<>'PASS' OR t.status<>'COMPLETED' OR o.event_id<>t.event_id
          OR o.device_id<>d.suspected_node OR n.ownership<>'UTILITY' OR n.verified<>1
          OR n.assigned_team IS NULL OR n.assigned_team<>o.assigned_team OR d.assigned_team<>a.team_id
          OR o.assigned_team<>d.assigned_team OR n.assigned_team<>a.team_id
          OR d.address<>n.standard_address OR n.standard_address IS NULL OR o.confirmed_at<o.dispatched_at
          OR d.risk_level='UNKNOWN' OR (d.risk_level='HIGH' AND (r.draft_id IS NULL
          OR r.decision<>'APPROVE' OR r.reviewer_id=t.user_id OR r.version<>d.version OR r.decided_at>o.dispatched_at))""",
    "normal_day": """SELECT m.meter_id FROM labels l JOIN meters m ON m.area_id=l.area_id
       JOIN readings r ON r.meter_id=m.meter_id WHERE l.scenario='NORMAL'
       AND (r.quality<>'VALID' OR r.online<>1 OR r.voltage IS NULL OR r.voltage NOT BETWEEN 200 AND 240)""",
    "normal_no_event": """SELECT l.area_id FROM labels l JOIN events e ON e.area_id=l.area_id
                    WHERE l.scenario='NORMAL'""",
    "orphan_case": """SELECT e.event_id FROM events e LEFT JOIN labels l ON e.event_id=l.event_id
                   LEFT JOIN tasks t ON t.event_id=e.event_id
                   WHERE l.area_id IS NULL OR l.area_id<>e.area_id OR t.task_id IS NULL""",
    "final_status": """SELECT e.event_id FROM event_trace e WHERE
          (e.graph_outcome='READY' AND e.external_order_id IS NULL)
       OR (e.review_decision='APPROVE' AND e.external_order_id IS NULL)
       OR (e.graph_outcome IN ('COMPLETED','MANUAL_REQUIRED') AND e.external_order_id IS NOT NULL)""",
    "priority_flag": """SELECT e.event_id FROM events e JOIN alarms a ON a.event_id=e.event_id
       JOIN meters m ON m.meter_id=a.meter_id JOIN customers c ON c.customer_id=m.customer_id
       WHERE e.important_user IS NOT NULL GROUP BY e.event_id,e.important_user
       HAVING max(c.important_user)<>e.important_user""",
}


def require(condition, reason):
    if not condition:
        raise ValueError(f"离线验收失败：{reason}")


def audit_snapshots(root, db):
    files = sorted((root / "snapshots" / TENANT).glob("T*.json"))
    require(len(files) == 100, "snapshot count")
    require(len(list((root / "cases").glob("*.json"))) == 50, "case count")
    for file in files:
        s = Snapshot.model_validate_json(file.read_bytes())
        area = s.area_id
        require(area == file.stem and s.tenant_id == TENANT, "snapshot identity")
        info = db.execute("SELECT * FROM areas WHERE area_id=?", (area,)).fetchone()
        event = db.execute("SELECT * FROM events WHERE area_id=?", (area,)).fetchone()
        at = datetime.fromisoformat(info["as_of"])
        samples = {m: [] for m in s.meters}
        for r in s.readings:
            samples[r.meter_id].append(r)
        slot = event["slot"] if event else 40
        source = db.execute(
            """SELECT m.meter_id,v.voltage,v.current,v.quality,v.online,
                         o.sampled_at,o.voltage,o.current,o.quality,o.online
                    FROM meters m JOIN readings v USING(meter_id)
                    JOIN observations o USING(meter_id) WHERE m.area_id=? AND v.slot=?""",
            (area, slot),
        ).fetchall()
        require(len(source) == len(samples) == info["meter_count"], area)
        tick = db.execute("SELECT sampled_at FROM time_slots WHERE slot=?", (slot,)).fetchone()[0]
        for row in source:
            a, b = samples[row[0]]
            require(
                utc(a.sampled_at) == tick
                and (a.voltage, a.current, a.quality, a.online) == tuple(row[1:5])
                and (utc(b.sampled_at), b.voltage, b.current, b.quality, b.online)
                == tuple(row[5:]),
                row[0],
            )
            if not event:
                require(meter_state([a, b], at) == "normal", row[0])
        if not event:
            require(not s.alarms and not s.active_order_nodes, area)
            continue
        case = Case.model_validate_json((root / event["case_file"]).read_bytes())
        require(
            case.snapshot == s and case.as_of == at and case.request.event_id == event["event_id"],
            area,
        )
        require(
            set(case.request.meter_ids)
            == {
                r[0]
                for r in db.execute(
                    "SELECT meter_id FROM alarms WHERE event_id=?", (event["event_id"],)
                )
            },
            area,
        )
        require(replay(case) == case.expected, case.case_id)


def audit(root: Path):
    with closing(sqlite3.connect((root / DB_NAME).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "SQLite integrity")
        require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "foreign key")
        counts = {
            r[0]: db.execute(f'SELECT count(*) FROM "{r[0]}"').fetchone()[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        }
        for name, total in EXPECTED.items():
            require(counts[name] == total, name)
        for name, sql in CHECKS.items():
            require(db.execute(sql + " LIMIT 1").fetchone() is None, name)
        normal = db.execute("SELECT count(*) FROM labels WHERE scenario='NORMAL'").fetchone()[0]
        require(normal == 50, "normal controls")
        peak = db.execute(
            "SELECT count(*) FROM alarms GROUP BY substr(occurred_at,1,16) ORDER BY count(*) DESC LIMIT 1"
        ).fetchone()[0]
        require(peak == 300, "peak")
        with tracing_context(enabled=False):
            audit_snapshots(root, db)

        def distribution(table, key):
            return dict(
                db.execute(f"SELECT {key},count(*) FROM {table} GROUP BY {key} ORDER BY {key}")
            )

        return {
            "counts": counts,
            "normal_areas": normal,
            "peak_per_minute": peak,
            "range": list(
                db.execute("SELECT min(meter_count),max(meter_count) FROM areas").fetchone()
            ),
            "scenarios": distribution("labels", "scenario"),
            "task_status": distribution("tasks", "status"),
            "reviews": distribution("reviews", "decision"),
            "qa": distribution("qa_requests", "status"),
        }


def verify(root):
    manifest = json.loads((root / "manifest.json").read_text("utf8"))
    require(checksums(root) == manifest["sha256"], "文件与清单不一致")
    summary = audit(root)
    require(summary == manifest["summary"], "汇总不一致")
    return summary

"""离线关系表的复合主键与来源约束。"""

import csv
from pathlib import Path

from gridagent.sample_tables import render_tables

ROOT = Path(__file__).resolve().parents[1] / "data" / "v1"
KEYS = {
    "cases": "",
    "outage_events": "event_id",
    "imports": "external_ref",
    "event_meters": "event_id meter_id",
    "nodes": "topology_version node_id",
    "edges": "topology_version child_id",
    "devices": "topology_version device_id",
    "readings": "meter_id sampled_at",
    "alarms": "alarm_id",
    "alarm_meters": "alarm_id meter_id",
    "risks": "event_id",
    "policies": "policy_version",
    "clauses": "policy_version doc_id clause_id",
    "keywords": "policy_version doc_id clause_id keyword",
    "expectations": "event_id",
}


def scoped(row, *keys):
    return (row["case_id"], row["tenant_id"], *(row[k] for k in keys))


def test_table_keys_and_foreign_keys():
    tables = {}
    for p in (ROOT / "tables").glob("*.csv"):
        with p.open(encoding="utf-8-sig", newline="") as stream:
            tables[p.stem] = list(csv.DictReader(stream))
    assert tables.keys() == KEYS.keys()
    for table, rows in tables.items():
        assert len({scoped(r, *KEYS[table].split()) for r in rows}) == len(rows), table
    cases = {scoped(r): r for r in tables["cases"]}
    for rows in tables.values():
        for row in rows:
            case = cases[scoped(row)]
            for field in ["area_id", "event_id", "topology_version", "policy_version"]:
                if field in row:
                    assert row[field] == case[field]
    nodes = {scoped(r, "node_id") for r in tables["nodes"]}
    meters = {scoped(r, "node_id") for r in tables["nodes"] if r["is_meter"] == "true"}
    for edge in tables["edges"]:
        assert scoped(edge, "parent_id") in nodes and scoped(edge, "child_id") in nodes
    for table in ("event_meters", "alarm_meters", "readings"):
        assert {scoped(r, "meter_id") for r in tables[table]} <= meters
    assert {scoped(r, "device_id") for r in tables["devices"]} <= nodes
    assert {scoped(r, "alarm_id") for r in tables["alarm_meters"]} <= {
        scoped(r, "alarm_id") for r in tables["alarms"]
    }
    clause_key = ("policy_version", "doc_id", "clause_id")
    assert {scoped(r, *clause_key) for r in tables["keywords"]} <= {
        scoped(r, *clause_key) for r in tables["clauses"]
    }
    assert {scoped(r, "external_ref") for r in tables["imports"]} == {
        scoped(r, "event_id") for r in cases.values() if r["entry"] == "IMPORT"
    }


def test_no_drift_from_case_json():
    for name, data in render_tables(ROOT).items():
        assert (ROOT / "tables" / name).read_text(encoding="utf-8-sig") == data, name

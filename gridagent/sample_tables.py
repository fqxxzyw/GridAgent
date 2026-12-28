"""将离线数据包展开成行级 CSV 对照表，便于检查业务主键和外键。"""

import csv
import io
from collections import defaultdict
from pathlib import Path

from .dataio import load_json
from .datasets import Case


def rows_for(case: Case):
    data = case.model_dump(mode="json")
    s = data["snapshot"]
    policy = data["policy"]
    req = data["request"]
    tenant = {"case_id": case.case_id, "tenant_id": s["tenant_id"]}
    area = {**tenant, "area_id": s["area_id"]}
    version = {**area, "topology_version": s["topology_version"]}
    event = {**area, "event_id": req.get("event_id", req.get("external_ref"))}
    entry = "IMPORT" if "external_ref" in req else "EVENT" if "source_event_id" in req else "OUTAGE"
    yield (
        "cases",
        {
            **event,
            "entry": entry,
            "schema_version": case.schema_version,
            "as_of": data["as_of"],
            "topology_version": s["topology_version"],
            "policy_version": policy["policy_version"],
        },
    )
    if entry == "IMPORT":
        yield "imports", {**tenant, **req}
    else:
        yield (
            "outage_events",
            {
                **event,
                "alarm_type": req["alarm_type"],
                "alarm_time": req["alarm_time"],
                "source_event_id": req.get("source_event_id"),
            },
        )
        for meter in req["meter_ids"]:
            yield "event_meters", {**event, "meter_id": meter}
    roots, meters, active = map(set, (s["root_ids"], s["meters"], s["active_order_nodes"]))
    for node in s["node_refs"]:
        yield (
            "nodes",
            {
                **version,
                "node_id": node,
                "is_root": node in roots,
                "is_meter": node in meters,
                "has_active_order": node in active,
            },
        )
    for parent, child in s["edge_refs"]:
        yield "edges", {**version, "parent_id": parent, "child_id": child}
    for r in s["readings"]:
        yield "readings", {**area, **r}
    for alarm in s["alarms"]:
        covered = alarm.pop("meter_ids")
        yield "alarms", {**area, **alarm}
        for meter in covered:
            yield "alarm_meters", {**area, "alarm_id": alarm["alarm_id"], "meter_id": meter}
    for device, fields in s["devices"].items():
        yield "devices", {**version, "device_id": device, **fields}
    yield "risks", {**event, **s["risk"]}
    clauses = policy.pop("clauses")
    yield "policies", {**tenant, **policy}
    for clause in clauses:
        keywords = clause.pop("keywords")
        doc = {
            **tenant,
            "policy_version": policy["policy_version"],
            "doc_id": clause["doc_id"],
            "clause_id": clause["clause_id"],
        }
        yield "clauses", {**doc, **clause}
        for word in keywords:
            yield "keywords", {**doc, "keyword": word}
    if case.expected:
        yield "expectations", {**event, **data["expected"]}


def cell(value):
    if value is None:
        return r"\N"
    if type(value) is bool:
        return str(value).lower()
    return value


def render_tables(root):
    groups = defaultdict(list)
    for path in sorted((root / "cases").glob("*.json")):
        case = Case.model_validate(load_json(path))
        for name, row in rows_for(case):
            groups[name].append(row)
    files = {}
    for name, rows in groups.items():
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: cell(v) for k, v in row.items()})
        files[name + ".csv"] = buf.getvalue()
    return files


def main():
    root = Path("data/v1")
    dest = root / "tables"
    dest.mkdir(exist_ok=True)
    for name, content in render_tables(root).items():
        (dest / name).write_text(content, encoding="utf-8-sig", newline="")


if __name__ == "__main__":
    main()

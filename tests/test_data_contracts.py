"""数据边界、回放可重复性、契约变更防漂移。"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from gridagent.catalog import render
from gridagent.contracts import DiagnosisResult, OutageRequest, RuleCheckResult, Snapshot
from gridagent.dataio import DataFormatError, load_json, parse_json
from gridagent.datasets import Case, check, inspect_file
from gridagent.demo import fixtures
from gridagent.runner import Runner

ROOT = Path(__file__).resolve().parents[1] / "data" / "v1"


@pytest.fixture
def raw():
    return load_json(ROOT / "cases" / "01-normal_auto.json")


def test_golden_cases():
    files = sorted((ROOT / "cases").glob("*.json"))
    assert len(files) >= 15
    reports = check(files)
    assert all(r["valid"] for r in reports), reports
    assert all(Case.model_validate(load_json(f)).expected for f in files)
    assert {r["actual"]["outcome"] for r in reports} == {
        "READY",
        "MANUAL_REQUIRED",
        "WAITING_REVIEW",
        "COMPLETED",
    }


def test_catalog_matches_runtime():
    for filename, data in render().items():
        assert (ROOT / filename).read_text(encoding="utf8") == data, filename


def test_utc_and_meter_set_are_canonical(raw):
    request = raw["request"]
    original = OutageRequest.model_validate(request)
    request["alarm_time"] = "2026-12-18T10:00:00+08:00"
    request["meter_ids"].reverse()
    assert OutageRequest.model_validate(request).model_dump_json() == original.model_dump_json()
    assert original.alarm_time == datetime(2026, 12, 18, 2, tzinfo=UTC)


@pytest.mark.parametrize(
    "bad", [123, False, "1700000000", "2026-12-18T10:00:00", "2026-12-18 10:00:00Z"]
)
def test_explicit_timestamp(raw, bad):
    raw["request"]["alarm_time"] = bad
    with pytest.raises(ValidationError):
        Case.model_validate(raw)


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("schema_version", "9.9.9", "literal_error"),
        ("request.area_id", "T999", "area_mismatch"),
        ("request.meter_ids", ["M010"], "request_scope"),
        ("policy.tenant_id", "ORG002", "tenant_mismatch"),
        ("policy.effective_to", "2020-12-01T00:00:00Z", "policy_interval"),
        ("snapshot.alarms.0.cleared_at", "2020-12-01T00:00:00Z", "alarm_interval"),
        ("snapshot.alarms.0.meter_ids", ["M001", "M001"], "duplicate_item"),
        ("snapshot.alarms.0.meter_ids", ["M999"], "alarm_scope"),
        ("snapshot.active_order_nodes", ["F999"], "unregistered_device"),
        ("snapshot.readings.0.voltage", None, "valid_voltage_required"),
        ("snapshot.readings.0.quality", "MISSING", "missing_has_value"),
        ("snapshot.readings.0.voltage", "0", "float_type"),
        ("snapshot.readings.0.meter_id", "M999", "unknown_meter"),
        ("snapshot.readings.1.sampled_at", "2026-12-18T10:00:02+08:00", "duplicate_reading"),
        ("snapshot.readings.1.sampled_at", "2027-01-01T00:00:00Z", "future_sample"),
        ("snapshot.devices.F01.ownership", "UNKNOWN", "unknown_verified"),
        ("snapshot.devices.F01.address_id", None, "address_pair"),
        ("snapshot.risk.complaint", "false", "bool_type"),
        ("snapshot.edge_refs.1", ["T001", "F01"], "invalid_topology"),
    ],
)
def test_reject_inconsistent_data(raw, field, value, code):
    obj = raw
    *parts, last = field.split(".")
    for part in parts:
        obj = obj[int(part) if part.isdigit() else part]
    obj[int(last) if last.isdigit() else last] = value
    with pytest.raises(ValidationError) as exc:
        Case.model_validate(raw)
    assert code in {e["type"] for e in exc.value.errors()}


def test_duplicate_business_keys(raw):
    raw["policy"]["clauses"].append(raw["policy"]["clauses"][0])
    raw["snapshot"]["alarms"].append(raw["snapshot"]["alarms"][0])
    with pytest.raises(ValidationError) as exc:
        Case.model_validate(raw)
    assert {e["type"] for e in exc.value.errors()} == {"duplicate_clause", "duplicate_alarm"}


@pytest.mark.parametrize("data", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}', b"not_json"])
def test_json_quality(data):
    with pytest.raises(DataFormatError):
        parse_json(data)


def test_no_silent_json_overwrite(client):
    res = client.post(
        "/api/v1/outage/tasks",
        content=b'{"event_id":"A","event_id":"B"}',
        headers={"Content-Type": "application/json"},
    )
    assert res.status_code == 422 and res.json()["code"] == "DUPLICATE_JSON_KEY"


def test_malformed_upstream_goes_manual(store, client):
    payload = json.loads((store.home / "request.json").read_bytes())
    client.post("/api/v1/outage/tasks", json=payload).raise_for_status()
    snap = store.home / "ORG001" / "T001.json"
    data = load_json(snap)
    data["readings"].append(data["readings"][0])
    snap.write_text(json.dumps(data), encoding="utf8")
    Runner(store).once()
    task = client.get("/api/v1/tasks/TASK001").json()
    assert task["status"] == "MANUAL_REQUIRED" and task["reason"] == "INVALID_SNAPSHOT_DATA"
    assert not {"draft", "dispatch"} & task.keys()


def test_bulk_reports_and_discrepancy(raw, tmp_path):
    path = tmp_path / "sample.json"
    raw["expected"]["affected_count"] = 4
    path.write_text(json.dumps(raw), encoding="utf8")
    assert inspect_file(path)["errors"][0]["code"] == "expectation_mismatch"
    assert check([path, path])[1]["errors"][-1]["code"] == "duplicate_case"


def test_contradictory_output():
    with pytest.raises(ValidationError, match="overlapping_groups"):
        DiagnosisResult(
            fault_type="SUSPECTED_SINGLE_USER_OUTAGE",
            affected_meters=["M001"],
            normal_meters=["M001"],
            unknown_meters=[],
            evidence_ids=["E001"],
            evidence_sufficient=True,
            uncertainty_reasons=[],
            protection_tags=[],
        )
    with pytest.raises(ValidationError, match="invalid_pass"):
        RuleCheckResult(
            decision="PASS",
            violations=[],
            requires_review=False,
            review_reason=None,
            rule_references=[],
            checked_version=1,
            policy_version="V1",
        )


def test_existing_example_stays_compatible():
    Snapshot.model_validate(load_json(ROOT.parents[1] / "examples" / "T001.json"))
    snap = fixtures()[0]
    assert Snapshot.model_validate_json(snap.model_dump_json()) == snap

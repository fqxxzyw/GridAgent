"""离线数据包。以包内 as_of 回放，无需数据库、网络、密钥或生产系统。"""

import argparse
import json
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, ValidationError, model_validator
from pydantic_core import PydanticCustomError

from .contracts import (
    ID,
    Contract,
    EventRequest,
    Fault,
    ImportFields,
    Instant,
    OutageRequest,
    Policy,
    Risk,
    Snapshot,
)
from .dataio import DataFormatError, load_json

VERSION = "1.0.0"


class Expectation(Contract):
    outcome: Literal["READY", "WAITING_REVIEW", "MANUAL_REQUIRED", "COMPLETED"]
    reason: ID | None
    fault_type: Fault | None
    suspected_node: ID | None
    affected_count: int = Field(ge=0, strict=True)
    risk_level: Risk | None


class Case(Contract):
    schema_version: Literal["1.0.0"]
    case_id: ID
    as_of: Instant
    request: EventRequest | OutageRequest | ImportFields
    snapshot: Snapshot
    policy: Policy
    expected: Expectation | None = None

    @model_validator(mode="after")
    def check_links(self) -> Self:
        s = self.snapshot
        if self.policy.tenant_id != s.tenant_id:
            raise PydanticCustomError("tenant_mismatch", "条款和快照来自不同租户")
        if self.request.area_id != s.area_id:
            raise PydanticCustomError("area_mismatch", "请求与快照的台区不一致")
        if isinstance(self.request, ImportFields):
            if self.request.device_id not in s.node_refs:
                raise PydanticCustomError("unknown_device", "导入设备不在拓扑中")
        elif not set(self.request.meter_ids) <= set(s.meters):
            raise PydanticCustomError("request_scope", "请求户表不在台区中")
        elif self.request.alarm_time > self.as_of:
            raise PydanticCustomError("future_event", "告警时间晚于回放基准时间")
        if any(r.sampled_at > self.as_of for r in s.readings) or any(
            d.sampled_at > self.as_of for d in s.devices.values()
        ):
            raise PydanticCustomError("future_sample", "采样时间晚于回放基准时间")
        if any((a.cleared_at or a.occurred_at) > self.as_of for a in s.alarms):
            raise PydanticCustomError("future_alarm", "历史告警记录晚于回放基准时间")
        return self


def replay(case: Case):
    from .assessment import GRAPH

    state = GRAPH.invoke(
        dict(
            request=case.request,
            snapshot=case.snapshot,
            policy=case.policy,
            now=case.as_of,
            draft_id="DRAFT001",
            version=1,
            evidence_ids=["E001", "E002", "E003", "E004"],
        ),
        {"recursion_limit": 40},
    )
    d = state.get("diagnosis")
    t = state.get("topology")
    draft = state.get("draft")
    return Expectation(
        outcome=state["outcome"],
        reason=state.get("reason"),
        fault_type=d.fault_type if d else None,
        suspected_node=t.suspected_node if t else None,
        affected_count=len(d.affected_meters) if d else 0,
        risk_level=draft.risk_level if draft else None,
    )


def inspect_file(path: Path):
    result = {"file": path.name, "valid": False}
    try:
        case = Case.model_validate(load_json(path))
        result["case_id"] = case.case_id
        actual = replay(case)
        result["actual"] = actual.model_dump(mode="json")
        if case.expected and case.expected != actual:
            result["errors"] = [
                {"code": "expectation_mismatch", "field": k, "expected": v}
                for k, v in case.expected.model_dump().items()
                if getattr(actual, k) != v
            ]
        else:
            result["valid"] = True
    except ValidationError as exc:
        result["errors"] = [
            {"field": ".".join(map(str, e["loc"])), "code": e["type"], "message": e["msg"]}
            for e in exc.errors(include_input=False, include_url=False)[:20]
        ]
    except DataFormatError as exc:
        result["errors"] = [{"code": exc.code}]
    except OSError:
        result["errors"] = [{"code": "READ_FAILED"}]
    return result


def check(paths):
    reports = []
    seen = set()
    for path in paths:
        result = inspect_file(path)
        key = result.get("case_id")
        if key and key in seen:
            result["valid"] = False
            result.setdefault("errors", []).append({"field": "case_id", "code": "duplicate_case"})
        if key:
            seen.add(key)
        reports.append(result)
    return reports


def main():
    parser = argparse.ArgumentParser(description="检查 JSON 数据包并按固定时间回放，不发单")
    parser.add_argument("path", nargs="?", type=Path, default=Path("data/v1/cases"))
    args = parser.parse_args()
    files = sorted(args.path.glob("*.json")) if args.path.is_dir() else [args.path]
    results = check(files)
    output = {"total": len(results), "passed": sum(r["valid"] for r in results), "results": results}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    if not files or output["passed"] != len(files):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

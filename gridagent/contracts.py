"""对外契约、权威快照和业务输出。未声明的输入字段一律拒绝。"""

import re
from datetime import UTC, datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

# 对外时间只接受含时区的 ISO 字符串；内部允许已感知时区的 datetime。
TIME_FORMAT = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})$"


def _check_time(value):
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not re.fullmatch(TIME_FORMAT, value):
        raise PydanticCustomError("time_format", "时间必须含日期、时分秒和时区")
    return value


def _utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("时间超出 UTC 表示范围") from exc


Instant = Annotated[
    AwareDatetime,
    BeforeValidator(_check_time),
    AfterValidator(_utc),
    Field(json_schema_extra={"pattern": TIME_FORMAT}),
]


def unique_items(values):
    if len(values) != len(set(values)):
        raise PydanticCustomError("duplicate_item", "集合中存在重复值")
    return values


ID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
Ownership = Literal["UTILITY", "CUSTOMER", "UNKNOWN"]
Fault = Literal[
    "SUSPECTED_MULTI_USER_OUTAGE",
    "SUSPECTED_SINGLE_USER_OUTAGE",
    "TRANSIENT_INTERRUPTION",
    "COMMUNICATION_FAILURE",
    "UNKNOWN",
]
Risk = Literal["LOW", "HIGH", "UNKNOWN"]
Status = Literal[
    "QUEUED",
    "RUNNING",
    "WAITING_REVIEW",
    "MANUAL_REQUIRED",
    "REJECTED",
    "DISPATCH_UNKNOWN",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]


UniqueIDs = Annotated[
    list[ID], AfterValidator(unique_items), Field(json_schema_extra={"uniqueItems": True})
]
EvidenceIDs = Annotated[UniqueIDs, Field(min_length=1)]
ProtectionTag = Literal["OVERCURRENT", "LEAKAGE"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class OutageRequest(Contract):
    event_id: ID
    area_id: ID
    meter_ids: UniqueIDs = Field(min_length=1, max_length=500)
    alarm_type: Literal["OUTAGE", "TRANSIENT", "VOLTAGE_ABNORMAL"]
    alarm_time: Instant

    @field_validator("meter_ids")
    @classmethod
    def unique(cls, ids):
        return sorted(ids)


class EventRequest(OutageRequest):
    source_event_id: ID


class TaskAccepted(Contract):
    task_id: ID
    status: Status


class ReviewRequest(Contract):
    version: int = Field(ge=1, strict=True)
    decision: Literal["APPROVE", "REJECT"]
    comment: str = Field(max_length=1000)


class QARequest(Contract):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    conversation_id: ID


class ImportFields(Contract):
    external_ref: ID
    area_id: ID
    device_id: ID
    fault_type: Name
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]


class Reading(Contract):
    meter_id: ID
    voltage: float | None = Field(ge=0, strict=True, description="电压，V。未知填 null，禁止补零。")
    current: float | None = Field(strict=True, description="电流，A。未采集填 null。")
    sampled_at: Instant
    quality: Literal["VALID", "INVALID", "MISSING"]
    online: bool = Field(strict=True)

    @model_validator(mode="after")
    def quality_matches_reading(self) -> Self:
        if self.quality == "MISSING" and (self.voltage is not None or self.current is not None):
            raise PydanticCustomError("missing_has_value", "缺测的电压和电流均应为空")
        if self.quality == "VALID" and self.voltage is None:
            raise PydanticCustomError("valid_voltage_required", "有效电压量测不能缺值")
        return self


class Alarm(Contract):
    alarm_id: ID
    type: Literal["OUTAGE", "RECOVERY", "COMMUNICATION_FAILURE", "OVERCURRENT", "LEAKAGE"]
    occurred_at: Instant
    cleared_at: Instant | None = None
    source: ID
    meter_ids: UniqueIDs = Field(min_length=1, max_length=50000)

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        if self.cleared_at is not None and self.cleared_at < self.occurred_at:
            raise PydanticCustomError("alarm_interval", "解除时间早于发生时间")
        return self


class Device(Contract):
    open_closed: Literal["OPEN", "CLOSED", "UNKNOWN"]
    quality: Literal["VALID", "INVALID"]
    sampled_at: Instant
    ownership: Ownership
    verified: bool = Field(strict=True)
    owner_org: ID | None
    assigned_team: ID | None
    version: ID
    standard_address: Name | None
    address_id: ID | None

    @model_validator(mode="after")
    def consistent_record(self) -> Self:
        if self.verified and self.ownership == "UNKNOWN":
            raise PydanticCustomError("unknown_verified", "未知产权不能标记为已核实")
        if (self.standard_address is None) != (self.address_id is None):
            raise PydanticCustomError("address_pair", "地址编码与标准地址应同时提供或同时为空")
        return self


class RiskFlags(Contract):
    important_user: bool | None = Field(strict=True)
    complaint: bool | None = Field(strict=True)
    plan_adjustment: bool | None = Field(strict=True)


class Snapshot(Contract):
    tenant_id: ID
    area_id: ID
    topology_version: ID
    root_ids: UniqueIDs = Field(min_length=1)
    node_refs: UniqueIDs = Field(min_length=1, max_length=50000)
    edge_refs: list[tuple[ID, ID]] = Field(max_length=50000)
    meters: UniqueIDs = Field(min_length=1, max_length=50000)
    readings: list[Reading]
    alarms: list[Alarm]
    devices: dict[ID, Device]
    risk: RiskFlags
    active_order_nodes: UniqueIDs

    @model_validator(mode="after")
    def references(self) -> Self:
        from .topology import Forest, InvalidTree

        try:
            tree = Forest(self)
        except InvalidTree as exc:
            raise PydanticCustomError(
                "invalid_topology", "拓扑错误 {reason}", {"reason": str(exc)}
            ) from exc
        if (
            not set(self.devices) <= tree.depth.keys()
            or not set(self.active_order_nodes) <= tree.depth.keys()
        ):
            raise PydanticCustomError("unregistered_device", "设备档案或活动工单引用了未知节点")
        seen = set()
        for i, r in enumerate(self.readings):
            key = (r.meter_id, r.sampled_at)
            if r.meter_id not in tree.meters:
                raise PydanticCustomError(
                    "unknown_meter", "readings[{index}] 对应户表不在台区", {"index": i}
                )
            if key in seen:
                raise PydanticCustomError(
                    "duplicate_reading", "readings[{index}] 同一户表、时刻已有量测", {"index": i}
                )
            seen.add(key)
        alarm_ids = set()
        for i, a in enumerate(self.alarms):
            if not set(a.meter_ids) <= tree.meters:
                raise PydanticCustomError(
                    "alarm_scope", "alarms[{index}] 涉及台区外户表", {"index": i}
                )
            if a.alarm_id in alarm_ids:
                raise PydanticCustomError(
                    "duplicate_alarm", "alarms[{index}] 告警编号重复", {"index": i}
                )
            alarm_ids.add(a.alarm_id)
        return self


class Clause(Contract):
    doc_id: ID
    clause_id: ID
    page: int = Field(ge=1, strict=True)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]
    keywords: Annotated[list[Name], AfterValidator(unique_items)]
    scope: Literal["DISPATCH", "QA"]


class Policy(Contract):
    tenant_id: ID
    policy_version: ID
    effective_from: Instant
    effective_to: Instant
    clauses: list[Clause]

    @model_validator(mode="after")
    def check_version(self) -> Self:
        if self.effective_from >= self.effective_to:
            raise PydanticCustomError("policy_interval", "规程生效时间应早于失效时间")
        keys = {(c.doc_id, c.clause_id) for c in self.clauses}
        if len(keys) != len(self.clauses):
            raise PydanticCustomError(
                "duplicate_clause", "同一规程版本内的文档号和条款号组合不能重复"
            )
        return self

    def active(self, now):
        return self.effective_from <= now < self.effective_to


class DiagnosisResult(Contract):
    fault_type: Fault
    affected_meters: UniqueIDs
    normal_meters: UniqueIDs
    unknown_meters: UniqueIDs
    evidence_ids: EvidenceIDs
    evidence_sufficient: bool = Field(strict=True)
    uncertainty_reasons: list[str]
    protection_tags: Annotated[list[ProtectionTag], AfterValidator(unique_items)]

    @model_validator(mode="after")
    def consistent_diagnosis(self) -> Self:
        affected, normal, unknown = map(
            set, (self.affected_meters, self.normal_meters, self.unknown_meters)
        )
        if affected & normal or affected & unknown or normal & unknown:
            raise PydanticCustomError("overlapping_groups", "异常、正常和未知户表集合必须互斥")
        if (
            self.fault_type == "SUSPECTED_SINGLE_USER_OUTAGE"
            and len(affected) != 1
            or self.fault_type == "SUSPECTED_MULTI_USER_OUTAGE"
            and len(affected) < 2
        ):
            raise PydanticCustomError("fault_count", "归因与已确认异常户数不符")
        if self.evidence_sufficient != (self.fault_type != "UNKNOWN") or (
            not self.evidence_sufficient and not self.uncertainty_reasons
        ):
            raise PydanticCustomError("evidence_state", "归因、证据充分性和不确定原因不一致")
        return self


class TopologyResult(Contract):
    common_ancestor: ID | None
    suspected_node: ID | None
    topology_version: ID
    ownership: Ownership
    ownership_verified: bool = Field(strict=True)
    standard_address: Name | None
    assigned_team: ID | None
    evidence_ids: EvidenceIDs
    uncertainty_reasons: list[str]


class WorkOrderDraft(Contract):
    draft_id: ID
    version: int = Field(ge=1, strict=True)
    event_id: ID
    area_id: ID
    fault_type: Literal["SUSPECTED_SINGLE_USER_OUTAGE", "SUSPECTED_MULTI_USER_OUTAGE"]
    suspected_node: ID
    ownership: Ownership
    address: Name
    affected_count: int = Field(ge=1, strict=True)
    assigned_team: ID
    risk_level: Risk
    description: str = Field(min_length=1, max_length=500)
    evidence_ids: EvidenceIDs

    @model_validator(mode="after")
    def validate_count(self) -> Self:
        if (self.fault_type == "SUSPECTED_SINGLE_USER_OUTAGE") != (self.affected_count == 1):
            raise PydanticCustomError("draft_count", "工单故障分类与影响户数不一致")
        if self.ownership != "UTILITY":
            raise PydanticCustomError("draft_ownership", "只有供电单位产权可进入抢修草稿")
        return self


class RuleCheckResult(Contract):
    decision: Literal["PASS", "REVISE", "MANUAL"]
    violations: list[str]
    requires_review: bool = Field(strict=True)
    review_reason: str | None
    rule_references: list[str]
    checked_version: int = Field(ge=1, strict=True)
    policy_version: ID

    @model_validator(mode="after")
    def validate_decision(self) -> Self:
        if self.decision == "PASS" and (self.violations or not self.rule_references):
            raise PydanticCustomError("invalid_pass", "通过核验需要有效条款且不能有违规项")
        if self.decision != "PASS" and not self.violations:
            raise PydanticCustomError("missing_violation", "核验未通过需给出原因")
        if self.requires_review != bool(self.review_reason):
            raise PydanticCustomError("review_reason", "审核标志与审核原因必须一致")
        return self

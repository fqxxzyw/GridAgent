"""基于现行 Pydantic 契约生成字段字典和可移植 Schema。"""

import json
from pathlib import Path

from . import contracts as c
from .datasets import VERSION, Case, Expectation

MODELS = {
    Case: "离线回放包",
    Expectation: "预期研判结果",
    c.OutageRequest: "人工研判请求",
    c.EventRequest: "来源告警请求",
    c.ImportFields: "工单导入行",
    c.Snapshot: "台区快照",
    c.Reading: "户表量测",
    c.Alarm: "历史告警",
    c.Device: "设备档案与开关状态",
    c.RiskFlags: "业务风险标记",
    c.Policy: "规程发布版本",
    c.Clause: "规程条款",
    c.DiagnosisResult: "停电归因",
    c.TopologyResult: "拓扑与责任判定",
    c.WorkOrderDraft: "工单草稿",
    c.RuleCheckResult: "工单核验",
    c.TaskAccepted: "任务受理响应",
    c.ReviewRequest: "工单审核请求",
    c.QARequest: "问答请求",
}
LABELS = {
    "schema_version": "数据契约版本，与业务版本分别维护",
    "case_id": "数据包编号，批次内唯一",
    "as_of": "回放基准时间",
    "request": "三种业务输入之一，不含身份授权",
    "snapshot": "同一时点的台区数据",
    "policy": "该租户的规程版本",
    "expected": "人工给定的验收预期，省略时只运行校验与回放",
    "outcome": "图的出口，READY 只代表可进入下一道派单检查",
    "reason": "停止或不派单的原因码，无原因填 null",
    "event_id": "业务事件号，跨修订保持稳定",
    "area_id": "台区编码，必须在当前租户的授权范围内",
    "meter_ids": "目标户表号集合，不含重复项",
    "alarm_type": "接入告警类型，与归因结果分开记录",
    "alarm_time": "来源告警发生时间，须含时区",
    "source_event_id": "来源记录号，按租户与台区去重",
    "external_ref": "导入来源单号，映射到事件号",
    "device_id": "导入方申报的设备号，需在台区拓扑内复核",
    "fault_type": "研判分类，不能作为现场确诊结论",
    "description": "工单描述，不能覆盖权威资产字段",
    "tenant_id": "供电单位编码，由可信身份或受控快照提供",
    "topology_version": "当前供电关系版本",
    "root_ids": "供电树根节点编码集合",
    "node_refs": "当前版本的所有节点编码",
    "edge_refs": "有效供电边，每项为 [上游节点, 下游节点]",
    "meters": "台区户表目录，户表必须是叶节点",
    "readings": "原始量测列表，单户表每时刻最多一条",
    "alarms": "历史告警列表，缺少记录时不得推断失压",
    "devices": "以设备号为键的档案映射，允许缺档，缺档时禁止派单",
    "risk": "三个风险事实，逐项保留未知值",
    "active_order_nodes": "已有活动工单的节点编号集合",
    "meter_id": "户表编码，保留前导零",
    "sampled_at": "采集时刻，不用入库时间代替",
    "quality": "上游数据质量标志",
    "online": "通信在线状态，离线不等于断电",
    "alarm_id": "当前台区快照内唯一的告警编号",
    "type": "历史告警类别",
    "occurred_at": "告警发生时间",
    "cleared_at": "告警解除时间，未解除为空",
    "source": "权威来源系统编码",
    "open_closed": "设备开关状态",
    "ownership": "产权类别，不能根据设备名称推断",
    "verified": "产权是否已核实",
    "owner_org": "权属单位编码",
    "assigned_team": "责任班组号，来自设备档案",
    "version": "版本号",
    "standard_address": "权威标准地址文本",
    "address_id": "标准地址编码，与地址文本成对出现",
    "important_user": "是否涉及重要用户",
    "complaint": "是否有投诉风险标记",
    "plan_adjustment": "是否涉及计划调整",
    "policy_version": "规程版本号",
    "effective_from": "生效时刻，包含该时刻",
    "effective_to": "失效时刻，不含该时刻",
    "clauses": "同版本的规程条款集合",
    "doc_id": "文档编号",
    "clause_id": "条款编号，在同版本、同文档内唯一",
    "page": "来源页码，从 1 开始",
    "text": "规程原文",
    "keywords": "只读检索关键词",
    "scope": "适用业务范围，问答条款不能用于派单放行",
    "affected_meters": "本事件内有异常量测证据的户表，去重",
    "normal_meters": "快照中有正常量测证据的户表",
    "unknown_meters": "快照中无法确定状态的户表",
    "evidence_ids": "证据引用，按租户与任务回查",
    "evidence_sufficient": "证据是否充分",
    "uncertainty_reasons": "不确定原因码，可为空列表",
    "protection_tags": "有保护告警支持的附加标签",
    "common_ancestor": "共同上游节点，仅用于缩小核查范围",
    "suspected_node": "通过反证与产权核验的候选设备",
    "ownership_verified": "产权核验状态",
    "draft_id": "工单草稿编号",
    "address": "从设备标准地址复制的工单地址",
    "affected_count": "已确认异常户表数量，单位为户",
    "risk_level": "风险分级，UNKNOWN 不放行",
    "decision": "当前阶段的决策代码",
    "violations": "核验不通过的原因码",
    "requires_review": "是否需独立人员审核",
    "review_reason": "需要人审的具体标记",
    "rule_references": "规程引用，格式为文档号/条款号",
    "checked_version": "本次核验的草稿版本",
    "task_id": "内部业务任务号，与外部工单号分开",
    "status": "业务任务状态",
    "comment": "审核意见",
    "query": "用户问题，仅供只读检索",
    "conversation_id": "会话编号，不能代替身份",
}
SPECIAL = {
    ("ImportFields", "fault_type"): "导入方申报的类型，OUTAGE 或与研判分类相同才能继续，其他转人工",
    ("Device", "version"): "设备权属档案版本编码",
    ("WorkOrderDraft", "version"): "从 1 开始的草稿版本",
    ("ReviewRequest", "version"): "本次批准或拒绝的草稿版本",
    ("Alarm", "meter_ids"): "此条历史告警关联的户表",
    ("ReviewRequest", "decision"): "审核员对指定草稿版本的决定",
    ("RuleCheckResult", "decision"): "白盒核验结果，PASS 仍需落实风险审批要求",
}


def shape(s):
    if "anyOf" in s:
        return " / ".join(shape(t) for t in s["anyOf"])
    if "$ref" in s:
        return s["$ref"].split("/")[-1]
    if "const" in s:
        return str(s["const"])
    if "enum" in s:
        return "、".join(s["enum"])
    typ = s.get("format", s.get("type", ""))
    if typ == "array":
        if "prefixItems" in s:
            return "[上游ID, 下游ID]"
        typ = "列表(" + shape(s["items"]) + ")"
    if typ == "object":
        typ = "设备ID → Device"
    if s.get("pattern") == c.ID.__metadata__[0].pattern:
        typ = "ID"
    for key, label in (
        ("minLength", "最短"),
        ("maxLength", "最长"),
        ("minimum", "≥"),
        ("minItems", "最少"),
        ("maxItems", "最多"),
    ):
        if key in s:
            typ += f" {label}{s[key]}"
    if s.get("uniqueItems"):
        typ += " 去重"
    return typ


def render():
    docs = [
        "# GridAgent 字段字典 · " + VERSION,
        "",
        "本表由 Python 模型自动生成。必填表示键不可缺失，类型含 null 表示允许显式空值。ID 为 1–64 位 ASCII 字母、数字、下划线或连字符，区分大小写。时间使用带时区的 ISO 8601，统一转换为 UTC。跨字段检查见 [规范说明](README.md)。",
        "",
    ]
    files = {}
    for model, title in MODELS.items():
        name = model.__name__
        spec = model.model_json_schema()
        spec["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        spec["description"] = title
        docs.extend(
            [
                f"## {title} · [{name}](schema/{name}.json)",
                "",
                "| 字段 | 必填 | 类型与限制 | 业务含义 |",
                "|---|---|---|---|",
            ]
        )
        for key, field in spec["properties"].items():
            label = field.get("description") or SPECIAL.get((name, key)) or LABELS[key]
            field["description"] = label
            required = "是" if key in spec.get("required", []) else "否"
            docs.append(f"| `{key}` | {required} | {shape(field)} | {label} |")
        docs.append("")
        files[f"schema/{name}.json"] = json.dumps(spec, ensure_ascii=False, indent=2) + "\n"
    files["字段字典.md"] = "\n".join(docs)
    return files


def main():
    root = Path("data/v1")
    for name, body in render().items():
        dest = root / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_text(body, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()

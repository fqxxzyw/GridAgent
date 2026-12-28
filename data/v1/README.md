# 配网研判数据规范 v1.0.0

本版将一个完整停电事件整理成可以离线校验和重放的合成数据包。版本号表示**数据结构**，业务流程仍沿用 GridAgent v3.0。样例没有真实客户信息。全部回放只运行研判图，不读写业务数据库，不启动服务，不调用模型，不派单。

先打开 [EVT001 基准包](cases/01-normal_auto.json) 对照 [字段字典](字段字典.md)。横向比较各场景可打开 [预期结果表](tables/expectations.csv)。正式接口仍只接收 [请求字段](schema/OutageRequest.json)，不能将包含产权、规程和风险的整个离线包上传为业务请求。

## 一、从一条告警读到候选设备

| 环节 | EVT001 样例 | 约束 |
|---|---|---|
| 输入时间 | 北京时间 2026-12-18 10:00:00，存为 02:00:00Z | 记录实际来源时刻，不能用导入时刻覆盖 |
| 回放时点 | 02:00:12Z | 固定在 as_of 评估数据新鲜度和规程有效期 |
| 目标户 | M001、M002、M003 | 来自事件，不根据设备下的全部户数估算 |
| 量测 | 三户在 02:00:02Z、02:00:10Z 读数均为 0 V | 同一台区同一户表同一时刻只允许一条 |
| 正常观测 | M004 为 221/220 V，M005 为 219/220 V | 来自另一分支。若候选下有正常户，转人工 |
| 归因 | SUSPECTED_MULTI_USER_OUTAGE | 告警类别 OUTAGE 与研判分类分别保存 |
| 拓扑 | T001 → F01 → B01/B02 → 三个目标户 | 共同祖先 F01 是核查候选，物理原因仍待验证 |
| 档案 | 供电单位产权、TEAM007、ADDR001 | 标准地址和班组必须从权威记录读取 |
| 结果 | READY，3 户，LOW | 表示可以继续做派单前复核，不能当成已发单回执 |

## 二、统一约定

- 编码始终为文本，大小写敏感，保留前导零。空字符串、空白字符串、字符串形式的数字均不能替代数字或空值。ID 只用英文、数字、下划线、连字符。
- 时间使用带时区的 ISO 8601，精度最多微秒。接受 `2026-12-18T10:00:00+08:00` 或等价的 UTC 时间，输出统一为 `Z`。拒绝无时区时间和数字时间戳。历史记录不能晚于 as_of。规程有效区间为左闭右开。
- JSON 采用 UTF-8。重复键、非有限数、未声明字段均不接受。必填与可空分开定义，例如电流 current 必填但未采集可以明确填 null。不得从空值、离线或采集失败推断失压。
- voltage 使用伏特，current 使用安培。VALID 必须有有效的非负电压，INVALID 可保留异常原始数值但不能进入有效判断，MISSING 下两项均为 null。布尔值只能写 true 或 false。未核实的风险用 null 表示，不能默认为 false。
- 地址编码与标准地址同时存在或同时为空。产权 UNKNOWN 不能标记 verified=true。允许档案缺失以复现补查场景，但不能把缺失档案当成可派单资产。
- 旧项目中的 `alarm_type` 是入口类型，`Alarm.type` 是历史告警类型，`DiagnosisResult.fault_type` 是研判结果。Excel 中的 fault_type 是来源方的申报值，不能覆盖研判结果。过流、漏电只能作为有保护告警支持的附加标签。
- 每个数据包只有一个台区和一个参考时点。风险标记作用于本次事件，不能将其当成所有事件共享的设备属性。真实业务范围由服务端身份确定，样例中的 ORG001 仅用于回放。
- 所有阈值均为本地演示口径，不能用于电气安全判断、现场操作或设备控制。

## 三、关系表与主键

[JSON 数据包](cases) 是样例来源，[CSV](tables) 为展开后的核对表。CSV 使用 UTF-8 BOM，空值为 `\N`，布尔值小写。按文本导入 ID 列。所有表的关联都应带上 **case_id 和 tenant_id**。不同案例可复用 T001、M001、A001 等编码，不能直接拼成连续生产历史。

| 文件 | 每行代表什么 | 在案例、租户之内的定位字段 |
|---|---|---|
| [cases](tables/cases.csv) | 一次独立的回放 | 每个 case_id 只有一条 |
| [outage_events](tables/outage_events.csv) | 人工请求或来源事件 | event_id，自动接入还需 source_event_id |
| [imports](tables/imports.csv) | Excel 原始业务行 | external_ref 对应 event_id |
| [event_meters](tables/event_meters.csv) | 事件与目标户关联 | event_id + meter_id |
| [nodes](tables/nodes.csv) | 当前拓扑节点 | area_id + topology_version + node_id |
| [edges](tables/edges.csv) | 有效供电边 | area_id + topology_version + child_id，每个子节点至多一个父节点 |
| [devices](tables/devices.csv) | 候选资产的状态、产权及标准地址 | area_id + topology_version + device_id |
| [readings](tables/readings.csv) | 一个量测时点 | area_id + meter_id + sampled_at |
| [alarms](tables/alarms.csv) | 一条历史告警 | area_id + alarm_id |
| [alarm_meters](tables/alarm_meters.csv) | 告警关联户表 | area_id + alarm_id + meter_id |
| [risks](tables/risks.csv) | 本次事件的三项风险事实 | event_id |
| [policies](tables/policies.csv) | 一个策略版本 | policy_version |
| [clauses](tables/clauses.csv) | 一条适用条款 | policy_version + doc_id + clause_id |
| [keywords](tables/keywords.csv) | 条款的一个检索词 | 条款定位字段 + keyword |
| [expectations](tables/expectations.csv) | 事先给定的验收预期 | event_id，与实际代码输出分开 |

正式任务还有 revision、task_id、evidence_id、draft_id、version 和 dispatch_key，不能从案例号推导。业务表的实际约束见 [schema.sql](../../gridagent/schema.sql)。本地库中的 created_at、due 等内部调度时间仍为 Unix 秒，不属于外部数据交换契约。

## 四、校验和回放

在项目根目录运行。自定义数据可复制一份 JSON 到独立目录，去掉 expected 即可仅查看研判结果。保留 expected 时会逐项检查出口、原因码、分类、候选设备、影响户数和风险。

```powershell
uv run --locked python -m gridagent.datasets
uv run --locked python -m gridagent.datasets data/v1/cases/01-normal_auto.json
uv run --locked python -m pytest tests/test_data_contracts.py tests/test_data_tables.py -q
```

目录模式逐个校验同层 JSON，单条校验错误会保留文件名、字段路径和原因码，继续检查其他文件。若没有输入文件、有结构错误、案例编号重复或验收预期不匹配，进程返回 1。**数据合规与准许派单是两个不同维度**。例如 [缺测](cases/14-missing_reading.json) 的数值确实为空，数据符合规范，但证据不足，应当转人工。把缺测改成 0 且保留 MISSING 则属于数据错误。

| 类别 | 示例 | 处理 |
|---|---|---|
| 格式错误 | DUPLICATE_JSON_KEY、time_format、missing_has_value | 拒绝此包，保留原始来源待修复 |
| 关联错误 | tenant_mismatch、unknown_meter、duplicate_reading、invalid_topology | 拒绝混用或覆盖，按索引检查来源 |
| 业务证据不足 | 量测过期、产权未核实、重要用户标记缺失 | 数据可回放，研判转人工 |
| 有效但无须派单 | 通信故障、闪断已恢复 | COMPLETED，无派单动作 |
| 验收不符 | expectation_mismatch | 对照实际结果和预期，不自动重写标签 |

## 五、维护

[Python 契约](../../gridagent/contracts.py) 与 [离线包校验器](../../gridagent/datasets.py) 是字段与约束的实现入口。JSON Schema 提供静态检查，跨对象外键、拓扑环路、时间窗口和业务反证由 Python 完成。修改契约后运行下列命令重新生成字典与派生表。不会覆盖 cases 目录的人工预期。

```powershell
uv run --locked python -m gridagent.catalog
uv run --locked python -m gridagent.sample_tables
```

字段新增应优先使用可选字段并补兼容测试。删除、重命名、单位变化、含义改变或将原先可空的字段改为必填，需要单独升级主版本并保留历史回放样例。

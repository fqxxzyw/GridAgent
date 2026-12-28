# GridAgent · 配网停电研判与工单协同

这是一个用 Python 3.11 复现 GridAgent v3.0 业务流程的本地工程。输入是有时间戳的合成量测、告警、有效拓扑、设备档案和演示条款。输出包括归因、候选范围、证据、审核记录和模拟工单回执。系统没有电网控制接口，也没有连接任何生产派单平台。

**100 台区与 2 万户表**　[业务样例与 MySQL 连接说明](data/规模数据说明.md) · [常用 SQL](data/常用查询.sql) · [50 个事件的研判与工单](data/scale/tables/event_trace.csv) · [完整 SQLite](data/scale/gridagent.sqlite3)。规模数据由 Python 生成，包含 192 万条日曲线量测和 2 万条补采。API、控制台和 Worker 可共享同一 MySQL 演练空间。

**Windows 一键启动**　双击项目根目录的 [启动前端.bat](启动前端.bat)。使用本机已有配置和数据，自动检查 Docker Desktop、项目 MySQL、后端 8000 和控制台 8010，服务就绪后打开浏览器。重复运行会复用健康服务。控制台仍可手动推进 Worker。

**MySQL 全流程**　[启动、操作与故障恢复](data/MySQL运行指南.md) · [实跑的 50 条验收记录](data/MySQL验收明细.csv) · [运行记录查询](data/MySQL流程查询.sql)。在本机执行 `uv run --locked --extra mysql python -m gridagent console --backend mysql --port 8010`，打开 [MySQL 控制台](http://127.0.0.1:8010/)。首次使用请按指南初始化。

**先核对数据**。查看 [数据规范 v1.0.0](data/v1/README.md)、[字段字典](data/v1/字段字典.md) 和 [15 组案例的预期结果](data/v1/tables/expectations.csv)。执行 `uv run --locked python -m gridagent.datasets` 可离线复核全部案例，无须启动数据库或服务。

**先看一次完整结果**。在项目根目录打开 PowerShell，执行以下命令。已安装 uv 的机器会根据锁文件创建或复用虚拟环境。

```powershell
uv sync --locked
uv run --locked python -m gridagent demo
uv run --locked python -m pytest -q
uv run --locked ruff check gridagent tests
```

也可以直接使用现有虚拟环境执行 `.\.venv\Scripts\python.exe -m gridagent demo`。演示使用临时目录，结束后关闭数据库、回收文件。固定案例中 M001 至 M003 连续失压，M004、M005 在另一分支正常。预期为 **EVT001 → TASK001 → F01 → TEAM007 → DRAFT001 v1 → WO001**。F01 是现场核查候选，WO001 是模拟回执。

[学习资料入口](学习资料/README.md) · [字段及接口契约](学习资料/工程实训/字段与接口.md) · [故障演练](学习资料/工程实训/故障演练.md)

## 使用临时 SQLite 交互控制台

在项目根目录执行 `uv run --locked python -m gridagent console --port 8010`，浏览器打开 [本地控制台](http://127.0.0.1:8010/)。控制台自带临时数据和单步执行器，无须另启 worker。选择场景、提交任务，再点推进按钮观察任务、草稿和回执。高风险场景用 U001 提交，切换到 U002 审核，再推进。每轮独立演练前可以重置，退出控制台后临时目录回收。控制台只接收本机请求，专用演练接口不会在下方持久 API 服务上注册。

可选的 [DeepSeek 适配器](gridagent/llm.py) 仅用于问答文字和任务摘要。默认不提供密钥，模型不可用时返回条款原文或确定性摘要。设置 `DEEPSEEK_API_KEY` 或在控制台临时填入密钥会启用外部请求，可能产生费用并发送问题、条款或摘要信息。仅使用可对外发送的合成数据。服务地址由启动时的配置固定，页面不能临时修改已有凭据的发送位置。测试中不访问真实模型。

## 以服务方式运行

建议分别打开三个 PowerShell 窗口，工作目录都设为此项目根目录。第一个窗口初始化本地环境并启动 API。

```powershell
uv run --locked python -m gridagent init
uv run --locked python -m gridagent api
```

第二个窗口启动单独的 runner。它包含 8 个研判线程和 1 个导入线程。按 Ctrl+C 后停止取新任务，等待当前任务退出。

```powershell
uv run --locked python -m gridagent worker
```

第三个窗口在第一次试用时刷新合成数据时间，提交一笔人工研判。演示数据会过期，刷新命令会覆盖演示的 T001 快照、演示条款和请求样例，**仅在演示目录使用**。已受理的同一事件不可改写。

```powershell
uv run --locked python -m gridagent seed
$token = uv run --locked python -m gridagent token --user U001
$headers = @{ Authorization = "Bearer $token"; "Idempotency-Key" = "outage-EVT001-request-01" }
$base = "http://127.0.0.1:8000/api/v1"
$body = Get-Content -Raw -Encoding UTF8 .runtime/request.json
$job = Invoke-RestMethod -Method Post -Uri "$base/outage/tasks" -Headers $headers -Body $body -ContentType "application/json"
Invoke-RestMethod -Uri "$base/tasks/$($job.task_id)" -Headers $headers | ConvertTo-Json -Depth 10
```

[交互文档](http://127.0.0.1:8000/docs) 中点击 Authorize 输入本地签发的令牌。受理只返回 202，查询时仍在排队可以稍后再读。要重做整个案例，直接运行 `demo` 即可。需要保留多个独立场景时，给所有命令使用同一个新目录参数，例如 `python -m gridagent --home .runtime/high init`。已有目录不会因 init 再次执行而清空任务或恢复已撤销的授权。

## 代码阅读路线

| 环节 | 源码 | 关注点 |
|---|---|---|
| 入口与权限 | [api.py](gridagent/api.py) · [access.py](gridagent/access.py) · [contracts.py](gridagent/contracts.py) | 体积、限流、验签、类型、权限版本、台区范围 |
| 业务受理 | [service.py](gridagent/service.py) · [schema.sql](gridagent/schema.sql) · [db.py](gridagent/db.py) | 受理、来源去重、版本合并、审核与事务 |
| 研判 | [assessment.py](gridagent/assessment.py) · [topology.py](gridagent/topology.py) | LangGraph 条件分支、LCA、产权、风险、白盒核验 |
| 执行与外部调用 | [runner.py](gridagent/runner.py) · [adapters.py](gridagent/adapters.py) | 领取、续租、证据留存、派单前复核、超时对账 |
| 回执跟进 | [aftercare.py](gridagent/aftercare.py) · [运维说明](学习资料/工程实训/对账与归档.md) | 人工对账、复电证据、范围释放、事件重放拦截 |
| 其他入口 | [imports.py](gridagent/imports.py) · [qa.py](gridagent/qa.py) | XLSX 逐行事务、只读问答、引用或拒答 |
| 初始化与自测 | [demo.py](gridagent/demo.py) · [tests](tests) | 合成数据、测试密钥、故障注入、并发测试 |

## 运行边界和设计选择

- 原始输入是教材与演示文件。以 v3.0 字段为主，采用可重放的确定性流程。演示电压阈值、正常观测区间 200–240 V、开关状态要求、策略文字仅用于这组数据，不能当作现场安全标准。系统不提供开合闸、抢修操作指导或物理故障确诊。
- 默认离线模式使用 SQLite WAL 和短事务保存业务状态。指定 `--backend mysql` 后业务状态与模拟回执写入 MySQL 的不同事务。独立模拟工单库支持按业务键幂等提交、查单。人工审核挂起点在业务库，LangGraph 只运行可重复计算的部分。进程退出后从业务记录恢复，未提交的纯计算会重新执行。
- 为便于离线运行，使用只读 JSON、模板描述和关键词引用。未部署模型、A2A、MCP、Redis、Milvus、Nginx、统一身份平台。没有框架级逐节点 checkpoint、自动修订模型文案、刷新令牌轮换或分布式限流。这里的审批只处理 v1，事实或版本变化需人工复核。
- 只对模拟的停电类导入单生成草稿。未知类型、缺少实时证据、同一处置范围已存在未拒绝意图均转人工。已确认工单占用处置范围，直到有权限的人员依据复电记录完成本地归档。对接真实系统前还需实现真实工单关单和现场回执同步。任务为 MANUAL_REQUIRED 时不要通过更换请求键绕开拦截。
- 所有本地运行文件默认在 `.runtime`。演示私钥由本机生成，不得用于生产或提交版本库。API 监听回环地址，不能把开发环境直接暴露到公网。演示未实现数据保留策略、密钥托管、跨机容灾和正式压测。上线前需对接组织授权及权威业务系统，完成规则审定、容量验证和故障演练。

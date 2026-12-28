# GridAgent · MySQL 业务日回放

[本机控制台](http://127.0.0.1:8010/) · [独立 API 文档](http://127.0.0.1:8000/docs) · [实跑验收明细](MySQL验收明细.csv) · [运行记录查询](MySQL流程查询.sql)

## 直接体验

本机两个服务连接 `127.0.0.1:13316/gridagent`，使用同一个 `rt` 演练空间。独立 API 不开放控制台签发 JWT、故障注入等演练接口。控制台只供可信本机使用，可切换演示用户，请勿转发端口。当前按按钮推进队列，便于观察每个阶段。

|台区与告警|本次交付时的记录|核对方式|
|---|---|---|
|T001 / EVT001|TASK001、WO001|网关已建单但响应超时。查单一次后确认，可看事件时间线。|
|T002 / EVT004|TASK002、WO002|20 户失压，计划调整触发高风险审核，U002 批准。|
|T048 / EVT025|TASK003|审核驳回，未产生回执。|
|T075 / EVT037|TASK004、DRAFT004|保留待审核，尚未派单。|

1. 进入「任务与人工审核」，点 TASK004。确认台区 T075、风险原因和核查设备。切换左侧用户为 U002，选择批准或驳回，填入意见并提交。
2. 批准后点击「推进 Worker」。系统重新读取证据、检查审批和权限，确认后在「工单与批量导入」查回执。驳回后任务停止。
3. 体验新事件时切回 U001。选择 T003，点击「开始研判」，再推进 Worker。若有多个任务，Worker 按队列顺序领取。T004 是无告警对照，T015 是通信中断，T025 包含分支下正常户反证。
4. 在总览选择户表看 96 点量测。图中只显示部分户表，后台研判使用该台区的全量户表。业务日冻结在各台区的 as_of，不会自动变成复电快照。缺少真实恢复证据时会拦截归档。

## 重启或部署到另一台机器

从工程根目录启动。当前机器已初始化。Docker Desktop 启动后，若容器停止可执行 `docker start gridagent-mysql-1`。若使用另一台机器，先按 [数据说明](规模数据说明.md) 将数据装入专用本机 MySQL 8。连接配置默认读取 `.runtime/cluster/stack.env`，可用 `--env` 指定文件。不要把密钥、数据库密码或令牌提交到源码库。

```powershell
uv sync --locked --extra mysql
.\.venv\Scripts\python.exe -m gridagent init --backend mysql
```

以下命令各在一个终端执行。服务已运行时请勿重复占用同一端口。

```powershell
.\.venv\Scripts\python.exe -m gridagent api --backend mysql --port 8000
.\.venv\Scripts\python.exe -m gridagent console --backend mysql --port 8010
```

需要自动消费时，在第三个终端执行 `.\.venv\Scripts\python.exe -m gridagent worker --backend mysql`。退出用 Ctrl+C。需要单步故障注入时，先停止自动 Worker。也可运行 `.\.venv\Scripts\python.exe -m gridagent once --backend mysql` 推进一个批次和一个任务。自动消费后在控制台点「刷新状态」。

通过 `GET /health` 核对 backend 和 workspace。每个命令都要指定 `--backend mysql`，省略后保留旧的 SQLite 模式。新一轮演练可在 init、api、console、worker、token 上统一加 `--workspace lab2`，使用独立数据表和本地演示密钥。名称使用小写字母开头，限 16 位字母或数字，保留名 sim 禁用。重复初始化不会清空任务或重置已撤销的权限。

## 通过独立 API 受理

以下示例将 T003 的告警组提交给队列。调用后推进一次 Worker，再取任务详情。已有同一事件时会返回现有任务。

```powershell
$jwt = .\.venv\Scripts\python.exe -m gridagent token --backend mysql --user U001
$headers = @{ Authorization = "Bearer $jwt"; 'Idempotency-Key' = 'gridagent-evt002-replay' }
$base = 'http://127.0.0.1:8000/api/v1'
$task = Invoke-RestMethod -Method Post -Uri "$base/alarms/EVT002/tasks" -Headers $headers
.\.venv\Scripts\python.exe -m gridagent once --backend mysql
Invoke-RestMethod -Uri "$base/tasks/$($task.task_id)" -Headers $headers
```

|接口，均位于 /api/v1|用途|
|---|---|
|GET /areas、GET /areas/{area_id}|按权限查询台区、原始快照及可受理的请求体。正常台区 request 为空。|
|GET /meters/{meter_id}/history|供电路径和全天量测。|
|POST /alarms/{event_id}/tasks|由服务端从同台区、同事件、60 秒内的 AMI 报文构造研判请求。|
|POST /outage/tasks、POST /events|兼容人工受理和自动接入。MySQL 回放模式使用完整告警组，自动接入需 INGEST 及唯一 source_event_id。|
|GET /tasks/{task_id}、GET /tasks/{task_id}/events|读取结果、证据编号、派单状态及 SSE 时间线。|
|POST /drafts/{draft_id}/review|使用 U002 的令牌和草稿版本提交 decision、version、comment。|
|GET /orders/{order_id}、POST /tasks/{task_id}/reconcile|查询回执，或在自动查单耗尽后由 U002 人工查单。|

## 事务和故障恢复

- `sim_` 保存合成业务日的原始数据与预生成对照。运行时从台账、告警、保护信号、量测和服务记录还原输入。设备采集时间按生成器约定取研判时点前 2 秒。每台区本批次最多一个事件，出现多事件、台账冲突或缺数时拒绝盲目合并。审核和运行结果从运行表查询，业务代码不从预制工单复制结论。
- MySQL 以演练空间元数据行锁串行化短写事务，适用于本机演练规模。图计算与补采等待在锁外。读取使用只读事务。报错回滚，连接释放，存储不可用时 API 返回 503，不切换到其他数据库。客户端遇到超时先查询状态，必要时使用同一幂等键重试。
- 时间分开计算。研判、证据新鲜度和派单前的事实复核使用模拟时点，JWT、任务租约、审核 30 分钟有效期和重试按真实时钟计算。补证最多三次。证据仍不充分或关键事实改变则转人工。
- 同一任务用租约和递增的 fence 控制执行权。服务中断后由 Worker 领取过期任务。模拟网关独立提交，派单键唯一。发送结果不明时只查单，按发送后 5、15、30 秒安排查单，仍未知则转人工。回执确认不代表已复电。
- 业务数据库真实写入。派单、审核身份、规程和电网数据均为本机模拟。该适配器没有生产调度或设备控制能力，也不模拟连续多日的实时采集。

## 复现实跑验收

`check02_` 是独立验收空间，记录了 50 个实际执行的任务、292 条证据、9 次审核、23 张模拟工单。它与交互空间 `rt_` 共用原始数据，任务和回执独立编号。跨空间请通过 event_id 关联。验收程序仅在明确指定全新 check 开头的空间时执行有写入的集成测试。每次使用新名称，不删除旧表。

```powershell
$env:GRID_TEST_MYSQL_SPACE = 'check' + (Get-Date -Format 'MMddHHmmss')
try {
    uv run --locked --extra mysql python -m pytest -q
} finally {
    Remove-Item Env:GRID_TEST_MYSQL_SPACE -ErrorAction SilentlyContinue
}
```

本次测试包含接口鉴权、范围校验、事务回滚、并发幂等、原始数据重建、审核隔离、驳回、超时查单及网关回执对照。压缩包包含 Python 工程、生成数据和验收 CSV，不包含本机 MySQL 数据卷、运行密钥或数据库配置。

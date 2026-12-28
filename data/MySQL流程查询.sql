-- 使用 gridagent 库，全部为只读查询。rt_ 是当前演练空间，check02_ 是自动化全量验收空间。
-- 核对告警、审核与回执。跨空间只能用 event_id 对照，task_id 和工单编号各自生成。
SELECT t.area_id,t.event_id,e.reported_count,t.task_id,t.status,t.reason,
       d.draft_id,JSON_UNQUOTE(JSON_EXTRACT(d.payload,'$.risk_level')) AS risk,
       JSON_UNQUOTE(JSON_EXTRACT(d.payload,'$.suspected_node')) AS node_id,
       JSON_UNQUOTE(JSON_EXTRACT(d.payload,'$.assigned_team')) AS team_id,
       r.reviewer_id,r.decision,r.comment,i.status AS dispatch_status,i.checks,
       i.external_order_id,g.order_id AS gateway_receipt
FROM rt_tasks t JOIN sim_events e ON e.tenant_id=t.tenant_id AND e.event_id=t.event_id AND e.area_id=t.area_id
LEFT JOIN rt_drafts d ON t.task_id=d.task_id
LEFT JOIN rt_reviews r ON r.tenant_id=d.tenant_id AND r.draft_id=d.draft_id AND r.version=d.version
LEFT JOIN rt_dispatch_intents i ON i.task_id=t.task_id
LEFT JOIN rt_gateway_orders g ON g.dispatch_key=i.dispatch_key
ORDER BY t.created_at;

-- 超时恢复事件的时间线
SELECT seq,event_type,payload,FROM_UNIXTIME(created_at) AS mysql_session_time
FROM rt_task_events WHERE task_id='TASK001' ORDER BY seq;

-- 核对快照原文摘要和大小
SELECT task_id,evidence_id,source,source_version,record_id,OCTET_LENGTH(payload_ref) AS payload_bytes
FROM rt_evidence WHERE task_id='TASK002' ORDER BY evidence_id;

-- 全量验收按状态计数
SELECT t.status,COUNT(*) AS tasks,COUNT(i.external_order_id) AS confirmed
FROM check02_tasks t LEFT JOIN check02_dispatch_intents i ON i.task_id=t.task_id
GROUP BY t.status;

-- 已有网关回执但本地尚未确认的记录。空结果表示当前无此类待查单
SELECT i.task_id,i.status,i.checks,g.order_id
FROM rt_gateway_orders g LEFT JOIN rt_dispatch_intents i ON g.dispatch_key=i.dispatch_key
WHERE i.task_id IS NULL OR i.status<>'CONFIRMED' OR NOT (i.external_order_id <=> g.order_id);

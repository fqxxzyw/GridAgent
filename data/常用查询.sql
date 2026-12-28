-- MySQL 8，连接 gridagent 后执行。所有查询只读，事件时间按北京时间展示。
-- 1. 台区分布与台账户数
SELECT COUNT(*) AS areas, SUM(meter_count) AS meters,
       MIN(meter_count) AS smallest, MAX(meter_count) AS largest
FROM sim_areas;

-- 2. 一户沿供电路径追溯到所属班组，M004、M005 作为对照
SELECT meter_id, customer_id, customer_type, phase, box_id, branch_id, area_id, feeder_id, team_id
FROM sim_meter_directory WHERE meter_id IN ('M001','M002','M003','M004','M005')
ORDER BY meter_id;

-- 3. T001 告警前后，结合在线标志及质量码看电压。补采单独存放。
SELECT meter_id, local_time, voltage, `current`, quality, online
FROM sim_meter_history
WHERE meter_id IN ('M001','M002','M003','M004','M005')
  AND TIME(local_time) BETWEEN '09:45:00' AND '10:15:00'
ORDER BY local_time, meter_id;

-- 4. 同一事件中每个报文与两次采样的对应关系，可改为 EVT009 查看通信中断
SELECT a.event_id, a.alarm_id, a.meter_id, a.type, a.occurred_at + INTERVAL 8 HOUR AS alarm_local,
       s.local_time, r.voltage AS first_v, r.quality, r.online,
       o.sampled_at + INTERVAL 8 HOUR AS recheck_local, o.voltage AS recheck_v, o.quality AS recheck_quality
FROM sim_alarms a JOIN sim_events e USING (event_id)
JOIN sim_readings r ON r.meter_id=a.meter_id AND r.slot=e.slot
JOIN sim_time_slots s ON s.slot=r.slot
JOIN sim_observations o ON o.meter_id=a.meter_id
WHERE a.event_id='EVT001' ORDER BY a.meter_id;

-- 5. 每个事件只占一行。研判出口、审核结果与任务最终状态分别保留
SELECT event_id, area_id, scenario, reported_count, task_id, affected_count, suspected_node,
       graph_outcome, reason, risk_level, review_decision, status, external_order_id, assigned_team
FROM sim_event_trace ORDER BY event_id;

-- 6. 对照组与异常组，按台区计数，保留无事件台区
SELECT l.scenario, COUNT(*) AS areas, SUM(a.meter_count) AS meters,
       COUNT(t.event_id) AS events, COUNT(t.external_order_id) AS orders_created
FROM sim_labels l JOIN sim_areas a USING (area_id)
LEFT JOIN sim_event_trace t ON t.event_id=l.event_id
GROUP BY l.scenario ORDER BY areas DESC, l.scenario;

-- 7. 未经有效复核却产生工单的高风险事件，预期返回零行
SELECT o.event_id, d.draft_id, t.user_id, r.reviewer_id, r.decision, o.external_order_id
FROM sim_orders o JOIN sim_drafts d ON d.draft_id=o.draft_id
JOIN sim_tasks t ON t.task_id=d.task_id LEFT JOIN sim_reviews r ON r.draft_id=d.draft_id
WHERE d.risk_level='HIGH' AND (r.draft_id IS NULL OR r.decision<>'APPROVE'
    OR r.reviewer_id=t.user_id OR r.version<>d.version OR r.decided_at>o.dispatched_at);

-- 8. 96 点日曲线的质量分布，不混入补采
SELECT quality, online, COUNT(*) AS samples FROM sim_readings
GROUP BY quality, online ORDER BY samples DESC;

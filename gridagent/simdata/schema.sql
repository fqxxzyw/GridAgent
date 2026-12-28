PRAGMA foreign_keys=ON;
CREATE TABLE teams(team_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, district TEXT NOT NULL, team_name TEXT NOT NULL);
CREATE TABLE staff(user_id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams, role TEXT NOT NULL);
CREATE TABLE feeders(feeder_id TEXT PRIMARY KEY,team_id TEXT NOT NULL REFERENCES teams,feeder_name TEXT NOT NULL);
CREATE TABLE areas(area_id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,area_name TEXT NOT NULL,
 feeder_id TEXT NOT NULL REFERENCES feeders,team_id TEXT NOT NULL REFERENCES teams,
 area_type TEXT NOT NULL,meter_count INTEGER NOT NULL,topology_version TEXT NOT NULL,as_of TEXT NOT NULL);
CREATE TABLE nodes(node_id TEXT PRIMARY KEY,area_id TEXT NOT NULL REFERENCES areas,
 parent_id TEXT REFERENCES nodes,node_type TEXT NOT NULL,ownership TEXT NOT NULL,verified INTEGER NOT NULL,
 assigned_team TEXT REFERENCES teams, address_id TEXT UNIQUE,standard_address TEXT,open_closed TEXT NOT NULL,
 CHECK((address_id IS NULL)=(standard_address IS NULL)), CHECK((node_type='TRANSFORMER')=(parent_id IS NULL)));
CREATE INDEX nodes_parent ON nodes(parent_id);
CREATE INDEX nodes_area ON nodes(area_id);
CREATE TABLE customers(customer_id TEXT PRIMARY KEY,area_id TEXT NOT NULL REFERENCES areas,
 customer_type TEXT NOT NULL,important_user INTEGER NOT NULL CHECK(important_user IN(0,1)),service_address TEXT NOT NULL);
CREATE TABLE meters(meter_id TEXT PRIMARY KEY REFERENCES nodes,area_id TEXT NOT NULL REFERENCES areas,
 customer_id TEXT UNIQUE NOT NULL REFERENCES customers,box_id TEXT NOT NULL REFERENCES nodes,branch_id TEXT NOT NULL REFERENCES nodes,
 phase TEXT NOT NULL CHECK(phase IN('A','B','C')),contract_kw REAL NOT NULL);
CREATE INDEX meters_area ON meters(area_id);
CREATE TABLE time_slots(slot INTEGER PRIMARY KEY CHECK(slot BETWEEN 0 AND 95),
 sampled_at TEXT NOT NULL UNIQUE, local_time TEXT NOT NULL UNIQUE);
CREATE TABLE readings(meter_id TEXT REFERENCES meters,slot INTEGER REFERENCES time_slots,
 voltage REAL,current REAL,quality TEXT NOT NULL CHECK(quality IN('VALID','MISSING','INVALID')),
 online INTEGER NOT NULL CHECK(online IN (0,1)),PRIMARY KEY(meter_id,slot),
 CHECK(voltage IS NULL OR voltage>=0),CHECK(quality!='VALID' OR voltage IS NOT NULL),
 CHECK(quality!='MISSING' OR (voltage IS NULL AND current IS NULL))) WITHOUT ROWID;
CREATE TABLE observations(meter_id TEXT REFERENCES meters,sampled_at TEXT,voltage REAL,current REAL,
 quality TEXT NOT NULL,online INTEGER NOT NULL,PRIMARY KEY(meter_id,sampled_at)) WITHOUT ROWID;
CREATE TABLE events(event_id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,area_id TEXT NOT NULL REFERENCES areas,
 alarm_type TEXT NOT NULL,alarm_time TEXT NOT NULL,as_of TEXT NOT NULL,slot INTEGER NOT NULL REFERENCES time_slots,
 scenario TEXT NOT NULL,simulation_end TEXT NOT NULL,reported_count INTEGER NOT NULL,important_user INTEGER,complaint INTEGER,plan_adjustment INTEGER,
 complaint_ref TEXT,plan_ref TEXT,case_file TEXT NOT NULL UNIQUE);
CREATE TABLE alarms(source_event_id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES events,
 alarm_id TEXT UNIQUE NOT NULL,meter_id TEXT NOT NULL REFERENCES meters,source TEXT NOT NULL,
 type TEXT NOT NULL,occurred_at TEXT NOT NULL,cleared_at TEXT,UNIQUE(event_id,meter_id));
CREATE TABLE protection_alarms(alarm_id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES events,meter_id TEXT NOT NULL REFERENCES meters,
 type TEXT NOT NULL,occurred_at TEXT NOT NULL,source TEXT NOT NULL);
CREATE TABLE service_records(reference_id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES events,
 area_id TEXT NOT NULL REFERENCES areas,record_type TEXT NOT NULL,recorded_at TEXT NOT NULL);
CREATE TABLE tasks(task_id TEXT PRIMARY KEY,event_id TEXT UNIQUE NOT NULL REFERENCES events,
 user_id TEXT NOT NULL REFERENCES staff,revision INTEGER NOT NULL,created_at TEXT NOT NULL,
 fault_type TEXT NOT NULL,affected_count INTEGER NOT NULL,common_ancestor TEXT REFERENCES nodes,
 suspected_node TEXT REFERENCES nodes,graph_outcome TEXT NOT NULL,status TEXT NOT NULL,reason TEXT,protection_tags TEXT);
CREATE TABLE evidence(evidence_id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES tasks,source TEXT NOT NULL,
 json_pointer TEXT NOT NULL, UNIQUE(task_id,source));
CREATE TABLE drafts(draft_id TEXT PRIMARY KEY,task_id TEXT UNIQUE NOT NULL REFERENCES tasks,version INTEGER NOT NULL,
 suspected_node TEXT NOT NULL REFERENCES nodes,assigned_team TEXT NOT NULL REFERENCES teams,address TEXT NOT NULL,
 risk_level TEXT NOT NULL,affected_count INTEGER NOT NULL,description TEXT NOT NULL,decision TEXT NOT NULL,
 rule_references TEXT NOT NULL,review_reason TEXT);
CREATE TABLE reviews(draft_id TEXT PRIMARY KEY REFERENCES drafts,version INTEGER NOT NULL,
 reviewer_id TEXT NOT NULL REFERENCES staff,decision TEXT NOT NULL,decided_at TEXT NOT NULL);
CREATE TABLE orders(external_order_id TEXT PRIMARY KEY,draft_id TEXT UNIQUE REFERENCES drafts,
 event_id TEXT UNIQUE REFERENCES events,assigned_team TEXT NOT NULL REFERENCES teams,device_id TEXT NOT NULL REFERENCES nodes,
 dispatch_key TEXT UNIQUE NOT NULL,dispatched_at TEXT NOT NULL,confirmed_at TEXT NOT NULL);
CREATE TABLE qa_requests(query_id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES staff,asked_at TEXT NOT NULL,
 query TEXT NOT NULL,status TEXT NOT NULL,answer TEXT NOT NULL,source_refs TEXT NOT NULL);
CREATE TABLE labels(area_id TEXT PRIMARY KEY REFERENCES areas,event_id TEXT UNIQUE REFERENCES events,
 scenario TEXT NOT NULL,expected_outcome TEXT NOT NULL,expected_reason TEXT,expected_fault TEXT,
 expected_node TEXT REFERENCES nodes,expected_affected INTEGER NOT NULL,expected_risk TEXT);
CREATE VIEW meter_directory AS
 SELECT m.meter_id,m.customer_id,c.customer_type,c.important_user,c.service_address,m.phase,m.contract_kw,
 m.box_id,m.branch_id,m.area_id,a.area_name,a.feeder_id,a.team_id,a.tenant_id
 FROM meters m JOIN customers c USING(customer_id) JOIN areas a ON a.area_id=m.area_id;
CREATE VIEW event_trace AS
 SELECT e.event_id,e.area_id,e.scenario,e.alarm_time,e.reported_count,t.task_id,t.fault_type,t.affected_count,
 t.common_ancestor,t.suspected_node,t.graph_outcome,t.status,t.reason,t.protection_tags,
 d.draft_id,d.risk_level,d.decision AS rule_decision,r.decision AS review_decision,
 o.external_order_id,o.assigned_team,o.confirmed_at
 FROM events e JOIN tasks t USING(event_id) LEFT JOIN drafts d USING(task_id)
 LEFT JOIN reviews r USING(draft_id) LEFT JOIN orders o ON o.draft_id=d.draft_id;
CREATE VIEW meter_history AS
 SELECT r.meter_id,t.sampled_at,t.local_time,r.voltage,r.current,r.quality,r.online
 FROM readings r JOIN time_slots t USING(slot);

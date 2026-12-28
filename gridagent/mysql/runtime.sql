CREATE TABLE IF NOT EXISTS runtime_meta (
 id INT PRIMARY KEY, schema_version INT NOT NULL, tenant_id VARCHAR(64) NOT NULL,
 policy MEDIUMTEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
 tenant_id VARCHAR(64), user_id VARCHAR(64), status VARCHAR(32) NOT NULL, auth_version INT NOT NULL,
 permissions TEXT NOT NULL, PRIMARY KEY(tenant_id,user_id)
);
CREATE TABLE IF NOT EXISTS area_acl (
 tenant_id VARCHAR(64), user_id VARCHAR(64), area_id VARCHAR(64), PRIMARY KEY(tenant_id,user_id,area_id),
 FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,user_id),
 FOREIGN KEY(area_id) REFERENCES sim_areas(area_id)
);
CREATE TABLE IF NOT EXISTS outage_events (
 tenant_id VARCHAR(64), event_id VARCHAR(64), revision INT, area_id VARCHAR(64) NOT NULL,
 alarm_time DOUBLE NOT NULL, payload_hash CHAR(64) NOT NULL, payload MEDIUMTEXT NOT NULL,
 PRIMARY KEY(tenant_id,event_id,revision), KEY event_window(tenant_id,area_id,alarm_time)
);
CREATE TABLE IF NOT EXISTS tasks (
 task_id VARCHAR(64) PRIMARY KEY, tenant_id VARCHAR(64) NOT NULL, user_id VARCHAR(64) NOT NULL,
 auth_version INT NOT NULL, trace_id VARCHAR(64), kind ENUM('OUTAGE','IMPORT') NOT NULL,
 permission VARCHAR(64), area_id VARCHAR(64), event_id VARCHAR(64), revision INT, request MEDIUMTEXT NOT NULL,
 created_at DOUBLE NOT NULL, due DOUBLE NOT NULL, lease_until DOUBLE NOT NULL DEFAULT 0,
 fence INT NOT NULL DEFAULT 0, attempts INT NOT NULL DEFAULT 0, status VARCHAR(32) NOT NULL,
 reason VARCHAR(128), result MEDIUMTEXT NOT NULL DEFAULT ('{}'),
 UNIQUE(tenant_id,event_id,revision), KEY queue(status,due,lease_until),
 FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,user_id),
 FOREIGN KEY(area_id) REFERENCES sim_areas(area_id)
);
CREATE TABLE IF NOT EXISTS idempotency (
 tenant_id VARCHAR(64), user_id VARCHAR(64), route VARCHAR(64), request_key VARCHAR(128),
 request_hash CHAR(64) NOT NULL, task_id VARCHAR(64) NOT NULL,
 PRIMARY KEY(tenant_id,user_id,route,request_key), FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
CREATE TABLE IF NOT EXISTS sources (
 tenant_id VARCHAR(64), area_id VARCHAR(64), source_event_id VARCHAR(64), request_hash CHAR(64) NOT NULL,
 task_id VARCHAR(64) NOT NULL, PRIMARY KEY(tenant_id,area_id,source_event_id),
 FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
CREATE TABLE IF NOT EXISTS task_events (
 tenant_id VARCHAR(64), task_id VARCHAR(64), seq INT, event_type VARCHAR(64) NOT NULL, payload MEDIUMTEXT,
 created_at DOUBLE NOT NULL, PRIMARY KEY(tenant_id,task_id,seq), FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
CREATE TABLE IF NOT EXISTS evidence (
 tenant_id VARCHAR(64), evidence_id VARCHAR(64), task_id VARCHAR(64) NOT NULL, source VARCHAR(64),
 record_id VARCHAR(64), observed_at DOUBLE, quality VARCHAR(64), source_version VARCHAR(64), payload_ref MEDIUMTEXT,
 PRIMARY KEY(tenant_id,evidence_id), KEY task_evidence(tenant_id,task_id), FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
CREATE TABLE IF NOT EXISTS drafts (
 tenant_id VARCHAR(64), draft_id VARCHAR(64), version INT, task_id VARCHAR(64) NOT NULL, event_id VARCHAR(64),
 area_id VARCHAR(64), payload MEDIUMTEXT NOT NULL, status VARCHAR(32) NOT NULL,
 PRIMARY KEY(tenant_id,draft_id,version), UNIQUE(task_id,version), FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
CREATE TABLE IF NOT EXISTS reviews (
 tenant_id VARCHAR(64), draft_id VARCHAR(64), version INT, reviewer_id VARCHAR(64) NOT NULL, auth_version INT,
 decision ENUM('APPROVE','REJECT') NOT NULL, decided_at DOUBLE, comment TEXT, status VARCHAR(32),
 PRIMARY KEY(tenant_id,draft_id,version), FOREIGN KEY(tenant_id,draft_id,version) REFERENCES drafts(tenant_id,draft_id,version)
);
CREATE TABLE IF NOT EXISTS dispatch_intents (
 tenant_id VARCHAR(64), event_id VARCHAR(64), dispatch_scope VARCHAR(132), dispatch_key CHAR(64) NOT NULL UNIQUE,
 task_id VARCHAR(64) NOT NULL UNIQUE, draft_id VARCHAR(64), version INT,
 status ENUM('PREPARED','SENDING','UNKNOWN','CONFIRMED','REJECTED') NOT NULL,
 external_order_id VARCHAR(64), sent_at DOUBLE, checks INT NOT NULL DEFAULT 0,
 PRIMARY KEY(tenant_id,event_id,dispatch_scope), UNIQUE(tenant_id,external_order_id),
 KEY active_scope(tenant_id,dispatch_scope,status), FOREIGN KEY(task_id) REFERENCES tasks(task_id),
 FOREIGN KEY(tenant_id,draft_id,version) REFERENCES drafts(tenant_id,draft_id,version)
);
CREATE TABLE IF NOT EXISTS import_batches (
 tenant_id VARCHAR(64), batch_id VARCHAR(64), user_id VARCHAR(64), auth_version INT, file_hash CHAR(64),
 status VARCHAR(32), error VARCHAR(128), content LONGBLOB, lease_until DOUBLE DEFAULT 0, fence INT DEFAULT 0,
 PRIMARY KEY(tenant_id,batch_id), UNIQUE(tenant_id,file_hash)
);
CREATE TABLE IF NOT EXISTS import_rows (
 tenant_id VARCHAR(64), batch_id VARCHAR(64), `row_number` INT, task_id VARCHAR(64), error VARCHAR(128),
 PRIMARY KEY(tenant_id,batch_id,`row_number`), FOREIGN KEY(tenant_id,batch_id) REFERENCES import_batches(tenant_id,batch_id),
 FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
CREATE TABLE IF NOT EXISTS counters (prefix VARCHAR(32) PRIMARY KEY, n BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS order_closures (
 task_id VARCHAR(64) PRIMARY KEY, tenant_id VARCHAR(64) NOT NULL, operator VARCHAR(64) NOT NULL,
 evidence_id VARCHAR(64) NOT NULL, recovered_at DOUBLE NOT NULL, closed_at DOUBLE NOT NULL,
 FOREIGN KEY(task_id) REFERENCES tasks(task_id), FOREIGN KEY(tenant_id,evidence_id) REFERENCES evidence(tenant_id,evidence_id)
);
CREATE TABLE IF NOT EXISTS gateway_orders (
 dispatch_key CHAR(64) PRIMARY KEY, order_id VARCHAR(64) NOT NULL UNIQUE, payload MEDIUMTEXT NOT NULL,
 created_at DOUBLE NOT NULL
);

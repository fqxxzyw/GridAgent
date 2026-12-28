PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users(
 tenant_id TEXT, user_id TEXT, status TEXT NOT NULL, auth_version INTEGER NOT NULL,
 permissions TEXT NOT NULL, PRIMARY KEY(tenant_id,user_id));
CREATE TABLE IF NOT EXISTS area_acl(
 tenant_id TEXT,user_id TEXT,area_id TEXT,PRIMARY KEY(tenant_id,user_id,area_id),
 FOREIGN KEY(tenant_id,user_id) REFERENCES users);
CREATE TABLE IF NOT EXISTS outage_events(
 tenant_id TEXT,event_id TEXT,revision INTEGER,area_id TEXT,alarm_time REAL,payload_hash TEXT,payload TEXT,
 PRIMARY KEY(tenant_id,event_id,revision));
CREATE INDEX IF NOT EXISTS event_window ON outage_events(tenant_id,area_id,alarm_time);
CREATE TABLE IF NOT EXISTS tasks(
 task_id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,user_id TEXT NOT NULL,auth_version INTEGER,
 trace_id TEXT,kind TEXT CHECK(kind IN ('OUTAGE','IMPORT')),permission TEXT,area_id TEXT,
 event_id TEXT,revision INTEGER,request TEXT,created_at REAL,due REAL,lease_until REAL DEFAULT 0,
 fence INTEGER DEFAULT 0,attempts INTEGER DEFAULT 0,status TEXT,reason TEXT,result TEXT DEFAULT '{}',
 UNIQUE(tenant_id,event_id,revision));
CREATE INDEX IF NOT EXISTS queue ON tasks(status,due,lease_until);
CREATE TABLE IF NOT EXISTS idempotency(
 tenant_id TEXT,user_id TEXT,route TEXT,request_key TEXT,request_hash TEXT,task_id TEXT REFERENCES tasks,
 PRIMARY KEY(tenant_id,user_id,route,request_key));
CREATE TABLE IF NOT EXISTS sources(
 tenant_id TEXT,area_id TEXT,source_event_id TEXT,request_hash TEXT,task_id TEXT REFERENCES tasks,
 PRIMARY KEY(tenant_id,area_id,source_event_id));
CREATE TABLE IF NOT EXISTS task_events(
 tenant_id TEXT,task_id TEXT REFERENCES tasks,seq INTEGER,event_type TEXT,payload TEXT,created_at REAL,
 PRIMARY KEY(tenant_id,task_id,seq));
CREATE TABLE IF NOT EXISTS evidence(
 tenant_id TEXT,evidence_id TEXT,task_id TEXT REFERENCES tasks,source TEXT,record_id TEXT,
 observed_at REAL,quality TEXT,source_version TEXT,payload_ref TEXT,
 PRIMARY KEY(tenant_id,evidence_id));
CREATE INDEX IF NOT EXISTS task_evidence ON evidence(tenant_id,task_id);
CREATE TABLE IF NOT EXISTS drafts(
 tenant_id TEXT,draft_id TEXT,version INTEGER,task_id TEXT REFERENCES tasks,event_id TEXT,area_id TEXT,
 payload TEXT,status TEXT,PRIMARY KEY(tenant_id,draft_id,version), UNIQUE(task_id,version));
CREATE TABLE IF NOT EXISTS reviews(
 tenant_id TEXT,draft_id TEXT,version INTEGER,reviewer_id TEXT,auth_version INTEGER,
 decision TEXT,decided_at REAL,comment TEXT,status TEXT,PRIMARY KEY(tenant_id,draft_id,version),
 FOREIGN KEY(tenant_id,draft_id,version) REFERENCES drafts);
CREATE TABLE IF NOT EXISTS dispatch_intents(
 tenant_id TEXT,event_id TEXT,dispatch_scope TEXT,dispatch_key TEXT UNIQUE,task_id TEXT UNIQUE REFERENCES tasks,
 draft_id TEXT,version INTEGER,status TEXT CHECK(status IN ('PREPARED','SENDING','UNKNOWN','CONFIRMED','REJECTED')),
 external_order_id TEXT,sent_at REAL,checks INTEGER DEFAULT 0,
 PRIMARY KEY(tenant_id,event_id,dispatch_scope),UNIQUE(tenant_id,external_order_id));
CREATE INDEX IF NOT EXISTS active_scope ON dispatch_intents(tenant_id,dispatch_scope,status);
CREATE TABLE IF NOT EXISTS import_batches(
 tenant_id TEXT,batch_id TEXT,user_id TEXT,auth_version INTEGER,file_hash TEXT,status TEXT,error TEXT,
 content BLOB,lease_until REAL DEFAULT 0,fence INTEGER DEFAULT 0,PRIMARY KEY(tenant_id,batch_id),
 UNIQUE(tenant_id,file_hash));
CREATE TABLE IF NOT EXISTS import_rows(
 tenant_id TEXT,batch_id TEXT,row_number INTEGER,task_id TEXT REFERENCES tasks,error TEXT,
 PRIMARY KEY(tenant_id,batch_id,row_number), FOREIGN KEY(tenant_id,batch_id) REFERENCES import_batches);
CREATE TABLE IF NOT EXISTS counters(prefix TEXT PRIMARY KEY,n INTEGER);
CREATE TABLE IF NOT EXISTS order_closures(
 task_id TEXT PRIMARY KEY REFERENCES tasks,tenant_id TEXT NOT NULL,operator TEXT NOT NULL,
 evidence_id TEXT NOT NULL,recovered_at REAL NOT NULL,closed_at REAL NOT NULL,
 FOREIGN KEY(tenant_id,evidence_id) REFERENCES evidence);
PRAGMA user_version=2;

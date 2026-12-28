CREATE TABLE IF NOT EXISTS sim_teams (
  `team_id` VARCHAR(64) NOT NULL,
  `tenant_id` VARCHAR(64) NOT NULL,
  `district` VARCHAR(64) NOT NULL,
  `team_name` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`team_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_staff (
  `user_id` VARCHAR(64) NOT NULL,
  `team_id` VARCHAR(64) NOT NULL,
  `role` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`user_id`),
  FOREIGN KEY (`team_id`) REFERENCES sim_teams (`team_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_feeders (
  `feeder_id` VARCHAR(64) NOT NULL,
  `team_id` VARCHAR(64) NOT NULL,
  `feeder_name` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`feeder_id`),
  FOREIGN KEY (`team_id`) REFERENCES sim_teams (`team_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_areas (
  `area_id` VARCHAR(64) NOT NULL,
  `tenant_id` VARCHAR(64) NOT NULL,
  `area_name` VARCHAR(64) NOT NULL,
  `feeder_id` VARCHAR(64) NOT NULL,
  `team_id` VARCHAR(64) NOT NULL,
  `area_type` VARCHAR(64) NOT NULL,
  `meter_count` INT NOT NULL,
  `topology_version` VARCHAR(64) NOT NULL,
  `as_of` DATETIME NOT NULL,
  PRIMARY KEY (`area_id`),
  FOREIGN KEY (`team_id`) REFERENCES sim_teams (`team_id`),
  FOREIGN KEY (`feeder_id`) REFERENCES sim_feeders (`feeder_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_nodes (
  `node_id` VARCHAR(64) NOT NULL,
  `area_id` VARCHAR(64) NOT NULL,
  `parent_id` VARCHAR(64),
  `node_type` VARCHAR(64) NOT NULL,
  `ownership` VARCHAR(64) NOT NULL,
  `verified` TINYINT UNSIGNED NOT NULL,
  `assigned_team` VARCHAR(64),
  `address_id` VARCHAR(64),
  `standard_address` VARCHAR(256),
  `open_closed` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`node_id`),
  KEY (`area_id`),
  KEY (`parent_id`),
  UNIQUE (`address_id`),
  FOREIGN KEY (`assigned_team`) REFERENCES sim_teams (`team_id`),
  FOREIGN KEY (`parent_id`) REFERENCES sim_nodes (`node_id`),
  FOREIGN KEY (`area_id`) REFERENCES sim_areas (`area_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_customers (
  `customer_id` VARCHAR(64) NOT NULL,
  `area_id` VARCHAR(64) NOT NULL,
  `customer_type` VARCHAR(64) NOT NULL,
  `important_user` TINYINT UNSIGNED NOT NULL,
  `service_address` VARCHAR(256) NOT NULL,
  PRIMARY KEY (`customer_id`),
  FOREIGN KEY (`area_id`) REFERENCES sim_areas (`area_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_meters (
  `meter_id` VARCHAR(64) NOT NULL,
  `area_id` VARCHAR(64) NOT NULL,
  `customer_id` VARCHAR(64) NOT NULL,
  `box_id` VARCHAR(64) NOT NULL,
  `branch_id` VARCHAR(64) NOT NULL,
  `phase` VARCHAR(64) NOT NULL,
  `contract_kw` DECIMAL(9,2) NOT NULL,
  PRIMARY KEY (`meter_id`),
  KEY (`area_id`),
  UNIQUE (`customer_id`),
  FOREIGN KEY (`branch_id`) REFERENCES sim_nodes (`node_id`),
  FOREIGN KEY (`box_id`) REFERENCES sim_nodes (`node_id`),
  FOREIGN KEY (`customer_id`) REFERENCES sim_customers (`customer_id`),
  FOREIGN KEY (`area_id`) REFERENCES sim_areas (`area_id`),
  FOREIGN KEY (`meter_id`) REFERENCES sim_nodes (`node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_time_slots (
  `slot` TINYINT UNSIGNED NOT NULL,
  `sampled_at` DATETIME NOT NULL,
  `local_time` DATETIME NOT NULL,
  PRIMARY KEY (`slot`),
  UNIQUE (`local_time`),
  UNIQUE (`sampled_at`),
  CHECK (slot < 96)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_readings (
  `meter_id` VARCHAR(64) NOT NULL,
  `slot` TINYINT UNSIGNED NOT NULL,
  `voltage` DECIMAL(9,2),
  `current` DECIMAL(9,2),
  `quality` VARCHAR(64) NOT NULL,
  `online` TINYINT UNSIGNED NOT NULL,
  PRIMARY KEY (`meter_id`, `slot`),
  FOREIGN KEY (`slot`) REFERENCES sim_time_slots (`slot`),
  FOREIGN KEY (`meter_id`) REFERENCES sim_meters (`meter_id`),
  CHECK (quality IN ('VALID','INVALID','MISSING')),
  CHECK (quality <> 'VALID' OR voltage IS NOT NULL),
  CHECK (quality <> 'MISSING' OR (voltage IS NULL AND current IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_observations (
  `meter_id` VARCHAR(64) NOT NULL,
  `sampled_at` DATETIME NOT NULL,
  `voltage` DECIMAL(9,2),
  `current` DECIMAL(9,2),
  `quality` VARCHAR(64) NOT NULL,
  `online` TINYINT UNSIGNED NOT NULL,
  PRIMARY KEY (`meter_id`, `sampled_at`),
  FOREIGN KEY (`meter_id`) REFERENCES sim_meters (`meter_id`),
  CHECK (quality IN ('VALID','INVALID','MISSING')),
  CHECK (quality <> 'VALID' OR voltage IS NOT NULL),
  CHECK (quality <> 'MISSING' OR (voltage IS NULL AND current IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_events (
  `event_id` VARCHAR(64) NOT NULL,
  `tenant_id` VARCHAR(64) NOT NULL,
  `area_id` VARCHAR(64) NOT NULL,
  `alarm_type` VARCHAR(64) NOT NULL,
  `alarm_time` DATETIME NOT NULL,
  `as_of` DATETIME NOT NULL,
  `slot` TINYINT UNSIGNED NOT NULL,
  `scenario` VARCHAR(64) NOT NULL,
  `simulation_end` DATETIME NOT NULL,
  `reported_count` INT NOT NULL,
  `important_user` TINYINT UNSIGNED,
  `complaint` TINYINT UNSIGNED,
  `plan_adjustment` TINYINT UNSIGNED,
  `complaint_ref` VARCHAR(64),
  `plan_ref` VARCHAR(64),
  `case_file` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`event_id`),
  UNIQUE (`case_file`),
  FOREIGN KEY (`slot`) REFERENCES sim_time_slots (`slot`),
  FOREIGN KEY (`area_id`) REFERENCES sim_areas (`area_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_alarms (
  `source_event_id` VARCHAR(64) NOT NULL,
  `event_id` VARCHAR(64) NOT NULL,
  `alarm_id` VARCHAR(64) NOT NULL,
  `meter_id` VARCHAR(64) NOT NULL,
  `source` VARCHAR(64) NOT NULL,
  `type` VARCHAR(64) NOT NULL,
  `occurred_at` DATETIME NOT NULL,
  `cleared_at` DATETIME,
  PRIMARY KEY (`source_event_id`),
  UNIQUE (`event_id`, `meter_id`),
  UNIQUE (`alarm_id`),
  FOREIGN KEY (`meter_id`) REFERENCES sim_meters (`meter_id`),
  FOREIGN KEY (`event_id`) REFERENCES sim_events (`event_id`),
  KEY (occurred_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_protection_alarms (
  `alarm_id` VARCHAR(64) NOT NULL,
  `event_id` VARCHAR(64) NOT NULL,
  `meter_id` VARCHAR(64) NOT NULL,
  `type` VARCHAR(64) NOT NULL,
  `occurred_at` DATETIME NOT NULL,
  `source` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`alarm_id`),
  FOREIGN KEY (`meter_id`) REFERENCES sim_meters (`meter_id`),
  FOREIGN KEY (`event_id`) REFERENCES sim_events (`event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_service_records (
  `reference_id` VARCHAR(64) NOT NULL,
  `event_id` VARCHAR(64) NOT NULL,
  `area_id` VARCHAR(64) NOT NULL,
  `record_type` VARCHAR(64) NOT NULL,
  `recorded_at` DATETIME NOT NULL,
  PRIMARY KEY (`reference_id`),
  FOREIGN KEY (`area_id`) REFERENCES sim_areas (`area_id`),
  FOREIGN KEY (`event_id`) REFERENCES sim_events (`event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_tasks (
  `task_id` VARCHAR(64) NOT NULL,
  `event_id` VARCHAR(64) NOT NULL,
  `user_id` VARCHAR(64) NOT NULL,
  `revision` INT NOT NULL,
  `created_at` DATETIME NOT NULL,
  `fault_type` VARCHAR(64) NOT NULL,
  `affected_count` INT NOT NULL,
  `common_ancestor` VARCHAR(64),
  `suspected_node` VARCHAR(64),
  `graph_outcome` VARCHAR(64) NOT NULL,
  `status` VARCHAR(64) NOT NULL,
  `reason` VARCHAR(64),
  `protection_tags` VARCHAR(64),
  PRIMARY KEY (`task_id`),
  UNIQUE (`event_id`),
  FOREIGN KEY (`suspected_node`) REFERENCES sim_nodes (`node_id`),
  FOREIGN KEY (`common_ancestor`) REFERENCES sim_nodes (`node_id`),
  FOREIGN KEY (`user_id`) REFERENCES sim_staff (`user_id`),
  FOREIGN KEY (`event_id`) REFERENCES sim_events (`event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_evidence (
  `evidence_id` VARCHAR(64) NOT NULL,
  `task_id` VARCHAR(64) NOT NULL,
  `source` VARCHAR(64) NOT NULL,
  `json_pointer` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`evidence_id`),
  UNIQUE (`task_id`, `source`),
  FOREIGN KEY (`task_id`) REFERENCES sim_tasks (`task_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_drafts (
  `draft_id` VARCHAR(64) NOT NULL,
  `task_id` VARCHAR(64) NOT NULL,
  `version` INT NOT NULL,
  `suspected_node` VARCHAR(64) NOT NULL,
  `assigned_team` VARCHAR(64) NOT NULL,
  `address` VARCHAR(256) NOT NULL,
  `risk_level` VARCHAR(64) NOT NULL,
  `affected_count` INT NOT NULL,
  `description` TEXT NOT NULL,
  `decision` VARCHAR(64) NOT NULL,
  `rule_references` TEXT NOT NULL,
  `review_reason` VARCHAR(64),
  PRIMARY KEY (`draft_id`),
  UNIQUE (`task_id`),
  FOREIGN KEY (`assigned_team`) REFERENCES sim_teams (`team_id`),
  FOREIGN KEY (`suspected_node`) REFERENCES sim_nodes (`node_id`),
  FOREIGN KEY (`task_id`) REFERENCES sim_tasks (`task_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_reviews (
  `draft_id` VARCHAR(64) NOT NULL,
  `version` INT NOT NULL,
  `reviewer_id` VARCHAR(64) NOT NULL,
  `decision` VARCHAR(64) NOT NULL,
  `decided_at` DATETIME NOT NULL,
  PRIMARY KEY (`draft_id`),
  FOREIGN KEY (`reviewer_id`) REFERENCES sim_staff (`user_id`),
  FOREIGN KEY (`draft_id`) REFERENCES sim_drafts (`draft_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_orders (
  `external_order_id` VARCHAR(64) NOT NULL,
  `draft_id` VARCHAR(64),
  `event_id` VARCHAR(64),
  `assigned_team` VARCHAR(64) NOT NULL,
  `device_id` VARCHAR(64) NOT NULL,
  `dispatch_key` VARCHAR(64) NOT NULL,
  `dispatched_at` DATETIME NOT NULL,
  `confirmed_at` DATETIME NOT NULL,
  PRIMARY KEY (`external_order_id`),
  UNIQUE (`dispatch_key`),
  UNIQUE (`event_id`),
  UNIQUE (`draft_id`),
  FOREIGN KEY (`device_id`) REFERENCES sim_nodes (`node_id`),
  FOREIGN KEY (`assigned_team`) REFERENCES sim_teams (`team_id`),
  FOREIGN KEY (`event_id`) REFERENCES sim_events (`event_id`),
  FOREIGN KEY (`draft_id`) REFERENCES sim_drafts (`draft_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_qa_requests (
  `query_id` VARCHAR(64) NOT NULL,
  `user_id` VARCHAR(64) NOT NULL,
  `asked_at` DATETIME NOT NULL,
  `query` TEXT NOT NULL,
  `status` VARCHAR(64) NOT NULL,
  `answer` TEXT NOT NULL,
  `source_refs` TEXT NOT NULL,
  PRIMARY KEY (`query_id`),
  FOREIGN KEY (`user_id`) REFERENCES sim_staff (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS sim_labels (
  `area_id` VARCHAR(64) NOT NULL,
  `event_id` VARCHAR(64),
  `scenario` VARCHAR(64) NOT NULL,
  `expected_outcome` VARCHAR(64) NOT NULL,
  `expected_reason` VARCHAR(64),
  `expected_fault` VARCHAR(64),
  `expected_node` VARCHAR(64),
  `expected_affected` INT NOT NULL,
  `expected_risk` VARCHAR(64),
  PRIMARY KEY (`area_id`),
  UNIQUE (`event_id`),
  FOREIGN KEY (`expected_node`) REFERENCES sim_nodes (`node_id`),
  FOREIGN KEY (`event_id`) REFERENCES sim_events (`event_id`),
  FOREIGN KEY (`area_id`) REFERENCES sim_areas (`area_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE VIEW sim_meter_directory AS
 SELECT m.meter_id,m.customer_id,c.customer_type,c.important_user,c.service_address,m.phase,m.contract_kw,
 m.box_id,m.branch_id,m.area_id,a.area_name,a.feeder_id,a.team_id,a.tenant_id
 FROM sim_meters m JOIN sim_customers c USING(customer_id) JOIN sim_areas a ON a.area_id=m.area_id;

CREATE VIEW sim_event_trace AS
 SELECT e.event_id,e.area_id,e.scenario,e.alarm_time,e.reported_count,t.task_id,t.fault_type,t.affected_count,
 t.common_ancestor,t.suspected_node,t.graph_outcome,t.status,t.reason,t.protection_tags,
 d.draft_id,d.risk_level,d.decision AS rule_decision,r.decision AS review_decision,
 o.external_order_id,o.assigned_team,o.confirmed_at
 FROM sim_events e JOIN sim_tasks t USING(event_id) LEFT JOIN sim_drafts d USING(task_id)
 LEFT JOIN sim_reviews r USING(draft_id) LEFT JOIN sim_orders o ON o.draft_id=d.draft_id;

CREATE VIEW sim_meter_history AS
 SELECT r.meter_id,t.sampled_at,t.local_time,r.voltage,r.current,r.quality,r.online
 FROM sim_readings r JOIN sim_time_slots t USING(slot);

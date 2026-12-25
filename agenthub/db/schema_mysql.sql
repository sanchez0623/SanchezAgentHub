-- AgentHub MySQL 8 生产表结构（与 ORM 对齐；本地演示可自动建 SQLite 表）
-- 设计要点：游标分页联合索引、覆盖索引、JSON 高频字段生成列、按月归档 tool_call_log
CREATE DATABASE IF NOT EXISTS agenthub DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE agenthub;

CREATE TABLE IF NOT EXISTS session (
  session_id   CHAR(36) PRIMARY KEY,
  user_id      VARCHAR(64) NOT NULL,
  mode         VARCHAR(32) NOT NULL,
  status       VARCHAR(16) NOT NULL,
  title        VARCHAR(255) DEFAULT '',
  summary      TEXT,
  slots_json   JSON,
  created_at   DATETIME(3) NOT NULL,
  updated_at   DATETIME(3) NOT NULL,
  KEY idx_user_time (user_id, created_at DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS message (
  id            BIGINT PRIMARY KEY AUTO_INCREMENT,
  session_id    CHAR(36) NOT NULL,
  role          VARCHAR(16) NOT NULL,
  content       TEXT NOT NULL,
  citations_json JSON,
  trace_id      CHAR(36) DEFAULT '',
  created_at    DATETIME(3) NOT NULL,
  KEY idx_session_time (session_id, created_at),
  CONSTRAINT fk_message_session FOREIGN KEY (session_id) REFERENCES session(session_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tool_call_log (
  -- 分区表的主键/唯一键必须包含分区表达式列，故采用 (id, created_at) 联合主键
  id           BIGINT AUTO_INCREMENT,
  trace_id     CHAR(36) NOT NULL,
  session_id   CHAR(36) DEFAULT '',
  tool_name    VARCHAR(64) NOT NULL,
  args_json    JSON,
  result_json  JSON,
  status       VARCHAR(16) NOT NULL,
  err_code     VARCHAR(32) DEFAULT NULL,
  latency_ms   INT DEFAULT 0,
  retry_cnt    TINYINT DEFAULT 0,
  caller       VARCHAR(64) DEFAULT '',
  created_at   DATETIME(3) NOT NULL,
  -- 高频过滤字段提升为生成列 + 索引，避免全表 JSON 扫描
  args_region  VARCHAR(32) GENERATED ALWAYS AS (JSON_UNQUOTE(JSON_EXTRACT(args_json, '$.region'))) STORED,
  KEY idx_tool_status_time (tool_name, status, created_at),
  KEY idx_trace (trace_id),
  KEY idx_session_time (session_id, created_at),
  KEY idx_args_region (args_region),
  PRIMARY KEY (id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
PARTITION BY RANGE (YEAR(created_at)*100 + MONTH(created_at)) (
  PARTITION p202601 VALUES LESS THAN (202602),
  PARTITION p202602 VALUES LESS THAN (202603),
  PARTITION pmax VALUES LESS THAN MAXVALUE
);

CREATE TABLE IF NOT EXISTS workflow_checkpoint (
  id            BIGINT PRIMARY KEY AUTO_INCREMENT,
  thread_id     VARCHAR(64) NOT NULL,
  checkpoint_id VARCHAR(64) NOT NULL,
  parent_id     VARCHAR(64) DEFAULT NULL,
  state_json    JSON NOT NULL,
  node          VARCHAR(64) DEFAULT '',
  status        VARCHAR(24) DEFAULT 'running',
  created_at    DATETIME(3) NOT NULL,
  UNIQUE KEY uq_thread_checkpoint (thread_id, checkpoint_id),
  KEY idx_thread_created (thread_id, created_at DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS approval (
  approval_id   CHAR(36) PRIMARY KEY,
  thread_id     VARCHAR(64) NOT NULL,
  session_id    CHAR(36) DEFAULT '',
  trace_id      CHAR(36) DEFAULT '',
  action        VARCHAR(64) NOT NULL,
  tool_name     VARCHAR(64) NOT NULL,
  args_json     JSON,
  reason        TEXT,
  status        VARCHAR(16) DEFAULT 'pending',
  decision_by   VARCHAR(64) DEFAULT '',
  decision_note TEXT,
  created_at    DATETIME(3) NOT NULL,
  decided_at    DATETIME(3) DEFAULT NULL,
  KEY idx_approval_status_time (status, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS embedding_profile (
  profile_id            VARCHAR(64) PRIMARY KEY,
  provider              VARCHAR(32) NOT NULL,
  model_id              VARCHAR(128) NOT NULL,
  dims                  INT NOT NULL,
  max_tokens            INT DEFAULT 8192,
  encoding_format       VARCHAR(16) DEFAULT 'float',
  truncation_direction  VARCHAR(8) DEFAULT 'right',
  status                VARCHAR(16) DEFAULT 'shadow',
  collection            VARCHAR(64) DEFAULT 'ops-sop',
  created_at            DATETIME(3) NOT NULL,
  KEY idx_profile_status_collection (status, collection)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS knowledge_base (
  kb_id        VARCHAR(64) PRIMARY KEY,
  name         VARCHAR(128) NOT NULL,
  description  VARCHAR(512) DEFAULT '',
  created_at   DATETIME(3) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS knowledge_doc (
  doc_id          CHAR(36) PRIMARY KEY,
  kb_id           VARCHAR(64) NOT NULL,
  title           VARCHAR(255) NOT NULL,
  content         TEXT NOT NULL,
  dept            VARCHAR(64) DEFAULT 'ALL',
  security_level  VARCHAR(16) DEFAULT 'L1',
  effective_from  VARCHAR(16) DEFAULT '2020-01-01',
  effective_to    VARCHAR(16) DEFAULT '2099-12-31',
  source_uri      VARCHAR(512) DEFAULT '',
  enabled         TINYINT(1) DEFAULT 1,
  status          VARCHAR(16) DEFAULT 'embedded',
  error_message   VARCHAR(512) DEFAULT '',
  created_at      DATETIME(3) NOT NULL,
  updated_at      DATETIME(3) DEFAULT NULL,
  KEY idx_kb_dept_level (kb_id, dept, security_level)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS knowledge_chunk (
  chunk_id       CHAR(36) PRIMARY KEY,
  doc_id         CHAR(36) NOT NULL,
  kb_id          VARCHAR(64) NOT NULL,
  chunk_idx      INT NOT NULL,
  parent_idx     INT DEFAULT 0,
  content        TEXT NOT NULL,
  metadata_json  JSON,
  embedding_json JSON,
  profile_id     VARCHAR(64) DEFAULT 'local-hash-256',
  created_at     DATETIME(3) NOT NULL,
  KEY idx_chunk_doc (doc_id, chunk_idx),
  KEY idx_chunk_profile (profile_id),
  CONSTRAINT fk_chunk_doc FOREIGN KEY (doc_id) REFERENCES knowledge_doc(doc_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ticket (
  ticket_id        CHAR(36) PRIMARY KEY,
  session_id       CHAR(36) DEFAULT '',
  trace_id         CHAR(36) DEFAULT '',
  title            VARCHAR(255) NOT NULL,
  description      TEXT,
  region           VARCHAR(64) DEFAULT '',
  metric           VARCHAR(64) DEFAULT '',
  priority         VARCHAR(16) DEFAULT 'P2',
  assignee         VARCHAR(64) DEFAULT '',
  status           VARCHAR(16) DEFAULT 'Pending',
  idempotency_key  VARCHAR(128) DEFAULT '',
  created_by       VARCHAR(64) DEFAULT '',
  created_at       DATETIME(3) NOT NULL,
  updated_at       DATETIME(3) NOT NULL,
  UNIQUE KEY uq_ticket_idem (idempotency_key),
  KEY idx_ticket_status_time (status, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS eval_case (
  case_id                CHAR(36) PRIMARY KEY,
  name                   VARCHAR(255) NOT NULL,
  group_name             VARCHAR(64) DEFAULT 'default',
  query                  TEXT NOT NULL,
  expected_mode          VARCHAR(32) DEFAULT '',
  expected_tools_json    JSON,
  expected_keywords_json JSON,
  reference_answer       TEXT,
  should_refuse          TINYINT(1) DEFAULT 0,
  enabled                TINYINT(1) DEFAULT 1
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS eval_report (
  report_id    CHAR(36) PRIMARY KEY,
  run_name     VARCHAR(128) DEFAULT '',
  config_json  JSON,
  summary_json JSON,
  details_json JSON,
  created_at   DATETIME(3) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS audit_log (
  id           BIGINT PRIMARY KEY AUTO_INCREMENT,
  trace_id     CHAR(36) DEFAULT '',
  user_id      VARCHAR(64) DEFAULT '',
  role         VARCHAR(32) DEFAULT '',
  action       VARCHAR(64) NOT NULL,
  resource     VARCHAR(128) DEFAULT '',
  detail_json  JSON,
  created_at   DATETIME(3) NOT NULL,
  KEY idx_audit_trace_time (trace_id, created_at),
  KEY idx_audit_user_time (user_id, created_at DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS idempotency_key (
  `key`         VARCHAR(128) PRIMARY KEY,
  scope         VARCHAR(64) DEFAULT '',
  response_json JSON,
  created_at    DATETIME(3) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 数据平台只读视图（仅当外部公司数据平台已提供 ops_metrics_readonly 底表时再手工执行；
-- 自包含部署由应用 init_db() 将 v_ops_metrics 建为普通表并写入演示种子数据，不可重复建同名视图）
-- CREATE OR REPLACE VIEW v_ops_metrics AS
-- SELECT metric, region, period, metric_value, unit FROM ops_metrics_readonly;

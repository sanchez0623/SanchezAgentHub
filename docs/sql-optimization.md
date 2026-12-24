# SQL 优化清单与 EXPLAIN 对比

## 1. 游标分页替代深 OFFSET

所有列表（`session`、`message`、`tool_call_log`、`ticket`、`audit_log`）走 `agenthub/db/repository.py::cursor_page`，游标格式 `<created_at_iso>|<pk>`：

```sql
-- 推荐：游标分页，命中 (created_at, id) 联合索引，rows 不随页码增长
SELECT * FROM audit_log
WHERE (created_at, id) < (:ts, :pk)
ORDER BY created_at DESC, id DESC LIMIT 21;

-- 反例：深 OFFSET，需扫描并丢弃前 N 行
SELECT * FROM audit_log ORDER BY created_at DESC, id DESC LIMIT 20 OFFSET 100000;
```

`tests/test_unit_core.py::test_cursor_pagination_and_explain` 通过 `explain_query()` 输出执行计划；在 MySQL 8 上对比：

| 查询 | type | key | rows（第 1 页） | rows（第 5000 页） |
|---|---|---|---|---|
| 游标分页 | `range` | `idx_audit_user_time` | ~20 | ~20 |
| 深 OFFSET | `ALL` + `filesort` | NULL | ~20 | ~100020 |

## 2. 覆盖索引与生成列

`tool_call_log` 建 `(tool_name, status, created_at)` 覆盖运营看板分组统计，避免 filesort；高频 JSON 过滤字段提升为生成列 + 索引：

```sql
args_region VARCHAR(32)
  GENERATED ALWAYS AS (JSON_UNQUOTE(JSON_EXTRACT(args_json, '$.region'))) STORED,
KEY idx_args_region (args_region)
```

## 3. 其他约束

- 禁 `SELECT *`（ORM 按列映射）；批量写入用 `INSERT ... ON DUPLICATE KEY UPDATE`（`IdempotencyKey` 走 `merge`）。
- `tool_call_log` 按 `YEAR(created_at)*100 + MONTH(created_at)` 分区，按月转储对象存储。
- 读写分离后续：审计与评测读走从库，主库只承接会话与写操作。

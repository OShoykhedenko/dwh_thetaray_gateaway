-- transactions (clientid, optime)
--   Composite index chosen over single-column because the view always
--   filters both: GROUP BY clientid AND optime::time NOT IN [08:00,10:00).
--   A single scan covers the join key and the time-window predicate,
--   eliminating a full table scan on high-volume (millions of rows) tables.
CREATE INDEX IF NOT EXISTS idx_transactions_client_time
  ON transactions (clientid, optime);

-- devicelogins (clientid, logintime)
--   Same rationale: covers the join to clients and the maintenance-window
--   filter in one index scan.
CREATE INDEX IF NOT EXISTS idx_devicelogins_client_time
  ON devicelogins (clientid, logintime);
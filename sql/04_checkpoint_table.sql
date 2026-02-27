-- Single-row table for atomic gateway checkpoint storage.
-- The checkpoint is written in the SAME transaction as thetaray_results upsert,
-- guaranteeing that "written to DB" and "checkpoint advanced" are always in sync.
-- On crash between batches the next run resumes from the last committed last_key.
CREATE TABLE IF NOT EXISTS gateway_checkpoint (
    id         INT PRIMARY KEY DEFAULT 1
                   CHECK (id = 1),   -- enforce single row
    last_key   TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- thetaray_results (day)
--   The Airflow verify_results task and all writeback queries filter by day.
--   Without this index, COUNT(*) WHERE day = %s is a sequential scan
--   once results accumulate across many dates.
--   Defined here (after 03_results_table.sql) to respect creation order.
CREATE INDEX IF NOT EXISTS idx_thetaray_results_day
  ON thetaray_results (day);

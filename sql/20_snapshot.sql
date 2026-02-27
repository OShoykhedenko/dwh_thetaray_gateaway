-- 04_snapshot.sql
-- Snapshot table + example extraction for yesterday

CREATE TABLE IF NOT EXISTS daily_monitoring_snapshot (
  extraction_timestamp    timestamptz NOT NULL,
  day                     date        NOT NULL,
  client_id               bigint      NOT NULL,
  client_name             text        NULL,
  tx_count                integer     NOT NULL,
  tx_sum                  numeric     NOT NULL,
  login_count             integer     NOT NULL,
  unique_devices_count    integer     NOT NULL,
  devices                 text[]      NOT NULL,
  PRIMARY KEY (extraction_timestamp, day, client_id)
);

-- Helpful index for querying snapshots by business date
CREATE INDEX IF NOT EXISTS ix_dms_day_client
  ON daily_monitoring_snapshot(day, client_id);

-- Optional: latest snapshot lookup
CREATE INDEX IF NOT EXISTS ix_dms_extraction_ts
  ON daily_monitoring_snapshot(extraction_timestamp);

-- Example: take snapshot for yesterday
INSERT INTO daily_monitoring_snapshot (
  extraction_timestamp,
  day,
  client_id,
  client_name,
  tx_count,
  tx_sum,
  login_count,
  unique_devices_count,
  devices
)
SELECT
  NOW() AS extraction_timestamp,
  v.day,
  v.client_id,
  v.client_name,
  v.tx_count,
  v.tx_sum,
  v.login_count,
  v.unique_devices_count,
  v.devices
FROM v_dailymonitoring v
WHERE v.day = (CURRENT_DATE - INTERVAL '1 day')::date;
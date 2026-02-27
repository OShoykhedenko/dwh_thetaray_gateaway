CREATE OR REPLACE VIEW v_dailymonitoring AS
WITH tx AS (
  SELECT
    clientid,
    DATE(optime) AS day,
    COUNT(*) AS tx_count,
    SUM(amount) AS tx_sum
  FROM transactions
  WHERE NOT (optime::time >= TIME '08:00:00' AND optime::time < TIME '10:00:00')
  GROUP BY clientid, DATE(optime)
),
lg AS (
  SELECT
    clientid,
    DATE(logintime) AS day,
    COUNT(*) AS login_count,
    COUNT(DISTINCT deviceid) AS unique_devices_count,
    ARRAY_AGG(DISTINCT deviceid) AS devices
  FROM devicelogins
  WHERE NOT (logintime::time >= TIME '08:00:00' AND logintime::time < TIME '10:00:00')
  GROUP BY clientid, DATE(logintime)
),
days AS (
  SELECT clientid, day FROM tx
  UNION
  SELECT clientid, day FROM lg
)
SELECT
  d.day,
  c.id AS client_id,
  c.name AS client_name,
  COALESCE(tx.tx_count, 0) AS tx_count,
  COALESCE(tx.tx_sum, 0) AS tx_sum,
  COALESCE(lg.login_count, 0) AS login_count,
  COALESCE(lg.unique_devices_count, 0) AS unique_devices_count,
  COALESCE(lg.devices, ARRAY[]::text[]) AS devices,
  (c.id::text || ':' || d.day::text) AS record_key
FROM days d
JOIN clients c ON c.id = d.clientid
LEFT JOIN tx ON tx.clientid = d.clientid AND tx.day = d.day
LEFT JOIN lg ON lg.clientid = d.clientid AND lg.day = d.day;
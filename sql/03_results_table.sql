CREATE TABLE IF NOT EXISTS thetaray_results (
  record_key   TEXT PRIMARY KEY,
  clientid     BIGINT NOT NULL,
  day          DATE NOT NULL,
  status       TEXT NOT NULL,
  external_id  BIGINT,
  updated_at   TIMESTAMP NOT NULL DEFAULT NOW(),
  raw_response JSONB
);
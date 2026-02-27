# DWH -> ThetaRay Integration Gateway

Daily batch pipeline: reads aggregated client data from a PostgreSQL view, sends it to the ThetaRay API, and writes results back to the database.

```
PostgreSQL (DWH)
  clients + transactions + devicelogins
              |
              v
     v_dailymonitoring  (SQL VIEW, filters maintenance window 08:00-10:00)
              |
              v
     Gateway Service (Python)
       extract -> send -> writeback+checkpoint  (single atomic transaction)
              |               |                        |
         fetch_batch()   send_batch()    writeback_with_checkpoint()
                        ThetaRay API         thetaray_results (UPSERT)
                        POST /ingest         gateway_checkpoint (DB)
```

**Key properties:**

- Atomic checkpoint — writeback + checkpoint advance in one DB transaction
- Idempotent writes — `ON CONFLICT (record_key) DO UPDATE`
- Cursor-based pagination — stable `record_key` keyset
- Retry on 5xx — up to 3 attempts with backoff; 4xx is fatal (no retry)
- Maintenance window filter — `NOT (08:00 <= time < 10:00)` in SQL VIEW
- Isolated test DB — `db-test` on tmpfs, never touches prod data

---

## Requirements

- Docker 20.10+
- Docker Compose 2.0+

---

## Setup

### 1. Create `.env`

```bash
cp .env.example .env
```

Minimum required values:

```env
POSTGRES_DB=dwh
POSTGRES_USER=dwh_user
POSTGRES_PASSWORD=dwh_pass
POSTGRES_PORT=5432

DB_HOST=db
DB_PORT=5432
DB_NAME=dwh
DB_USER=dwh_user
DB_PASSWORD=dwh_pass

API_URL=http://mock-api:8080/api/v1/ingest
MOCK_API_PORT=8080

TARGET_DATE=2026-02-25
BATCH_SIZE=100
CHECKPOINT_PATH=/app/state/checkpoint.json
```

### 2. Start infrastructure

```bash
docker compose up -d db mock-api
```

### 3. Run the gateway

```bash
docker compose up --build gateway
```

Expected output:

```
INFO  START target_date=2026-02-25 batch_size=100
INFO  CHECKPOINT loaded last_key=None
INFO  BATCH fetched n=2 first=1:2026-02-25 last=2:2026-02-25
INFO  BATCH sent results=2
INFO  WRITEBACK+CHECKPOINT ok n=2 last_key=2:2026-02-25
INFO  FINISH
```

---

## Running Tests

### All tests (lint + security + unit + integration)

```bash
docker compose up --build --abort-on-container-exit gateway-tests
```

Runs in order:

1. `ruff check` — linting
2. `bandit` — security scan
3. `pytest tests/unit` — unit tests (no DB)
4. `pytest tests/integration` — integration + E2E tests (against `db-test`)

### Unit tests only

```bash
docker compose run --rm gateway-tests pytest tests/unit -v -p no:warnings
```

### E2E / integration tests only

```bash
docker compose run --rm gateway-tests pytest tests/integration -v -p no:warnings
```

### Specific test file

```bash
docker compose run --rm gateway-tests pytest tests/integration/test_e2e_smoke.py -v -p no:warnings
docker compose run --rm gateway-tests pytest tests/integration/test_idempotency.py -v -p no:warnings
```

### Local (without Docker)

```bash
cd services/gateway
pip install -r requirements.txt -r requirements-dev.txt
pytest tests/unit -v
```

---

## curl Examples

Make sure `mock-api` is running:

```bash
docker compose up -d mock-api
```

### Health check

```bash
curl -s http://localhost:8080/health
```

```
ok
```

### Send a batch

```bash
curl -s -X POST http://localhost:8080/api/v1/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "items": [
      {
        "record_key": "1:2026-02-25",
        "client_id": 1,
        "client_name": "Alice",
        "day": "2026-02-25",
        "tx_count": 2,
        "tx_sum": 300.00,
        "login_count": 1,
        "unique_devices_count": 2,
        "devices": ["device-A", "device-B"]
      },
      {
        "record_key": "2:2026-02-25",
        "client_id": 2,
        "client_name": "Bob",
        "day": "2026-02-25",
        "tx_count": 1,
        "tx_sum": 50.00,
        "login_count": 2,
        "unique_devices_count": 1,
        "devices": ["device-X"]
      }
    ]
  }'
```

```json
{
  "results": [
    { "record_key": "1:2026-02-25", "status": "ok", "id": 4371 },
    { "record_key": "2:2026-02-25", "status": "flagged", "id": 8802 }
  ]
}
```

`status` is random: `ok` ~80%, `flagged` ~20%. `id` is 1000–9999.

### Empty batch

```bash
curl -s -X POST http://localhost:8080/api/v1/ingest \
  -H "Content-Type: application/json" \
  -d '{"items": []}'
```

```json
{ "results": [] }
```

### Simulate 500 error (test retry logic)

```bash
docker compose run --rm -e MOCK_FAIL_RATE=1 -p 8081:8080 mock-api &
sleep 2

curl -s -X POST http://localhost:8081/api/v1/ingest \
  -H "Content-Type: application/json" \
  -d '{"items": [{"record_key": "1:2026-02-25"}]}'
```

```json
{ "error": "temporary failure" }
```

`sender.py` retries up to 3 times on 5xx before raising `SenderError`.

### Check written results in DB

```bash
docker compose exec db psql -U dwh_user -d dwh \
  -c "SELECT record_key, clientid, day, status, external_id
      FROM thetaray_results
      ORDER BY clientid;"
```

### Check checkpoint state

```bash
docker compose exec db psql -U dwh_user -d dwh \
  -c "SELECT last_key, updated_at FROM gateway_checkpoint;"
```

### Reset checkpoint (reprocess from start)

```bash
docker compose exec db psql -U dwh_user -d dwh \
  -c "DELETE FROM gateway_checkpoint;"
```

---

## Project Structure

```
├── docker-compose.yml
├── .env.example
├── sql/
│   ├── 00_init_schema.sql       # clients, transactions, devicelogins
│   ├── 01_view.sql              # v_dailymonitoring
│   ├── 02_indexes.sql           # indexes on source tables
│   ├── 03_results_table.sql     # thetaray_results
│   ├── 04_checkpoint_table.sql  # gateway_checkpoint + idx_thetaray_results_day
│   ├── 10_seed_data.sql         # seed: Alice, Bob, Charlie
│   └── 20_snapshot.sql          # daily_monitoring_snapshot
├── services/
│   ├── gateway/
│   │   ├── src/
│   │   │   ├── main.py          # orchestration loop
│   │   │   ├── extract.py       # fetch_batch()
│   │   │   ├── sender.py        # send_batch() with retry
│   │   │   ├── dwh_writeback.py # writeback_with_checkpoint()
│   │   │   ├── checkpoint.py    # file-based checkpoint (unit tests)
│   │   │   ├── types.py         # MonitoringRow, ApiResult TypedDicts
│   │   │   ├── config.py        # env var accessors
│   │   │   ├── db.py            # get_connection()
│   │   │   └── logging_setup.py
│   │   └── tests/
│   │       ├── unit/            # 38 tests, no DB
│   │       └── integration/     # 14 tests, uses db-test
│   └── mock-api/
│       └── app.py               # Flask: GET /health, POST /api/v1/ingest
└── airflow/
    └── dag_dwh_thetaray_gateway.py
```

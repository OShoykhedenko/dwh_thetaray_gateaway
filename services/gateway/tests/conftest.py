"""Pytest fixtures for integration and E2E tests."""
import os
import tempfile

import psycopg2
import pytest


@pytest.fixture(scope="session")
def db_connection_params():
    """DB connection params from environment variables."""
    return {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "5432")),
        "database": os.getenv("DB_NAME", "dwh"),
        "user": os.getenv("DB_USER", "dwh_user"),
        "password": os.getenv("DB_PASSWORD", "dwh_pass"),
    }


@pytest.fixture(scope="function")
def db_connection(db_connection_params):
    """Per-test DB connection. Rolls back all changes after the test."""
    conn = psycopg2.connect(**db_connection_params)
    conn.autocommit = False

    yield conn

    conn.rollback()
    conn.close()


@pytest.fixture(scope="function")
def db_connection_autocommit(db_connection_params):
    """Per-test DB connection with autocommit. Changes are NOT rolled back."""
    conn = psycopg2.connect(**db_connection_params)
    conn.autocommit = True

    yield conn

    conn.close()


@pytest.fixture(scope="function")
def clean_test_data(db_connection_autocommit):
    """Deletes test rows (client_id >= 9000) before and after each test."""
    conn = db_connection_autocommit

    def cleanup():
        with conn.cursor() as cur:
            cur.execute("DELETE FROM thetaray_results WHERE clientid >= 9000;")
            cur.execute("DELETE FROM gateway_checkpoint WHERE id = 1;")
            cur.execute("DELETE FROM devicelogins WHERE clientid >= 9000;")
            cur.execute("DELETE FROM transactions WHERE clientid >= 9000;")
            cur.execute("DELETE FROM clients WHERE id >= 9000;")
            conn.commit()

    cleanup()
    yield conn
    cleanup()


@pytest.fixture(scope="function")
def temp_checkpoint():
    """Temporary checkpoint file, removed after the test."""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        checkpoint_path = f.name
        f.write("{}")

    yield checkpoint_path

    try:
        os.unlink(checkpoint_path)
    except OSError:
        pass


@pytest.fixture(scope="function")
def sample_rows():
    """Sample rows for unit tests."""
    return [
        {"record_key": "9000:2026-02-25", "client_id": 9000, "client_name": "Test User 1", "day": "2026-02-25", "tx_count": 5, "tx_sum": 100.00},
        {"record_key": "9001:2026-02-25", "client_id": 9001, "client_name": "Test User 2", "day": "2026-02-25", "tx_count": 3, "tx_sum": 50.00},
        {"record_key": "9002:2026-02-25", "client_id": 9002, "client_name": "Test User 3", "day": "2026-02-25", "tx_count": 7, "tx_sum": 250.00},
        {"record_key": "9003:2026-02-25", "client_id": 9003, "client_name": "Test User 4", "day": "2026-02-25", "tx_count": 2, "tx_sum": 75.00},
        {"record_key": "9004:2026-02-25", "client_id": 9004, "client_name": "Test User 5", "day": "2026-02-25", "tx_count": 9, "tx_sum": 500.00},
    ]


@pytest.fixture(scope="function")
def test_target_date():
    """Target date used across E2E tests."""
    return "2026-02-25"


@pytest.fixture(scope="function")
def seed_test_data(clean_test_data, test_target_date):
    """Inserts isolated test clients/transactions/logins (client_id >= 9000)."""
    conn = clean_test_data
    target_date = test_target_date

    test_clients = [
        (9000, "E2E Test Client 1"),
        (9001, "E2E Test Client 2"),
        (9002, "E2E Test Client 3"),
    ]

    with conn.cursor() as cur:
        for client_id, client_name in test_clients:
            cur.execute(
                "INSERT INTO clients (id, name) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING;",
                (client_id, client_name),
            )
            conn.commit()

        for client_id, _client_name in test_clients:
            for i in range(3):  # 3 transactions per client
                cur.execute(
                    "INSERT INTO transactions (clientid, optime, amount) VALUES (%s, %s, %s);",
                    (client_id, f"{target_date} {10 + i + 2}:00:00", 100.00 + i * 10),
                )
            conn.commit()

        for client_id, _client_name in test_clients:
            cur.execute(
                "INSERT INTO devicelogins (clientid, deviceid, logintime) VALUES (%s, %s, %s);",
                (client_id, f"device-{client_id}", f"{target_date} 11:00:00"),
            )
            conn.commit()

    yield {
        "target_date": target_date,
        "client_ids": [c[0] for c in test_clients],
        "expected_count": len(test_clients),
    }


@pytest.fixture(scope="function")
def mock_api_url():
    """API URL: Docker service name when running inside Docker, localhost otherwise."""
    if os.getenv("DOCKER_ENV"):
        return "http://mock-api:8080/api/v1/ingest"
    return os.getenv("API_URL", "http://localhost:8080/api/v1/ingest")


@pytest.fixture(scope="function")
def monkeypatch_env_for_tests(monkeypatch, test_target_date, mock_api_url):
    """Patches env vars for tests and reloads config before/after."""
    monkeypatch.setenv("TARGET_DATE", test_target_date)
    monkeypatch.setenv("BATCH_SIZE", "10")
    monkeypatch.setenv("API_URL", mock_api_url)

    import importlib

    import src.config
    importlib.reload(src.config)

    yield

    importlib.reload(src.config)

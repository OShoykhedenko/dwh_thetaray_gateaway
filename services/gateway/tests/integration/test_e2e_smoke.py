"""End-to-end integration tests for the full pipeline."""
import json
import time

import pytest

from src.dwh_writeback import load_checkpoint_db, writeback_with_checkpoint
from src.extract import fetch_batch
from src.sender import send_batch


def _get_conn():
    """Helper: get a raw DB connection using src.db.get_connection()."""
    from src.db import get_connection
    return get_connection()


def _insert_test_client(cur, conn, client_id, client_name):
    cur.execute(
        "INSERT INTO clients (id, name) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING;",
        (client_id, client_name),
    )
    conn.commit()


def _insert_test_transaction(cur, conn, client_id, target_date, hour=11, amount=100.00):
    cur.execute(
        "INSERT INTO transactions (clientid, optime, amount) VALUES (%s, %s, %s);",
        (client_id, f"{target_date} {hour:02d}:00:00", amount),
    )
    conn.commit()


def _insert_test_login(cur, conn, client_id, target_date, device_suffix=""):
    cur.execute(
        "INSERT INTO devicelogins (clientid, deviceid, logintime) VALUES (%s, %s, %s);",
        (client_id, f"device-{client_id}{device_suffix}", f"{target_date} 11:30:00"),
    )
    conn.commit()


def test_e2e_full_pipeline(seed_test_data, monkeypatch_env_for_tests):
    """Full pipeline: extract -> send -> writeback+checkpoint (atomic) -> verify DB."""
    target_date = seed_test_data["target_date"]
    expected_count = seed_test_data["expected_count"]

    # Step 1: extract
    batch = fetch_batch(target_date, last_key=None, batch_size=100)
    test_batch = [r for r in batch if r["client_id"] >= 9000]

    assert len(test_batch) == expected_count, (
        f"Expected {expected_count} test records, got {len(test_batch)}"
    )

    for row in test_batch:
        assert "record_key" in row
        assert "client_id" in row
        assert "client_name" in row
        assert "day" in row
        assert "tx_count" in row
        assert "tx_sum" in row

    # Step 2: send
    results = send_batch(test_batch, max_retries=3)
    assert len(results) == expected_count

    for result in results:
        assert "record_key" in result
        assert "status" in result
        assert "id" in result
        assert result["status"] in ["ok", "flagged"]

    # Step 3: atomic writeback + checkpoint in one transaction
    last_key = test_batch[-1]["record_key"]
    writeback_count = writeback_with_checkpoint(results, last_key=last_key)
    assert writeback_count == expected_count

    # Step 4: verify checkpoint was persisted to DB
    assert load_checkpoint_db() == last_key

    # Step 5: verify DB rows
    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM thetaray_results WHERE clientid >= 9000 AND day = %s",
                (target_date,),
            )
            db_count = cur.fetchone()[0]
            assert db_count == expected_count

            cur.execute(
                """
                SELECT record_key, clientid, day, status, external_id, raw_response
                FROM thetaray_results WHERE clientid >= 9000 AND day = %s ORDER BY clientid
                """,
                (target_date,),
            )
            for record_key, clientid, day, status, external_id, raw_response in cur.fetchall():
                assert record_key is not None
                assert clientid >= 9000
                assert str(day) == target_date
                assert status in ["ok", "flagged"]
                assert external_id is not None
                parsed = json.loads(raw_response) if isinstance(raw_response, str) else raw_response
                assert "id" in parsed
                assert "status" in parsed
    finally:
        conn.close()

    print(f"✅ E2E Test PASSED: {expected_count} records processed successfully")


def test_e2e_batching_with_large_dataset(
    clean_test_data, test_target_date, monkeypatch_env_for_tests
):
    """E2E test: large dataset processing in batches (25 clients, batch_size=10)."""
    conn = clean_test_data
    target_date = test_target_date
    batch_size = 10
    total_clients = 25

    with conn.cursor() as cur:
        for i in range(total_clients):
            client_id = 9100 + i
            _insert_test_client(cur, conn, client_id, f"Batch Test Client {i}")
            _insert_test_transaction(cur, conn, client_id, target_date)
            _insert_test_login(cur, conn, client_id, target_date)

    last_key = None
    total_processed = 0
    batch_count = 0
    fetch_count = 0

    while True:
        fetch_count += 1
        batch = fetch_batch(target_date, last_key=last_key, batch_size=batch_size)
        test_batch = [r for r in batch if 9100 <= r["client_id"] < 9125]

        if not test_batch:
            break

        batch_count += 1
        results = send_batch(test_batch, max_retries=3)
        last_key = test_batch[-1]["record_key"]
        writeback_with_checkpoint(results, last_key=last_key)
        total_processed += len(test_batch)

        if fetch_count > 10:
            raise Exception("Too many batches, possible infinite loop")

    assert total_processed == total_clients, f"Expected {total_clients}, processed {total_processed}"
    assert batch_count == 3, f"Expected 3 batches, got {batch_count}"

    # Checkpoint advanced to last processed key
    assert load_checkpoint_db() == last_key

    conn_check = _get_conn()
    try:
        with conn_check.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM thetaray_results WHERE clientid >= 9100 AND clientid < 9125 AND day = %s",
                (target_date,),
            )
            assert cur.fetchone()[0] == total_clients
    finally:
        conn_check.close()

    print(f"✅ Batching Test PASSED: {total_processed} records in {batch_count} batches")


def test_e2e_resume_after_interruption(
    clean_test_data, test_target_date, monkeypatch_env_for_tests
):
    """E2E test: resume after interruption."""
    conn = clean_test_data
    target_date = test_target_date
    total_clients = 10

    with conn.cursor() as cur:
        for i in range(total_clients):
            client_id = 9200 + i
            _insert_test_client(cur, conn, client_id, f"Resume Test Client {i}")
            _insert_test_transaction(cur, conn, client_id, target_date)
            _insert_test_login(cur, conn, client_id, target_date)

    all_records = fetch_batch(target_date, last_key=None, batch_size=1000)
    our_records = [r for r in all_records if 9200 <= r["client_id"] < 9210]
    assert len(our_records) == total_clients, f"Expected {total_clients} records, got {len(our_records)}"

    # First run — first 5 records, checkpoint stored atomically in DB
    first_batch = our_records[:5]
    last_key_1 = first_batch[-1]["record_key"]
    results1 = send_batch(first_batch, max_retries=3)
    writeback_with_checkpoint(results1, last_key=last_key_1)

    # Second run — load checkpoint from DB and resume
    loaded_checkpoint = load_checkpoint_db()
    assert loaded_checkpoint == last_key_1

    second_batch_all = fetch_batch(target_date, last_key=loaded_checkpoint, batch_size=1000)
    second_batch = [r for r in second_batch_all if 9200 <= r["client_id"] < 9210]
    assert len(second_batch) == 5

    keys1 = {r["record_key"] for r in first_batch}
    keys2 = {r["record_key"] for r in second_batch}
    assert len(keys1 & keys2) == 0, "Duplicate records between batches!"

    results2 = send_batch(second_batch, max_retries=3)
    writeback_with_checkpoint(results2, last_key=second_batch[-1]["record_key"])

    conn_check = _get_conn()
    try:
        with conn_check.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM thetaray_results WHERE clientid >= 9200 AND clientid < 9210 AND day = %s",
                (target_date,),
            )
            assert cur.fetchone()[0] == total_clients

            cur.execute(
                """
                SELECT record_key, COUNT(*) FROM thetaray_results
                WHERE clientid >= 9200 AND clientid < 9210 AND day = %s
                GROUP BY record_key HAVING COUNT(*) > 1
                """,
                (target_date,),
            )
            assert cur.fetchall() == [], "Found duplicate record_keys!"
    finally:
        conn_check.close()

    print(f"✅ Resume Test PASSED: {total_clients} records processed without duplicates")


def test_e2e_idempotent_reruns(seed_test_data, monkeypatch_env_for_tests):
    """E2E test: idempotency — re-run does not create duplicates."""
    target_date = seed_test_data["target_date"]
    expected_count = seed_test_data["expected_count"]

    # First run
    batch1 = fetch_batch(target_date, last_key=None, batch_size=100)
    test_batch1 = [r for r in batch1 if 9000 <= r["client_id"] < 9003]
    assert len(test_batch1) == expected_count

    last_key = test_batch1[-1]["record_key"]
    results1 = send_batch(test_batch1, max_retries=3)
    writeback_with_checkpoint(results1, last_key=last_key)

    # Second run — checkpoint from DB, fetch returns empty
    loaded_checkpoint = load_checkpoint_db()
    assert loaded_checkpoint == last_key

    batch2 = fetch_batch(target_date, last_key=loaded_checkpoint, batch_size=100)
    test_batch2 = [r for r in batch2 if 9000 <= r["client_id"] < 9003]
    assert len(test_batch2) == 0, f"Expected empty batch on rerun, got {len(test_batch2)}"

    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM thetaray_results WHERE clientid >= 9000 AND clientid < 9003 AND day = %s",
                (target_date,),
            )
            assert cur.fetchone()[0] == expected_count
    finally:
        conn.close()

    print(f"✅ Idempotency Test PASSED: {expected_count} records, no duplicates")


def test_e2e_error_recovery_with_retry(
    seed_test_data, monkeypatch_env_for_tests, monkeypatch
):
    """E2E test: API error recovery with retry."""
    from unittest.mock import MagicMock, patch

    target_date = seed_test_data["target_date"]

    batch = fetch_batch(target_date, last_key=None, batch_size=100)
    test_batch = [r for r in batch if 9000 <= r["client_id"] < 9003]
    assert len(test_batch) > 0, "No test data found"

    call_count = [0]

    def mock_post_with_retry(*args, **kwargs):
        call_count[0] += 1
        mock_response = MagicMock()
        if call_count[0] == 1:
            # First attempt: simulate a 500 response (retryable)
            mock_response.status_code = 500
            mock_response.text = "temporary failure"
            return mock_response
        else:
            # Second attempt: success
            mock_response.status_code = 200
            mock_response.raise_for_status.return_value = None
            mock_response.json.return_value = {
                "results": [
                    {"record_key": r["record_key"], "status": "ok", "id": 12345 + i}
                    for i, r in enumerate(test_batch)
                ]
            }
            return mock_response

    with patch("requests.Session.post", side_effect=mock_post_with_retry):
        results = send_batch(test_batch, max_retries=3)
        assert len(results) > 0
        assert call_count[0] == 2

    last_key = test_batch[-1]["record_key"]
    writeback_with_checkpoint(results, last_key=last_key)
    assert load_checkpoint_db() == last_key

    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM thetaray_results WHERE clientid >= 9000 AND clientid < 9003 AND day = %s",
                (target_date,),
            )
            assert cur.fetchone()[0] == len(test_batch)
    finally:
        conn.close()

    print("✅ Error Recovery Test PASSED")


def test_e2e_performance_benchmark(
    clean_test_data, test_target_date, monkeypatch_env_for_tests
):
    """E2E test: performance benchmark on 100 records."""
    conn = clean_test_data
    target_date = test_target_date
    total_clients = 100

    start_setup = time.time()
    with conn.cursor() as cur:
        for i in range(total_clients):
            client_id = 9300 + i
            _insert_test_client(cur, conn, client_id, f"Perf Test Client {i}")
            _insert_test_transaction(cur, conn, client_id, target_date)
            _insert_test_login(cur, conn, client_id, target_date)
    print(f"Setup in {time.time() - start_setup:.2f}s")

    start_processing = time.time()
    last_key = None
    total_processed = 0

    while True:
        batch = fetch_batch(target_date, last_key=last_key, batch_size=50)
        test_batch = [r for r in batch if 9300 <= r["client_id"] < 9400]
        if not test_batch:
            break
        results = send_batch(test_batch, max_retries=3)
        last_key = test_batch[-1]["record_key"]
        writeback_with_checkpoint(results, last_key=last_key)
        total_processed += len(test_batch)

    processing_time = time.time() - start_processing
    throughput = total_processed / processing_time if processing_time > 0 else 0

    assert total_processed == total_clients
    assert processing_time < 60
    assert throughput > 1

    print(f"✅ Benchmark PASSED: {throughput:.2f} rec/s")


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])

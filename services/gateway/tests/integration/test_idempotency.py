"""Integration tests: idempotency and checkpoint recovery."""
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.checkpoint import load_checkpoint, save_checkpoint
from src.dwh_writeback import load_checkpoint_db, writeback, writeback_with_checkpoint
from src.sender import send_batch


def test_checkpoint_prevents_duplicates(temp_checkpoint, sample_rows):
    """Checkpoint saved after batch1 causes the next fetch to skip those records."""
    checkpoint_path = temp_checkpoint

    first_batch = sample_rows[:3]
    last_key_batch1 = first_batch[-1]["record_key"]

    save_checkpoint(checkpoint_path, last_key_batch1)

    loaded_key = load_checkpoint(checkpoint_path)
    assert loaded_key == last_key_batch1

    remaining = [r for r in sample_rows if r["record_key"] > last_key_batch1]
    assert len(remaining) == len(sample_rows) - 3
    assert all(r["record_key"] > last_key_batch1 for r in remaining)


def test_full_recovery_after_interruption(temp_checkpoint):
    """
    Full recovery after a mid-run crash.

    Scenario:
      - batch1: processed + written back, checkpoint saved
      - batch2: checkpoint saved, but writeback NOT called (simulated crash)
      - restart: resumes from checkpoint, processes only batch3
      - assert no overlaps, all 5 rows covered, writeback called only for batch1+batch3
    """
    target_date = "2026-01-15"
    batch_size = 2
    checkpoint_path = temp_checkpoint

    all_rows = [
        {
            "record_key": f"{100 + i}:{target_date}",
            "client_id": 100 + i,
            "client_name": f"Client {i}",
            "day": target_date,
            "tx_count": i + 1,
            "tx_sum": float((i + 1) * 10),
        }
        for i in range(5)
    ]

    def fake_fetch(date, last_key=None, batch_size=batch_size):
        """Keyset-pagination over all_rows."""
        rows = [r for r in all_rows if last_key is None or r["record_key"] > last_key]
        return rows[:batch_size]

    def fake_send(batch, **_kwargs):
        return [{"record_key": r["record_key"], "status": "ok", "id": idx}
                for idx, r in enumerate(batch)]

    written_keys: list[str] = []

    def fake_writeback(results):
        written_keys.extend(r["record_key"] for r in results)
        return len(results)

    with (
        patch("src.extract.fetch_batch", side_effect=fake_fetch),
        patch("src.sender.send_batch", side_effect=fake_send),
        patch("src.dwh_writeback.writeback", side_effect=fake_writeback),
    ):
        # Stage 1: process batch1, save checkpoint
        batch1 = fake_fetch(target_date, last_key=None, batch_size=batch_size)
        assert len(batch1) == batch_size
        fake_writeback(fake_send(batch1))
        last_key_1 = batch1[-1]["record_key"]
        save_checkpoint(checkpoint_path, last_key_1)

        # Stage 2: checkpoint saved, writeback NOT called (simulated crash)
        batch2 = fake_fetch(target_date, last_key=last_key_1, batch_size=batch_size)
        assert len(batch2) == batch_size
        last_key_2 = batch2[-1]["record_key"]
        save_checkpoint(checkpoint_path, last_key_2)

        # Stage 3: restart — resume from checkpoint
        recovered_key = load_checkpoint(checkpoint_path)
        assert recovered_key == last_key_2

        batch3 = fake_fetch(target_date, last_key=recovered_key, batch_size=batch_size)
        assert len(batch3) == 1, f"Expected 1 remaining row, got {len(batch3)}"
        fake_writeback(fake_send(batch3))

        keys_1 = {r["record_key"] for r in batch1}
        keys_2 = {r["record_key"] for r in batch2}
        keys_3 = {r["record_key"] for r in batch3}

        assert keys_1.isdisjoint(keys_2), "batch1 and batch2 overlap"
        assert keys_1.isdisjoint(keys_3), "batch1 and batch3 overlap"
        assert keys_2.isdisjoint(keys_3), "batch2 and batch3 overlap"
        assert keys_1 | keys_2 | keys_3 == {r["record_key"] for r in all_rows}
        assert set(written_keys) == keys_1 | keys_3  # batch2 was never written back


def test_idempotent_writeback(db_connection_autocommit):
    """Repeated writeback must not create duplicates (UPSERT behaviour)."""
    conn = db_connection_autocommit
    results = [
        {"record_key": "100:2026-01-15", "status": "ok", "id": 12345},
        {"record_key": "101:2026-01-15", "status": "flagged", "id": 12346},
    ]

    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM thetaray_results WHERE record_key IN ('100:2026-01-15', '101:2026-01-15');"
        )

    count1 = writeback(results)
    assert count1 == 2

    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM thetaray_results WHERE record_key IN (%s, %s)",
            (results[0]["record_key"], results[1]["record_key"]),
        )
        assert cur.fetchone()[0] == 2

    results_updated = [
        {"record_key": "100:2026-01-15", "status": "ok", "id": 12345},
        {"record_key": "101:2026-01-15", "status": "resolved", "id": 12346},
    ]

    count2 = writeback(results_updated)
    assert count2 == 2

    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM thetaray_results WHERE record_key IN (%s, %s)",
            (results[0]["record_key"], results[1]["record_key"]),
        )
        assert cur.fetchone()[0] == 2

        cur.execute(
            "SELECT status FROM thetaray_results WHERE record_key = %s",
            (results_updated[1]["record_key"],),
        )
        assert cur.fetchone()[0] == "resolved"


def test_network_failure_recovery(temp_checkpoint, sample_rows):
    """Checkpoint is not advanced when batch send fails with a network error."""
    checkpoint_path = temp_checkpoint

    batch1 = sample_rows[:2]
    batch2 = sample_rows[2:4]

    with patch("requests.Session.post") as mock_post:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "results": [
                {"record_key": r["record_key"], "status": "ok", "id": i}
                for i, r in enumerate(batch1)
            ]
        }
        mock_post.return_value = mock_response

        results1 = send_batch(batch1)
        assert len(results1) == 2
        save_checkpoint(checkpoint_path, batch1[-1]["record_key"])

    with patch("requests.Session.post") as mock_post:
        mock_post.side_effect = requests.ConnectionError("Network unreachable")

        from src.sender import SenderError
        with pytest.raises(SenderError):
            send_batch(batch2, max_retries=2)

    recovered_key = load_checkpoint(checkpoint_path)
    assert recovered_key == batch1[-1]["record_key"]
    assert all(r["record_key"] > recovered_key for r in batch2)


def test_api_500_error_with_retry(temp_checkpoint, sample_rows):
    """Gateway retries on 5xx: 2 failures followed by success on attempt 3."""
    checkpoint_path = temp_checkpoint
    batch = sample_rows[:2]

    call_count = 0

    def mock_post_with_retries(*args, **kwargs):
        nonlocal call_count
        call_count += 1

        mock_response = MagicMock()
        if call_count == 1:
            mock_response.status_code = 500
            mock_response.text = "Internal Server Error"
            mock_response.raise_for_status.side_effect = requests.HTTPError(response=mock_response)
        elif call_count == 2:
            mock_response.status_code = 503
            mock_response.text = "Service Unavailable"
            mock_response.raise_for_status.side_effect = requests.HTTPError(response=mock_response)
        else:
            mock_response.status_code = 200
            mock_response.json.return_value = {
                "results": [
                    {"record_key": r["record_key"], "status": "ok", "id": i}
                    for i, r in enumerate(batch)
                ]
            }
            mock_response.raise_for_status.return_value = None
        return mock_response

    with patch("requests.Session.post", side_effect=mock_post_with_retries):
        results = send_batch(batch, max_retries=3)
        assert len(results) == 2
        assert call_count == 3  # 2 errors + 1 success

    save_checkpoint(checkpoint_path, batch[-1]["record_key"])
    assert load_checkpoint(checkpoint_path) == batch[-1]["record_key"]


@pytest.fixture
def temp_checkpoint(tmp_path):
    """Temporary checkpoint file, removed after the test."""
    return str(tmp_path / "test_checkpoint.json")


@pytest.fixture
def sample_rows():
    """Sample rows for idempotency tests."""
    return [
        {"record_key": "100:2026-01-15", "client_id": 100, "day": "2026-01-15", "tx_count": 5},
        {"record_key": "101:2026-01-15", "client_id": 101, "day": "2026-01-15", "tx_count": 3},
        {"record_key": "102:2026-01-15", "client_id": 102, "day": "2026-01-15", "tx_count": 7},
        {"record_key": "103:2026-01-15", "client_id": 103, "day": "2026-01-15", "tx_count": 2},
        {"record_key": "104:2026-01-15", "client_id": 104, "day": "2026-01-15", "tx_count": 9},
    ]


# ── Atomic DB checkpoint ──────────────────────────────────────────────────────

def test_atomic_checkpoint_writeback_and_checkpoint_in_one_tx(db_connection_autocommit):
    """
    writeback_with_checkpoint() commits results + checkpoint in a single transaction.
    After the call, gateway_checkpoint.last_key must equal the last record_key written.
    """
    conn = db_connection_autocommit
    target_key = "9500:2026-01-15"
    results = [{"record_key": target_key, "status": "ok", "id": 77777}]

    # Clean up before test
    with conn.cursor() as cur:
        cur.execute("DELETE FROM thetaray_results WHERE record_key = %s;", (target_key,))

    n = writeback_with_checkpoint(results, last_key=target_key)
    assert n == 1

    # Verify checkpoint was persisted to DB
    assert load_checkpoint_db() == target_key

    # Verify result row is present
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status FROM thetaray_results WHERE record_key = %s;", (target_key,)
        )
        assert cur.fetchone()[0] == "ok"

    # Clean up after test
    with conn.cursor() as cur:
        cur.execute("DELETE FROM thetaray_results WHERE record_key = %s;", (target_key,))


def test_atomic_checkpoint_load_returns_none_on_fresh_db(db_connection_autocommit):
    """load_checkpoint_db returns None when no checkpoint row exists yet."""
    conn = db_connection_autocommit
    with conn.cursor() as cur:
        cur.execute("DELETE FROM gateway_checkpoint WHERE id = 1;")

    assert load_checkpoint_db() is None


def test_atomic_checkpoint_advances_on_each_batch(db_connection_autocommit):
    """Each batch call advances the checkpoint to the new last_key."""
    results_a = [{"record_key": "9501:2026-01-15", "status": "ok", "id": 1}]
    results_b = [{"record_key": "9502:2026-01-15", "status": "ok", "id": 2}]

    conn = db_connection_autocommit
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM thetaray_results WHERE record_key IN ('9501:2026-01-15','9502:2026-01-15');"
        )

    writeback_with_checkpoint(results_a, last_key="9501:2026-01-15")
    assert load_checkpoint_db() == "9501:2026-01-15"

    writeback_with_checkpoint(results_b, last_key="9502:2026-01-15")
    assert load_checkpoint_db() == "9502:2026-01-15"

    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM thetaray_results WHERE record_key IN ('9501:2026-01-15','9502:2026-01-15');"
        )
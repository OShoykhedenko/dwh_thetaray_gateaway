"""Unit tests for main.py orchestration loop."""
from unittest.mock import call, patch

import src.main as main_mod


def _make_env(monkeypatch):
    monkeypatch.setenv("DB_HOST", "localhost")
    monkeypatch.setenv("DB_PORT", "5432")
    monkeypatch.setenv("DB_NAME", "dwh")
    monkeypatch.setenv("DB_USER", "u")
    monkeypatch.setenv("DB_PASSWORD", "p")
    monkeypatch.setenv("API_URL", "http://api/ingest")
    monkeypatch.setenv("TARGET_DATE", "2026-02-25")
    monkeypatch.setenv("BATCH_SIZE", "10")


@patch("src.main.setup_logging")
@patch("src.main.writeback_with_checkpoint", return_value=2)
@patch("src.main.load_checkpoint_db", return_value=None)
@patch("src.main.send_batch")
@patch("src.main.fetch_batch")
def test_main_single_batch_then_done(
    mock_fetch, mock_send, mock_load, mock_wb, mock_log, monkeypatch
):
    """main() fetches one batch, posts, writes back+checkpoint atomically, then stops."""
    _make_env(monkeypatch)

    batch = [
        {"record_key": "1:2026-02-25", "client_id": 1},
        {"record_key": "2:2026-02-25", "client_id": 2},
    ]
    results = [
        {"record_key": "1:2026-02-25", "status": "ok", "id": 1},
        {"record_key": "2:2026-02-25", "status": "flagged", "id": 2},
    ]
    mock_fetch.side_effect = [batch, []]
    mock_send.return_value = results

    main_mod.main()

    assert mock_fetch.call_count == 2
    mock_send.assert_called_once_with(batch, api_url="http://api/ingest")
    mock_wb.assert_called_once_with(results, last_key="2:2026-02-25")


@patch("src.main.setup_logging")
@patch("src.main.writeback_with_checkpoint", return_value=0)
@patch("src.main.load_checkpoint_db", return_value=None)
@patch("src.main.send_batch")
@patch("src.main.fetch_batch", return_value=[])
def test_main_empty_first_fetch_exits_immediately(
    mock_fetch, mock_send, mock_load, mock_wb, mock_log, monkeypatch
):
    """main() exits immediately when first fetch returns nothing."""
    _make_env(monkeypatch)

    main_mod.main()

    mock_fetch.assert_called_once()
    mock_send.assert_not_called()
    mock_wb.assert_not_called()


@patch("src.main.setup_logging")
@patch("src.main.writeback_with_checkpoint", return_value=1)
@patch("src.main.load_checkpoint_db", return_value="5:2026-02-25")
@patch("src.main.send_batch")
@patch("src.main.fetch_batch")
def test_main_resumes_from_checkpoint(
    mock_fetch, mock_send, mock_load, mock_wb, mock_log, monkeypatch
):
    """main() passes last_key from DB checkpoint into first fetch call."""
    _make_env(monkeypatch)

    batch = [{"record_key": "6:2026-02-25", "client_id": 6}]
    mock_fetch.side_effect = [batch, []]
    mock_send.return_value = [{"record_key": "6:2026-02-25", "status": "ok", "id": 10}]

    main_mod.main()

    # First fetch must use the loaded checkpoint key
    first_call = mock_fetch.call_args_list[0]
    assert first_call == call("2026-02-25", last_key="5:2026-02-25", batch_size=10)
    # Atomic writeback called with the new last key
    mock_wb.assert_called_once_with(
        [{"record_key": "6:2026-02-25", "status": "ok", "id": 10}],
        last_key="6:2026-02-25",
    )


@patch("src.main.setup_logging")
@patch("src.main.writeback_with_checkpoint", return_value=2)
@patch("src.main.load_checkpoint_db", return_value=None)
@patch("src.main.send_batch")
@patch("src.main.fetch_batch")
def test_main_multiple_batches(
    mock_fetch, mock_send, mock_load, mock_wb, mock_log, monkeypatch
):
    """main() iterates through multiple batches until fetch returns empty."""
    _make_env(monkeypatch)

    batch1 = [{"record_key": "1:2026-02-25"}, {"record_key": "2:2026-02-25"}]
    batch2 = [{"record_key": "3:2026-02-25"}, {"record_key": "4:2026-02-25"}]
    mock_fetch.side_effect = [batch1, batch2, []]
    mock_send.return_value = [{"record_key": "x", "status": "ok", "id": 1}]

    main_mod.main()

    assert mock_fetch.call_count == 3
    assert mock_send.call_count == 2
    # writeback_with_checkpoint called once per batch with correct last_key
    assert mock_wb.call_count == 2
    assert mock_wb.call_args_list[0].kwargs["last_key"] == "2:2026-02-25"
    assert mock_wb.call_args_list[1].kwargs["last_key"] == "4:2026-02-25"

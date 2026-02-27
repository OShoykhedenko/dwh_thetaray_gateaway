import logging
from unittest.mock import MagicMock, patch

import pytest

from src.extract import fetch_batch


def _make_conn_with_rows(rows):
    """Build a mock connection that returns the given rows from cursor.fetchall()."""
    cur = MagicMock()
    cur.fetchall.return_value = rows

    cursor_cm = MagicMock()
    cursor_cm.__enter__.return_value = cur
    cursor_cm.__exit__.return_value = False

    conn = MagicMock()
    conn.cursor.return_value = cursor_cm

    conn_cm = MagicMock()
    conn_cm.__enter__.return_value = conn
    conn_cm.__exit__.return_value = False

    return conn_cm, conn, cur


@patch("src.extract.get_connection")
def test_fetch_batch_executes_query_with_params(get_connection_mock, caplog):
    caplog.set_level(logging.INFO, logger="src.extract")

    rows = [{"record_key": "1:2026-02-25"}, {"record_key": "2:2026-02-25"}]
    conn_cm, conn, cur = _make_conn_with_rows(rows)
    get_connection_mock.return_value = conn_cm

    res = fetch_batch("2026-02-25", None, 100)

    assert res == rows
    assert conn.cursor.called

    assert cur.execute.call_count == 1
    args, kwargs = cur.execute.call_args
    query, params = args
    assert "FROM v_dailymonitoring" in query
    assert params == ("2026-02-25", None, None, 100)

    assert any("BATCH fetched n=2" in r.getMessage() for r in caplog.records)


@patch("src.extract.get_connection")
def test_fetch_batch_with_last_key_filters(get_connection_mock):
    rows = [{"record_key": "5:2026-02-25"}]
    conn_cm, conn, cur = _make_conn_with_rows(rows)
    get_connection_mock.return_value = conn_cm

    _ = fetch_batch("2026-02-25", "4:2026-02-25", 10)

    args, _ = cur.execute.call_args
    _, params = args
    assert params == ("2026-02-25", "4:2026-02-25", "4:2026-02-25", 10)


@patch("src.extract.get_connection")
def test_fetch_batch_empty_logs_n0(get_connection_mock, caplog):
    caplog.set_level(logging.INFO, logger="src.extract")

    rows = []
    conn_cm, conn, cur = _make_conn_with_rows(rows)
    get_connection_mock.return_value = conn_cm

    res = fetch_batch("2026-02-25", None, 100)

    assert res == []
    assert any("BATCH fetched n=0" in r.getMessage() for r in caplog.records)


def test_fetch_batch_validates_args():
    with pytest.raises(ValueError):
        fetch_batch("", None, 10)

    with pytest.raises(ValueError):
        fetch_batch("2026-02-25", None, 0)

    with pytest.raises(ValueError):
        fetch_batch("2026-02-25", None, -1)

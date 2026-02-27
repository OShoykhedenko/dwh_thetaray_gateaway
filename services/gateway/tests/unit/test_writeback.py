import json
from unittest.mock import Mock

import pytest

import src.dwh_writeback as wb


def _mk_conn_cursor():
    cur = Mock()
    conn = Mock()
    conn.__enter__ = Mock(return_value=conn)
    conn.__exit__ = Mock(return_value=None)
    cur.__enter__ = Mock(return_value=cur)
    cur.__exit__ = Mock(return_value=None)
    conn.cursor.return_value = cur
    return conn, cur


def test_writeback_empty_returns_0(monkeypatch, caplog):
    caplog.set_level("INFO")
    conn, _ = _mk_conn_cursor()

    monkeypatch.setattr(wb, "get_connection", lambda: conn)
    ev = Mock()
    monkeypatch.setattr(wb, "execute_values", ev)

    assert wb.writeback([]) == 0
    ev.assert_not_called()
    conn.commit.assert_not_called()


def test_writeback_happy_path_parses_clientid_day_and_commits(monkeypatch):
    conn, cur = _mk_conn_cursor()
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    ev = Mock()
    monkeypatch.setattr(wb, "execute_values", ev)

    results = [
        {"record_key": "1:2026-02-25", "status": "ok", "id": 123},
        {"record_key": "2:2026-02-26", "status": "flagged", "external_id": 999, "x": "y"},
    ]

    n = wb.writeback(results)
    assert n == 2

    args, kwargs = ev.call_args
    assert args[0] is cur
    rows = args[2]
    assert len(rows) == 2

    rk1, clientid1, day1, st1, ext1, raw1 = rows[0]
    assert rk1 == "1:2026-02-25"
    assert clientid1 == 1
    assert str(day1) == "2026-02-25"
    assert st1 == "ok"
    assert ext1 == 123
    assert json.loads(raw1)["record_key"] == "1:2026-02-25"

    rk2, clientid2, day2, st2, ext2, raw2 = rows[1]
    assert rk2 == "2:2026-02-26"
    assert clientid2 == 2
    assert str(day2) == "2026-02-26"
    assert st2 == "flagged"
    assert ext2 == 999
    assert json.loads(raw2)["x"] == "y"

    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()


def test_writeback_invalid_record_key_raises_before_db(monkeypatch):
    conn, _ = _mk_conn_cursor()
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    ev = Mock()
    monkeypatch.setattr(wb, "execute_values", ev)

    with pytest.raises(ValueError):
        wb.writeback([{"record_key": "badkey", "status": "ok", "id": 1}])

    ev.assert_not_called()
    conn.commit.assert_not_called()


def test_writeback_invalid_status_raises_before_db(monkeypatch):
    conn, _ = _mk_conn_cursor()
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    ev = Mock()
    monkeypatch.setattr(wb, "execute_values", ev)

    with pytest.raises(ValueError):
        wb.writeback([{"record_key": "1:2026-02-25", "status": "", "id": 1}])

    ev.assert_not_called()
    conn.commit.assert_not_called()


def test_writeback_db_error_rolls_back_and_reraises(monkeypatch):
    conn, _ = _mk_conn_cursor()
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    def boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(wb, "execute_values", boom)

    with pytest.raises(RuntimeError):
        wb.writeback([{"record_key": "1:2026-02-25", "status": "ok", "id": 1}])

    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


# ── writeback_with_checkpoint ────────────────────────────────────────────────

def test_writeback_with_checkpoint_commits_once(monkeypatch):
    """Both the upsert and the checkpoint query run in one transaction."""
    conn, cur = _mk_conn_cursor()
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    ev = Mock()
    monkeypatch.setattr(wb, "execute_values", ev)

    results = [{"record_key": "1:2026-02-25", "status": "ok", "id": 10}]
    n = wb.writeback_with_checkpoint(results, last_key="1:2026-02-25")

    assert n == 1
    ev.assert_called_once()
    # checkpoint upsert must have been executed
    cur.execute.assert_called_once()
    assert "gateway_checkpoint" in cur.execute.call_args[0][0]
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()


def test_writeback_with_checkpoint_rolls_back_on_error(monkeypatch):
    """If DB fails, both writeback and checkpoint are rolled back together."""
    conn, _ = _mk_conn_cursor()
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    def boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(wb, "execute_values", boom)

    with pytest.raises(RuntimeError):
        wb.writeback_with_checkpoint(
            [{"record_key": "1:2026-02-25", "status": "ok", "id": 1}],
            last_key="1:2026-02-25",
        )

    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_writeback_with_checkpoint_empty_results_skips_db(monkeypatch):
    conn, _ = _mk_conn_cursor()
    monkeypatch.setattr(wb, "get_connection", lambda: conn)
    ev = Mock()
    monkeypatch.setattr(wb, "execute_values", ev)

    assert wb.writeback_with_checkpoint([], last_key="x:2026-02-25") == 0
    ev.assert_not_called()
    conn.commit.assert_not_called()


def test_writeback_with_checkpoint_invalid_last_key_raises(monkeypatch):
    conn, _ = _mk_conn_cursor()
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    with pytest.raises(ValueError, match="last_key"):
        wb.writeback_with_checkpoint(
            [{"record_key": "1:2026-02-25", "status": "ok", "id": 1}],
            last_key="",
        )


# ── load_checkpoint_db ───────────────────────────────────────────────────────

def test_load_checkpoint_db_returns_last_key(monkeypatch):
    conn, cur = _mk_conn_cursor()
    cur.fetchone.return_value = ("99:2026-02-25",)
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    assert wb.load_checkpoint_db() == "99:2026-02-25"


def test_load_checkpoint_db_returns_none_when_no_row(monkeypatch):
    conn, cur = _mk_conn_cursor()
    cur.fetchone.return_value = None
    monkeypatch.setattr(wb, "get_connection", lambda: conn)

    assert wb.load_checkpoint_db() is None

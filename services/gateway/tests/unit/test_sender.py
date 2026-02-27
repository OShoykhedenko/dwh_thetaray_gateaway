from unittest.mock import Mock

import pytest
import requests

from src.sender import SenderError, send_batch


def test_send_batch_empty_returns_empty_list():
    assert send_batch([], api_url="http://example/api") == []


def test_send_batch_uses_env_api_url_by_default(monkeypatch):
    monkeypatch.setenv("API_URL", "http://env/api")

    session = Mock()
    resp = Mock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"results": [{"ok": True}]}
    session.post.return_value = resp

    out = send_batch([{"x": 1}], session=session, max_retries=1)

    assert out == [{"ok": True}]
    session.post.assert_called_once()
    called_url = session.post.call_args[0][0]
    assert called_url == "http://env/api"


def test_send_batch_success_parses_results(caplog):
    caplog.set_level("INFO")

    session = Mock()
    resp = Mock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "results": [{"record_key": "1:2026-02-25", "status": "ok", "id": 123}]
    }
    session.post.return_value = resp

    out = send_batch([{"x": 1}], api_url="http://example/api", session=session, max_retries=1)

    assert out == [{"record_key": "1:2026-02-25", "status": "ok", "id": 123}]
    session.post.assert_called_once()


def test_send_batch_non_json_raises_sendererror():
    session = Mock()
    resp = Mock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.side_effect = ValueError("no json")
    session.post.return_value = resp

    with pytest.raises(SenderError):
        send_batch([{"x": 1}], api_url="http://example/api", session=session, max_retries=1)


def test_send_batch_unexpected_shape_raises_sendererror():
    session = Mock()
    resp = Mock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"nope": 1}
    session.post.return_value = resp

    with pytest.raises(SenderError):
        send_batch([{"x": 1}], api_url="http://example/api", session=session, max_retries=1)


def test_send_batch_retries_on_5xx_then_success(monkeypatch):
    monkeypatch.setattr("src.sender.time.sleep", lambda *_: None)

    session = Mock()

    resp1 = Mock()
    resp1.status_code = 500
    resp1.text = "boom"

    resp2 = Mock()
    resp2.status_code = 200
    resp2.raise_for_status.return_value = None
    resp2.json.return_value = {"results": [{"ok": True}]}

    session.post.side_effect = [resp1, resp2]

    out = send_batch(
        [{"x": 1}], api_url="http://example/api", session=session, max_retries=2, timeout_s=1
    )

    assert out == [{"ok": True}]
    assert session.post.call_count == 2


def test_send_batch_retries_on_timeout_then_success(monkeypatch):
    monkeypatch.setattr("src.sender.time.sleep", lambda *_: None)

    session = Mock()

    resp2 = Mock()
    resp2.status_code = 200
    resp2.raise_for_status.return_value = None
    resp2.json.return_value = {"results": [{"ok": True}]}

    session.post.side_effect = [requests.Timeout("t"), resp2]

    out = send_batch([{"x": 1}], api_url="http://example/api", session=session, max_retries=2)

    assert out == [{"ok": True}]
    assert session.post.call_count == 2


def test_send_batch_4xx_is_fatal_no_retry():
    session = Mock()

    resp = Mock()
    resp.status_code = 400
    http_err = requests.HTTPError("bad request")
    http_err.response = resp
    resp.raise_for_status.side_effect = http_err

    session.post.return_value = resp

    with pytest.raises(requests.HTTPError):
        send_batch([{"x": 1}], api_url="http://example/api", session=session, max_retries=3)

    assert session.post.call_count == 1


def test_send_batch_exhaust_retries_raises_sendererror(monkeypatch):
    monkeypatch.setattr("src.sender.time.sleep", lambda *_: None)

    session = Mock()
    resp = Mock()
    resp.status_code = 503
    resp.text = "down"
    session.post.return_value = resp

    with pytest.raises(SenderError):
        send_batch([{"x": 1}], api_url="http://example/api", session=session, max_retries=2)

    assert session.post.call_count == 2

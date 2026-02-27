import json
import logging

import pytest

from src.checkpoint import load_checkpoint, save_checkpoint

LOGGER_NAME = "src.checkpoint"


def _messages(caplog):
    return [r.getMessage() for r in caplog.records]


def test_load_checkpoint_empty_path_returns_none(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    assert load_checkpoint("") is None


def test_load_checkpoint_missing_file_returns_none(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    p = tmp_path / "nope.json"

    assert load_checkpoint(str(p)) is None
    # missing checkpoint is normal -> should not warn
    assert not any(r.levelname == "WARNING" for r in caplog.records)


def test_load_checkpoint_empty_file_returns_none(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    p = tmp_path / "checkpoint.json"
    p.write_text("", encoding="utf-8")

    assert load_checkpoint(str(p)) is None
    # empty checkpoint is normal -> should not warn
    assert not any(r.levelname == "WARNING" for r in caplog.records)


def test_load_checkpoint_invalid_json_returns_none_and_warns(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    p = tmp_path / "checkpoint.json"
    p.write_text("{not json", encoding="utf-8")

    assert load_checkpoint(str(p)) is None
    assert any("Checkpoint invalid JSON" in m for m in _messages(caplog))


def test_load_checkpoint_json_not_object_returns_none_and_warns(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    p = tmp_path / "checkpoint.json"
    p.write_text(json.dumps(["x"]), encoding="utf-8")

    assert load_checkpoint(str(p)) is None
    assert any("Checkpoint JSON is not an object" in m for m in _messages(caplog))


def test_load_checkpoint_missing_last_key_returns_none_and_warns(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    p = tmp_path / "checkpoint.json"
    p.write_text(json.dumps({"updated_at": "2026-01-01T00:00:00Z"}), encoding="utf-8")

    assert load_checkpoint(str(p)) is None
    assert any("Checkpoint missing/invalid last_key" in m for m in _messages(caplog))


def test_load_checkpoint_valid_returns_last_key(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    p = tmp_path / "checkpoint.json"
    p.write_text(json.dumps({"last_key": "2:2026-02-25"}), encoding="utf-8")

    assert load_checkpoint(str(p)) == "2:2026-02-25"
    # valid load should not warn
    assert not any(r.levelname == "WARNING" for r in caplog.records)


def test_save_checkpoint_invalid_args_raises(tmp_path):
    p = tmp_path / "checkpoint.json"
    with pytest.raises(ValueError):
        save_checkpoint("", "x")
    with pytest.raises(ValueError):
        save_checkpoint(str(p), "")
    with pytest.raises(ValueError):
        save_checkpoint(str(p), None)  # type: ignore[arg-type]


def test_save_checkpoint_writes_json_and_loads_back(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    p = tmp_path / "state" / "checkpoint.json"

    save_checkpoint(str(p), "10:2026-02-26")

    assert p.exists()
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["last_key"] == "10:2026-02-26"
    assert isinstance(data.get("updated_at"), str)
    assert data["updated_at"].endswith("Z")

    assert load_checkpoint(str(p)) == "10:2026-02-26"

    leftovers = [
        x.name
        for x in p.parent.iterdir()
        if x.name.startswith(".checkpoint.") and x.name.endswith(".tmp")
    ]
    assert leftovers == []


def test_save_checkpoint_overwrites(tmp_path):
    p = tmp_path / "checkpoint.json"

    save_checkpoint(str(p), "A")
    assert json.loads(p.read_text(encoding="utf-8"))["last_key"] == "A"

    save_checkpoint(str(p), "B")
    assert json.loads(p.read_text(encoding="utf-8"))["last_key"] == "B"

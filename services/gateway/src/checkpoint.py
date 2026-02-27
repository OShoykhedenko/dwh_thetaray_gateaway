import json
import logging
import os
import tempfile
from datetime import UTC, datetime

logger = logging.getLogger(__name__)


def load_checkpoint(path: str) -> str | None:
    """
    Returns last_key from checkpoint file or None if:
      - file does not exist
      - file is empty / invalid JSON
      - structure is not as expected
      - cannot be read
    """
    if not path:
        logger.debug("Checkpoint path is empty")
        return None

    if not os.path.exists(path):
        logger.debug("Checkpoint not found: %s", path)
        return None

    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
            if not raw:
                logger.debug("Checkpoint file is empty: %s", path)
                return None

            data = json.loads(raw)
            if not isinstance(data, dict):
                logger.warning("Checkpoint JSON is not an object: %s", path)
                return None

            last_key = data.get("last_key")
            if isinstance(last_key, str) and last_key:
                return last_key

            logger.warning("Checkpoint missing/invalid last_key: %s", path)
            return None

    except json.JSONDecodeError as e:
        logger.warning("Checkpoint invalid JSON: %s (%s)", path, e)
        return None
    except (OSError, UnicodeDecodeError) as e:
        logger.warning("Checkpoint read error: %s (%s)", path, e)
        return None


def save_checkpoint(path: str, last_key: str) -> None:
    """
    Atomically writes checkpoint JSON:
      - writes to temp file in same directory
      - fsync
      - os.replace -> atomic on POSIX
    """
    if not path:
        raise ValueError("checkpoint path is empty")
    if not isinstance(last_key, str) or not last_key:
        raise ValueError("last_key must be a non-empty string")

    dirpath = os.path.dirname(path) or "."
    os.makedirs(dirpath, exist_ok=True)

    payload = {
        "last_key": last_key,
        "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }

    tmp_fd = None
    tmp_path = None
    try:
        tmp_fd, tmp_path = tempfile.mkstemp(prefix=".checkpoint.", suffix=".tmp", dir=dirpath)
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            tmp_fd = None
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())

        os.replace(tmp_path, path)
        logger.debug("Checkpoint saved: %s", path)
        tmp_path = None
    finally:
        if tmp_fd is not None:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

import logging
import time

import requests

from .config import get_api_url
from .types import ApiResult, MonitoringRow

logger = logging.getLogger(__name__)


class SenderError(RuntimeError):
    """Raised when external API call failed or returned invalid response."""


def send_batch(
    rows: list[MonitoringRow],
    *,
    api_url: str | None = None,
    timeout_s: float = 30.0,
    max_retries: int = 3,
    session: requests.Session | None = None,
) -> list[ApiResult]:
    if not rows:
        return []

    url = api_url or get_api_url()
    sess = session or requests.Session()
    payload = {"items": rows}

    last_exc: Exception | None = None

    for attempt in range(1, max_retries + 1):
        try:
            resp = sess.post(url, json=payload, timeout=timeout_s)

            # 5xx -> retry
            if resp.status_code >= 500:
                raise SenderError(f"server error {resp.status_code}: {resp.text}")

            # 4xx -> fatal, no retry
            resp.raise_for_status()

            try:
                data = resp.json()
            except ValueError as e:
                raise SenderError("response is not valid JSON") from e

            if not isinstance(data, dict):
                raise SenderError(f"invalid JSON root type: {type(data)}")

            results = data.get("results")
            if not isinstance(results, list):
                raise SenderError("invalid response shape: missing `results` list")

            logger.info("BATCH posted results=%s", len(results))
            return results

        except requests.HTTPError as e:
            last_exc = e
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status is not None and status < 500:
                logger.error("POST failed with %s (no retry)", status)
                raise
            logger.exception("POST HTTPError attempt=%s/%s", attempt, max_retries)

        except SenderError as e:
            last_exc = e
            # non-retryable shapes: JSON parse/structure errors
            msg = str(e)
            if (
                msg.startswith("invalid response shape")
                or msg.startswith("invalid JSON")
                or msg.startswith("response is not valid JSON")
            ):
                raise
            logger.exception("POST retryable SenderError attempt=%s/%s", attempt, max_retries)

        except requests.RequestException as e:
            last_exc = e
            logger.exception("POST network error attempt=%s/%s", attempt, max_retries)

        if attempt < max_retries:
            time.sleep(1.0 * attempt)

    raise SenderError(f"POST failed after {max_retries} attempts") from last_exc
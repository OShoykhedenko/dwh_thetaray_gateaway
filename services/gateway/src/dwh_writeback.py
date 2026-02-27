import json
import logging
from datetime import date

from psycopg2.extras import execute_values

from .db import get_connection
from .types import ApiResult

logger = logging.getLogger(__name__)


def _parse_record_key(record_key: str) -> tuple[int, date]:
    """
    record_key format: "<clientid>:<YYYY-MM-DD>"
    """
    if not isinstance(record_key, str) or not record_key:
        raise ValueError(f"Invalid record_key: {record_key!r}")

    try:
        left, right = record_key.split(":", 1)
        clientid = int(left)
        day = date.fromisoformat(right)
        return clientid, day
    except Exception as e:
        raise ValueError(f"Bad record_key format: {record_key!r}") from e


def _normalize_result(r: ApiResult) -> tuple[str, int, date, str, int | None, str]:
    """
    Returns tuple for insert:
      (record_key, clientid, day, status, external_id, raw_response_json)
    """
    record_key = r.get("record_key")
    status = r.get("status")
    external_id = r.get("external_id", r.get("id"))

    if not isinstance(status, str) or not status:
        raise ValueError(f"Invalid status for {record_key!r}: {status!r}")

    clientid, day = _parse_record_key(record_key)

    ext: int | None
    if external_id is None:
        ext = None
    else:
        try:
            ext = int(external_id)
        except Exception as e:
            raise ValueError(f"Invalid external_id for {record_key!r}: {external_id!r}") from e

    raw = json.dumps(r, ensure_ascii=False)
    return record_key, clientid, day, status, ext, raw


def writeback(results: list[ApiResult]) -> int:
    """
    Upsert results into thetaray_results.
    Returns number of rows written (validated count).
    """
    if not results:
        logger.info("WRITEBACK skipped: empty results")
        return 0

    rows = [_normalize_result(r) for r in results]

    query = """
        INSERT INTO thetaray_results
            (record_key, clientid, day, status, external_id, updated_at, raw_response)
        VALUES %s
        ON CONFLICT (record_key)
        DO UPDATE SET
            clientid = EXCLUDED.clientid,
            day = EXCLUDED.day,
            status = EXCLUDED.status,
            external_id = EXCLUDED.external_id,
            updated_at = EXCLUDED.updated_at,
            raw_response = EXCLUDED.raw_response;
    """

    template = "(%s, %s, %s, %s, %s, NOW(), %s::jsonb)"

    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                execute_values(cur, query, rows, template=template, page_size=1000)
            conn.commit()
        except Exception:
            conn.rollback()
            logger.exception("WRITEBACK failed n=%s", len(rows))
            raise

    logger.info("WRITEBACK ok n=%s", len(rows))
    return len(rows)


def writeback_with_checkpoint(results: list[ApiResult], last_key: str) -> int:
    """
    Atomically upsert results into thetaray_results AND advance gateway_checkpoint
    in a single transaction. Either both succeed or neither does.

    This eliminates the race window between writeback() and save_checkpoint()
    that exists when checkpoint is stored in a separate file.

    Returns number of rows written.
    """
    if not results:
        logger.info("WRITEBACK skipped: empty results")
        return 0

    if not isinstance(last_key, str) or not last_key:
        raise ValueError("last_key must be a non-empty string")

    rows = [_normalize_result(r) for r in results]

    upsert_query = """
        INSERT INTO thetaray_results
            (record_key, clientid, day, status, external_id, updated_at, raw_response)
        VALUES %s
        ON CONFLICT (record_key)
        DO UPDATE SET
            clientid    = EXCLUDED.clientid,
            day         = EXCLUDED.day,
            status      = EXCLUDED.status,
            external_id = EXCLUDED.external_id,
            updated_at  = EXCLUDED.updated_at,
            raw_response = EXCLUDED.raw_response;
    """
    template = "(%s, %s, %s, %s, %s, NOW(), %s::jsonb)"

    checkpoint_query = """
        INSERT INTO gateway_checkpoint (id, last_key, updated_at)
        VALUES (1, %s, NOW())
        ON CONFLICT (id) DO UPDATE SET
            last_key   = EXCLUDED.last_key,
            updated_at = EXCLUDED.updated_at;
    """

    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                execute_values(cur, upsert_query, rows, template=template, page_size=1000)
                cur.execute(checkpoint_query, (last_key,))
            conn.commit()
        except Exception:
            conn.rollback()
            logger.exception("WRITEBACK+CHECKPOINT failed n=%s last_key=%s", len(rows), last_key)
            raise

    logger.info("WRITEBACK+CHECKPOINT ok n=%s last_key=%s", len(rows), last_key)
    return len(rows)


def load_checkpoint_db() -> str | None:
    """
    Read last_key from gateway_checkpoint table.
    Returns None if no checkpoint row exists yet.
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT last_key FROM gateway_checkpoint WHERE id = 1;")
            row = cur.fetchone()
    if row:
        logger.debug("CHECKPOINT loaded from DB: %s", row[0])
        return row[0]
    logger.debug("CHECKPOINT: no DB row found, starting from beginning")
    return None

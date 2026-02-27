import logging
from datetime import date
from decimal import Decimal

from psycopg2.extras import RealDictCursor

from .db import get_connection
from .types import MonitoringRow

logger = logging.getLogger(__name__)


def _serialize_row(row: dict[str, object]) -> MonitoringRow:
    """Convert psycopg2 types (date, Decimal, list) to JSON-safe Python types."""
    result: dict[str, object] = {}
    for k, v in row.items():
        if isinstance(v, date):
            result[k] = str(v)
        elif isinstance(v, Decimal):
            result[k] = float(v)
        elif isinstance(v, list):
            result[k] = [str(i) if not isinstance(i, str) else i for i in v]
        else:
            result[k] = v
    return result  # type: ignore[return-value]


def fetch_batch(
    target_date: str,
    last_key: str | None,
    batch_size: int,
) -> list[MonitoringRow]:
    """
    Fetches a batch from v_dailymonitoring for a specific day,
    using record_key pagination (strictly greater than last_key).
    """
    if not target_date:
        raise ValueError("target_date is required")
    if batch_size <= 0:
        raise ValueError("batch_size must be > 0")

    query = """
        SELECT
            record_key,
            day,
            client_id,
            client_name,
            tx_count,
            tx_sum,
            login_count,
            unique_devices_count,
            devices
        FROM v_dailymonitoring
        WHERE day = %s
          AND (%s IS NULL OR record_key > %s)
        ORDER BY record_key
        LIMIT %s
    """

    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, (target_date, last_key, last_key, batch_size))
            rows: list[MonitoringRow] = [_serialize_row(dict(r)) for r in cur.fetchall()]

    if rows:
        logger.info(
            "BATCH fetched n=%s first=%s last=%s",
            len(rows),
            rows[0].get("record_key"),
            rows[-1].get("record_key"),
        )
    else:
        logger.info("BATCH fetched n=0")

    return rows

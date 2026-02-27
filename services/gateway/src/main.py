import logging
import sys

from src.config import get_api_url, get_batch_size, get_target_date
from src.dwh_writeback import load_checkpoint_db, writeback_with_checkpoint
from src.extract import fetch_batch
from src.logging_setup import setup_logging
from src.sender import send_batch

logger = logging.getLogger(__name__)


def main() -> None:
    setup_logging()

    api_url = get_api_url()
    batch_size = get_batch_size()
    target_date = get_target_date()

    logger.info("START target_date=%s batch_size=%s", target_date, batch_size)

    # Checkpoint is loaded from DB — same source of truth as the written results.
    last_key = load_checkpoint_db()
    logger.info("CHECKPOINT loaded last_key=%s", last_key)

    while True:
        batch = fetch_batch(target_date, last_key=last_key, batch_size=batch_size)
        if not batch:
            logger.info("DONE: no more rows")
            break

        logger.info(
            "BATCH fetched n=%s first=%s last=%s",
            len(batch),
            batch[0]["record_key"],
            batch[-1]["record_key"],
        )

        results = send_batch(batch, api_url=api_url)
        logger.info("BATCH sent results=%s", len(results))

        last_key = batch[-1]["record_key"]

        # Single transaction: results upsert + checkpoint advance.
        # If process crashes here, next run re-fetches this batch from the DB checkpoint —
        # ON CONFLICT ensures no duplicate rows in thetaray_results.
        written = writeback_with_checkpoint(results, last_key=last_key)
        logger.info("WRITEBACK+CHECKPOINT ok n=%s last_key=%s", written, last_key)

    logger.info("FINISH")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logger.exception("FATAL unhandled error")
        sys.exit(1)

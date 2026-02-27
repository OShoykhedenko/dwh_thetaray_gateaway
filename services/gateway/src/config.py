import os


def get_db_dsn() -> str:
    host = os.environ["DB_HOST"]
    port = int(os.environ["DB_PORT"])
    name = os.environ["DB_NAME"]
    user = os.environ["DB_USER"]
    pwd = os.environ["DB_PASSWORD"]
    return f"host={host} port={port} dbname={name} user={user} password={pwd}"


def get_api_url() -> str:
    return os.environ["API_URL"]


def get_batch_size() -> int:
    return int(os.getenv("BATCH_SIZE", "100"))


def get_target_date() -> str:
    return os.environ["TARGET_DATE"]


def get_checkpoint_path() -> str:
    """File-based checkpoint path, used only in unit tests and local runs."""
    return os.getenv("CHECKPOINT_PATH", "/app/state/checkpoint.json")

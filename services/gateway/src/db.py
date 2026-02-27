import psycopg2

from .config import get_db_dsn


def get_connection():
    return psycopg2.connect(get_db_dsn())


get_db_connection = get_connection  # backward-compat alias

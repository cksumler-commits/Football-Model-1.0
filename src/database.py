"""Connection configuration for the desktop Football Model database.

Credentials are supplied by environment variables and are never stored in
source control. An optional repository-root .env file is loaded when
python-dotenv is installed.
"""

import os
from pathlib import Path

import psycopg

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

if load_dotenv is not None:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")


def get_database_settings():
    """Return the single authoritative desktop PostgreSQL configuration."""
    password = os.getenv("FOOTBALL_DB_PASSWORD")
    if not password:
        raise RuntimeError(
            "FOOTBALL_DB_PASSWORD is not configured. Set it in the process "
            "environment or the repository-root .env file before starting "
            "the Football Model desktop application."
        )
    return {
        "dbname": os.getenv("FOOTBALL_DB_NAME", "Football-Model1.0"),
        "user": os.getenv("FOOTBALL_DB_USER", "postgres"),
        "password": password,
        "host": os.getenv("FOOTBALL_DB_HOST", "localhost"),
        "port": int(os.getenv("FOOTBALL_DB_PORT", "5432")),
    }


def get_connection():
    return psycopg.connect(**get_database_settings())

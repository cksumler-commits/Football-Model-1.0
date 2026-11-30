import os

import psycopg
from dotenv import load_dotenv


# Load environment variables from the project's .env file.
load_dotenv()


def get_intelligence_connection():
    database = os.getenv("INTELLIGENCE_DB_NAME", "FootballIntelligence")
    user = os.getenv("INTELLIGENCE_DB_USER", "postgres")
    password = os.getenv("INTELLIGENCE_DB_PASSWORD")
    host = os.getenv("INTELLIGENCE_DB_HOST", "localhost")
    port = os.getenv("INTELLIGENCE_DB_PORT", "5432")

    if not password:
        raise RuntimeError(
            "INTELLIGENCE_DB_PASSWORD is missing from your .env file."
        )

    return psycopg.connect(
        dbname=database,
        user=user,
        password=password,
        host=host,
        port=port,
        connect_timeout=5,
    )
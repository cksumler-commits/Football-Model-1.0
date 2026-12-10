"""Checksum-verified, transactional migrations for the desktop database."""

from hashlib import sha256
from pathlib import Path

from database import get_connection


MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MIGRATION_TABLE = "football_model_schema_migrations"


def apply_database_migrations(connection_factory=get_connection):
    """Apply each new SQL migration exactly once, refusing changed history."""
    migration_files = sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))
    if not migration_files:
        return []

    applied = []
    with connection_factory() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {MIGRATION_TABLE} (
                    version VARCHAR(120) PRIMARY KEY,
                    checksum VARCHAR(64) NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        connection.commit()

        for migration_path in migration_files:
            sql = migration_path.read_text(encoding="utf-8")
            checksum = sha256(sql.encode("utf-8")).hexdigest()
            version = migration_path.name

            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT checksum FROM {MIGRATION_TABLE} WHERE version = %s",
                    (version,),
                )
                row = cursor.fetchone()

            if row is not None:
                if row[0] != checksum:
                    raise RuntimeError(
                        f"Applied migration {version} was modified. "
                        "Add a new migration instead of editing applied SQL."
                    )
                continue

            with connection.transaction():
                with connection.cursor() as cursor:
                    cursor.execute(sql)
                    cursor.execute(
                        f"""
                        INSERT INTO {MIGRATION_TABLE} (version, checksum)
                        VALUES (%s, %s)
                        """,
                        (version, checksum),
                    )
            applied.append(version)

    return applied


if __name__ == "__main__":
    migrations = apply_database_migrations()
    if migrations:
        print("Applied migrations:")
        for migration in migrations:
            print(f" - {migration}")
    else:
        print("Database schema is already up to date.")

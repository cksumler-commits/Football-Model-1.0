"""Apply the intelligence service's ordered PostgreSQL migrations safely.

Run from the repository root:
    python -m intelligence_service.migrate

The runner never connects to the desktop application's Football-Model1.0
database. It uses only INTELLIGENCE_DB_* settings from intelligence_service.database.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from intelligence_service.database import get_intelligence_connection


MIGRATIONS_DIR = Path(__file__).resolve().parent / "intelligence_service" / "migrations"

BASELINE_REQUIREMENTS = {
    "knowledge_concepts": {
        "id", "knowledge_key", "display_name", "category", "status",
        "created_at", "updated_at",
    },
    "knowledge_aliases": {
        "id", "concept_id", "alias", "normalized_alias", "context",
        "status", "created_at",
    },
}


class MigrationError(RuntimeError):
    """Raised when the database cannot be upgraded without guessing."""


def _columns(cursor, table_name: str) -> set[str]:
    cursor.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = %s
        """,
        (table_name,),
    )
    return {row[0] for row in cursor.fetchall()}


def _table_exists(cursor, table_name: str) -> bool:
    cursor.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = current_schema()
              AND table_name = %s
        )
        """,
        (table_name,),
    )
    return bool(cursor.fetchone()[0])


def _verify_legacy_baseline(cursor) -> bool:
    """Return True only when both 001 tables already form a valid baseline."""
    present = {
        name: _table_exists(cursor, name)
        for name in BASELINE_REQUIREMENTS
    }

    if not any(present.values()):
        return False

    if not all(present.values()):
        raise MigrationError(
            "A partial legacy schema was found: only one of "
            "knowledge_concepts / knowledge_aliases exists. "
            "No migration was applied. Inspect the intelligence database "
            "before repairing it."
        )

    for table_name, required in BASELINE_REQUIREMENTS.items():
        missing = required - _columns(cursor, table_name)
        if missing:
            raise MigrationError(
                f"Existing {table_name} is not a valid migration-001 "
                f"baseline; missing columns: {', '.join(sorted(missing))}. "
                "No migration was applied."
            )

    return True


def _migration_files() -> list[Path]:
    files = sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))
    if not files:
        raise MigrationError(f"No SQL migrations found in {MIGRATIONS_DIR}")
    return files


def apply_migrations(*, dry_run: bool = False) -> list[str]:
    applied_now: list[str] = []

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            if dry_run:
                if not _table_exists(cursor, "schema_migrations"):
                    recorded = {}
                else:
                    cursor.execute(
                        "SELECT version, checksum FROM schema_migrations"
                    )
                    recorded = dict(cursor.fetchall())
            else:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version VARCHAR(120) PRIMARY KEY,
                        checksum CHAR(64) NOT NULL,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                cursor.execute(
                    "SELECT version, checksum FROM schema_migrations"
                )
                recorded = dict(cursor.fetchall())

            files = _migration_files()

            # Migration 001 was previously supplied as a manual SQL script.
            # Baseline it only when its complete core schema is already present.
            first = files[0]
            first_version = first.name
            if first_version not in recorded and _verify_legacy_baseline(cursor):
                checksum = hashlib.sha256(first.read_bytes()).hexdigest()
                if dry_run:
                    applied_now.append(f"BASELINE {first_version}")
                else:
                    cursor.execute(
                        """
                        INSERT INTO schema_migrations(version, checksum)
                        VALUES (%s, %s)
                        """,
                        (first_version, checksum),
                    )
                    recorded[first_version] = checksum
                    applied_now.append(f"BASELINED {first_version}")

            for path in files:
                version = path.name
                sql_bytes = path.read_bytes()
                checksum = hashlib.sha256(sql_bytes).hexdigest()

                if version in recorded:
                    if recorded[version] != checksum:
                        raise MigrationError(
                            f"Applied migration {version} has a different "
                            "checksum from the repository. Applied migrations "
                            "must not be edited; add a new migration instead."
                        )
                    continue

                if dry_run:
                    applied_now.append(f"WOULD APPLY {version}")
                    continue

                # Each migration and its ledger insert are committed together.
                # psycopg's connection context rolls back if execution fails.
                cursor.execute(sql_bytes.decode("utf-8"))
                cursor.execute(
                    """
                    INSERT INTO schema_migrations(version, checksum)
                    VALUES (%s, %s)
                    """,
                    (version, checksum),
                )
                recorded[version] = checksum
                applied_now.append(f"APPLIED {version}")

    return applied_now


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply Football Intelligence PostgreSQL migrations."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show which migrations would run without applying them.",
    )
    args = parser.parse_args()

    try:
        results = apply_migrations(dry_run=args.dry_run)
    except Exception as error:
        parser.exit(1, f"Migration failed: {type(error).__name__}: {error}\n")

    if not results:
        print("Database is already up to date.")
    else:
        for result in results:
            print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

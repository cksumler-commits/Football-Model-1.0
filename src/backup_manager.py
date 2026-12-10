import os
import subprocess
from datetime import datetime
from pathlib import Path

from database import get_database_settings


# PostgreSQL 18 installation
PG_BIN = Path(r"C:\Program Files\PostgreSQL\18\bin")
PG_DUMP = PG_BIN / "pg_dump.exe"
PG_RESTORE = PG_BIN / "pg_restore.exe"

# Store backups outside the project
BACKUP_FOLDER = Path.home() / "FootballIntelligenceBackups"

# Keep the three newest verified backups per database
MAX_BACKUPS = 3


def _create_verified_database_backup(database_settings, filename_prefix, timestamp):
    temporary_file = None
    try:
        BACKUP_FOLDER.mkdir(parents=True, exist_ok=True)
        final_file = BACKUP_FOLDER / f"{filename_prefix}_{timestamp}.dump"
        temporary_file = BACKUP_FOLDER / f"{filename_prefix}_{timestamp}.tmp"

        process_environment = os.environ.copy()
        process_environment["PGPASSWORD"] = database_settings["password"]

        dump_command = [
            str(PG_DUMP),
            "-h", database_settings["host"],
            "-p", str(database_settings["port"]),
            "-U", database_settings["user"],
            "-d", database_settings["dbname"],
            "-F", "c",
            "-f", str(temporary_file),
            "-w",
        ]
        dump_result = subprocess.run(
            dump_command,
            capture_output=True,
            text=True,
            timeout=300,
            env=process_environment,
        )
        if dump_result.returncode != 0:
            raise RuntimeError(dump_result.stderr or "pg_dump failed.")

        if not temporary_file.exists() or temporary_file.stat().st_size == 0:
            raise RuntimeError("The backup file is missing or empty.")

        verify_result = subprocess.run(
            [str(PG_RESTORE), "--list", str(temporary_file)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if verify_result.returncode != 0:
            raise RuntimeError(
                verify_result.stderr or "Backup verification failed."
            )

        temporary_file.replace(final_file)

        backups = sorted(
            BACKUP_FOLDER.glob(f"{filename_prefix}_*.dump"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        cleanup_warnings = []
        for old_backup in backups[MAX_BACKUPS:]:
            try:
                old_backup.unlink()
            except OSError as error:
                cleanup_warnings.append(str(error))

        message = f"Verified {database_settings['dbname']} backup created:\n{final_file}"
        if cleanup_warnings:
            message += (
                "\n\nSome older backups could not be deleted:\n"
                + "\n".join(cleanup_warnings)
            )
        return True, message
    except Exception as error:
        if temporary_file is not None:
            try:
                temporary_file.unlink(missing_ok=True)
            except OSError:
                pass
        return False, f"{database_settings['dbname']} backup failed:\n{error}"


def _intelligence_database_settings():
    password = os.getenv("INTELLIGENCE_DB_PASSWORD")
    if not password:
        return None
    return {
        "dbname": os.getenv("INTELLIGENCE_DB_NAME", "FootballIntelligence"),
        "user": os.getenv("INTELLIGENCE_DB_USER", "postgres"),
        "password": password,
        "host": os.getenv("INTELLIGENCE_DB_HOST", "localhost"),
        "port": int(os.getenv("INTELLIGENCE_DB_PORT", "5432")),
    }


def create_backup():
    try:
        if not PG_DUMP.exists():
            return False, f"pg_dump was not found:\n{PG_DUMP}"
        if not PG_RESTORE.exists():
            return False, f"pg_restore was not found:\n{PG_RESTORE}"

        desktop_settings = get_database_settings()
        intelligence_settings = _intelligence_database_settings()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

        results = [
            _create_verified_database_backup(
                desktop_settings, "football_model", timestamp
            )
        ]
        if intelligence_settings:
            if intelligence_settings["dbname"] == desktop_settings["dbname"]:
                results.append((
                    True,
                    "Intelligence database backup skipped because it points "
                    "to the same database as the desktop application.",
                ))
            else:
                results.append(
                    _create_verified_database_backup(
                        intelligence_settings,
                        "roster_intelligence",
                        timestamp,
                    )
                )

        messages = [message for _success, message in results]
        if not all(success for success, _message in results):
            return False, "\n\n".join(messages)
        if not intelligence_settings:
            messages.append(
                "Roster intelligence backup skipped: "
                "INTELLIGENCE_DB_PASSWORD is not configured."
            )
        return True, "\n\n".join(messages)
    except Exception as error:
        return False, f"Backup failed:\n{error}"

import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

from database import get_database_settings
from error_reporting import error_log_path, record_exception


# PostgreSQL 18 installation
PG_BIN = Path(r"C:\Program Files\PostgreSQL\18\bin")
PG_DUMP = PG_BIN / "pg_dump.exe"
PG_RESTORE = PG_BIN / "pg_restore.exe"

# Store backups outside the project
BACKUP_FOLDER = Path.home() / "FootballIntelligenceBackups"
BACKUP_TIMEOUT_SECONDS = max(
    300, int(os.getenv("FOOTBALL_MODEL_BACKUP_TIMEOUT_SECONDS", "1800"))
)


def _create_verified_database_backup(
    database_settings, filename_prefix, timestamp, cancel_event=None
):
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
        dump_process = subprocess.Popen(
            dump_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=process_environment,
        )
        deadline = time.monotonic() + BACKUP_TIMEOUT_SECONDS
        while True:
            if cancel_event is not None and cancel_event.is_set():
                dump_process.kill()
                _stdout, stderr = dump_process.communicate()
                raise RuntimeError(
                    "Backup cancelled because the application is closing."
                    + (f"\\n{stderr.strip()}" if stderr and stderr.strip() else "")
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                dump_process.kill()
                _stdout, stderr = dump_process.communicate()
                raise RuntimeError(
                    f"pg_dump exceeded its {BACKUP_TIMEOUT_SECONDS}-second time limit."
                    + (f"\\n{stderr.strip()}" if stderr and stderr.strip() else "")
                )
            try:
                _stdout, dump_stderr = dump_process.communicate(
                    timeout=min(0.1, remaining)
                )
                break
            except subprocess.TimeoutExpired:
                continue
        if dump_process.returncode != 0:
            raise RuntimeError(
                dump_stderr.strip()
                or f"pg_dump exited with code {dump_process.returncode}."
            )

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

        # The newly written archive is verified before it is promoted.
        # Older recovery points are retained until all configured database
        # backups have completed successfully in create_backup().
        message = f"Verified {database_settings['dbname']} backup created:\n{final_file}"
        return True, message
    except Exception as error:
        if cancel_event is None or not cancel_event.is_set():
            record_exception(
                f"PostgreSQL backup failed for {database_settings.get('dbname', 'unknown database')}",
                error,
            )
        if temporary_file is not None:
            try:
                temporary_file.unlink(missing_ok=True)
            except OSError:
                pass
        return False, (
            f"{database_settings['dbname']} backup failed:\n{error}\n\n"
            f"Full traceback saved to: {error_log_path()}"
        )



def _verified_backup_files(filename_prefix):
    """Return recovery dumps that pass pg_restore's archive-directory check."""
    if not PG_RESTORE.exists() or not BACKUP_FOLDER.exists():
        return []
    verified = []
    for path in sorted(
        BACKUP_FOLDER.glob(f"{filename_prefix}_*.dump"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    ):
        try:
            result = subprocess.run(
                [str(PG_RESTORE), "--list", str(path)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if result.returncode == 0 and path.is_file() and path.stat().st_size:
                verified.append(path)
        except (OSError, subprocess.SubprocessError):
            continue
    return verified


def has_verified_recovery_backup():
    """Check that every configured database has at least one verified dump."""
    if not PG_RESTORE.exists():
        return False
    desktop_settings = get_database_settings()
    intelligence_settings = _intelligence_database_settings()
    required_prefixes = ["football_model"]
    if intelligence_settings and not _same_database_target(
        intelligence_settings, desktop_settings
    ):
        required_prefixes.append("roster_intelligence")
    return all(_verified_backup_files(prefix) for prefix in required_prefixes)


def _prune_recovery_backups(filename_prefix, keep=2):
    """Retain the newest verified recovery points; never prune before replacement."""
    verified = _verified_backup_files(filename_prefix)
    for obsolete in verified[max(1, int(keep)):]:
        try:
            obsolete.unlink()
        except OSError as error:
            record_exception(
                f"Could not prune obsolete verified backup {obsolete}", error
            )


def _same_database_target(first, second):
    """Return whether two settings identify the same PostgreSQL endpoint/database."""
    return (
        str(first.get("host") or "localhost").strip().casefold(),
        int(first.get("port") or 5432),
        str(first.get("dbname") or "").strip(),
    ) == (
        str(second.get("host") or "localhost").strip().casefold(),
        int(second.get("port") or 5432),
        str(second.get("dbname") or "").strip(),
    )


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


def create_backup(cancel_event=None):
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
                desktop_settings, "football_model", timestamp, cancel_event
            )
        ]
        if intelligence_settings:
            if _same_database_target(intelligence_settings, desktop_settings):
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
                        cancel_event,
                    )
                )

        messages = [message for _success, message in results]
        if not all(success for success, _message in results):
            return False, "\n\n".join(messages)

        # Retention runs only after every configured database has a newly
        # created and verified recovery point. Keep one previous verified
        # recovery point as rollback protection.
        _prune_recovery_backups("football_model", keep=2)
        if intelligence_settings and not _same_database_target(
            intelligence_settings, desktop_settings
        ):
            _prune_recovery_backups("roster_intelligence", keep=2)

        if not intelligence_settings:
            messages.append(
                "Roster intelligence backup skipped: "
                "INTELLIGENCE_DB_PASSWORD is not configured."
            )
        return True, "\n\n".join(messages)
    except Exception as error:
        record_exception("Unexpected backup orchestration failure", error)
        return False, f"Backup failed:\n{error}\n\nFull traceback saved to: {error_log_path()}"

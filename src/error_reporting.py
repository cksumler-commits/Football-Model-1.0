"""Application-wide exception reporting for the desktop and standalone tools.

Logs are written to the user's local application-data directory, never to the
project database or backup directory. The module does not install OS-wide hooks.
"""
from __future__ import annotations

import faulthandler
import logging
import os
import sys
import threading
import traceback
import tempfile
from pathlib import Path


_LOGGER = logging.getLogger("football_model.errors")
_INSTALLED = False
_ACTIVE_LOG_PATH: Path | None = None
_FAULT_LOG_HANDLE = None


def error_log_directory() -> Path:
    """Return the per-user log directory without touching application backups."""
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    return root / "FootballModel" / "logs"


def error_log_path() -> Path:
    return _ACTIVE_LOG_PATH or (error_log_directory() / "application-errors.log")


def install_exception_reporting(application_name: str = "Football Model") -> Path:
    """Install process-level Python and Qt exception logging once per process."""
    global _INSTALLED, _ACTIVE_LOG_PATH
    if not _LOGGER.handlers:
        candidates = [
            error_log_directory() / "application-errors.log",
            Path(tempfile.gettempdir()) / "FootballModel" / "application-errors.log",
        ]
        for candidate in candidates:
            try:
                candidate.parent.mkdir(parents=True, exist_ok=True)
                handler = logging.FileHandler(candidate, encoding="utf-8")
                handler.setFormatter(logging.Formatter(
                    "%(asctime)s | %(levelname)s | %(threadName)s | %(message)s"
                ))
                _LOGGER.addHandler(handler)
                _ACTIVE_LOG_PATH = candidate
                break
            except OSError:
                continue
        if not _LOGGER.handlers:
            _LOGGER.addHandler(logging.StreamHandler(sys.stderr))
        _LOGGER.setLevel(logging.ERROR)
        _LOGGER.propagate = False

    if not _INSTALLED:
        global _FAULT_LOG_HANDLE
        if _ACTIVE_LOG_PATH is not None:
            try:
                _FAULT_LOG_HANDLE = _ACTIVE_LOG_PATH.open("a", encoding="utf-8")
                faulthandler.enable(file=_FAULT_LOG_HANDLE, all_threads=True)
            except (OSError, RuntimeError, ValueError):
                _FAULT_LOG_HANDLE = None

        previous_hook = sys.excepthook

        def handle_uncaught(exc_type, exc_value, exc_tb):
            report = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            _LOGGER.critical(
                "Uncaught exception in %s:\n%s", application_name, report
            )
            if previous_hook is not None:
                previous_hook(exc_type, exc_value, exc_tb)

        sys.excepthook = handle_uncaught

        if hasattr(threading, "excepthook"):
            previous_thread_hook = threading.excepthook

            def handle_thread_exception(args):
                report = "".join(traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback
                ))
                _LOGGER.critical(
                    "Uncaught thread exception in %s (%s):\n%s",
                    application_name, args.thread.name if args.thread else "unknown",
                    report,
                )
                if previous_thread_hook is not None:
                    previous_thread_hook(args)

            threading.excepthook = handle_thread_exception

        previous_unraisable = getattr(sys, "unraisablehook", None)
        if previous_unraisable is not None:
            def handle_unraisable(args):
                report = "".join(traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback
                ))
                _LOGGER.critical(
                    "Unraisable exception in %s (%s):\n%s",
                    application_name, args.err_msg or "unknown context", report,
                )
                previous_unraisable(args)
            sys.unraisablehook = handle_unraisable

        _INSTALLED = True

    return error_log_path()


def record_exception(context: str, error: BaseException, trace: str | None = None) -> str:
    """Persist a caught exception and return the full report for the UI."""
    report = trace or "".join(traceback.format_exception(
        type(error), error, error.__traceback__
    ))
    print(f"\n========== {context} ==========", file=sys.stderr)
    print(report.rstrip(), file=sys.stderr)
    print("=" * max(24, len(context) + 13) + "\n", file=sys.stderr)
    sys.stderr.flush()
    _LOGGER.error("%s\n%s", context, report)
    return report


def show_exception_dialog(parent, title: str, message: str, report: str) -> None:
    """Show a selectable, copyable report and identify its persistent log path."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    log_path = error_log_path()
    full_report = (
        f"{message}\n\n"
        f"Full traceback:\n{report}\n"
        f"Persistent log: {log_path}"
    )
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle(title)
    box.setText(message)
    box.setInformativeText(f"Full details were saved to:\n{log_path}")
    box.setDetailedText(full_report)
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    copy_button = box.addButton("Copy Error Report", QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Close)
    box.exec()
    if box.clickedButton() is copy_button:
        app = QApplication.instance()
        if app is not None:
            app.clipboard().setText(full_report)

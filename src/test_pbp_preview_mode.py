"""Regression check: standalone PBP preview must not stage or learn data."""

from unittest.mock import patch

from PySide6.QtCore import QCoreApplication

from play_by_play_import_dialog import _PlayByPlayImportWorker


def main():
    app = QCoreApplication.instance() or QCoreApplication([])
    previews = []
    failures = []
    completed = []

    worker = _PlayByPlayImportWorker(
        "clipboard",
        "preview input",
        connection_factory=None,
        organization_id=1,
        game_id=1,
        user_id=1,
        preview_only=True,
    )
    worker.preview_completed.connect(previews.append)
    worker.failed.connect(failures.append)
    worker.completed.connect(lambda *args: completed.append(args))

    parsed_record = {
        "source_sequence": "1",
        "quarter": "1st",
        "clock": "12:34",
        "down": "1",
        "distance": "10",
        "yards_gained": "6",
        "description": "J. Doe rushes left for 6 yards",
        "source_text": "1 | 12:34 | 1st and 10 | J. Doe rushes left for 6 yards",
        "source_document_text": "large document payload that must not enter preview detail",
    }

    with (
        patch(
            "play_by_play_import_dialog.parse_source",
            return_value=[parsed_record],
        ),
        patch(
            "play_by_play_import_dialog.interpret_pbp_source_fields",
            side_effect=AssertionError("Preview must not write intelligence learning."),
        ),
        patch(
            "play_by_play_import_dialog.apply_confirmed_pbp_field_mappings",
            side_effect=AssertionError("Preview must not apply persistent mappings."),
        ),
        patch(
            "play_by_play_import_dialog.create_import_batch",
            side_effect=AssertionError("Preview must not create a database import batch."),
        ),
    ):
        worker.run()

    if failures:
        raise AssertionError(f"Preview worker failed: {failures}")
    if completed:
        raise AssertionError("Preview mode emitted a staged-import completion.")
    if len(previews) != 1 or len(previews[0]) != 1:
        raise AssertionError(f"Expected one preview record, got {previews!r}")

    preview = previews[0][0]
    normalized = preview["normalized"]
    if normalized.get("event_type") != "scrimmage":
        raise AssertionError(f"Unexpected normalized event: {normalized!r}")
    if normalized.get("yards_gained") != 6:
        raise AssertionError(f"Yards gained were not normalized: {normalized!r}")
    if normalized.get("raw_payload") is not None:
        raise AssertionError("Full raw payload leaked into preview detail.")
    if "source_document_text" in preview["source_fields"]:
        raise AssertionError("Full source document leaked into preview detail.")

    print("Read-only PBP preview passed: extraction and normalization ran without staging.")


if __name__ == "__main__":
    main()

"""
Command-line diagnostics for the roster PDF reconstruction pipeline.

This tool reads PDFs from a local path and prints diagnostics to stdout.
It does not write files, modify the PDF, or write to the database.

Run from the project root:
    python src/roster_pdf_diagnostics.py "C:\\path\\to\\roster.pdf" --pages 7 14
"""

import argparse
import pprint
import sys
from pathlib import Path

from roster_pdf_reconstruction import analyze_roster_pdf


def parse_page_numbers(values):
    pages = set()

    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if not part:
                continue

            try:
                page_number = int(part)
            except ValueError as error:
                raise argparse.ArgumentTypeError(
                    f"Invalid page number: {part}"
                ) from error

            if page_number < 1:
                raise argparse.ArgumentTypeError(
                    "Page numbers must start at 1."
                )

            pages.add(page_number)

    return pages


def print_section(title, value):
    print()
    print("=" * 88)
    print(title)
    print("=" * 88)
    pprint.pprint(value, width=120, sort_dicts=False)


def summarize_record(record):
    return {
        "record_id": record.get("record_id"),
        "page_number": record.get("page_number"),
        "confidence": record.get("confidence"),
        "confidence_score": record.get("confidence_score"),
        "lane_index": record.get("lane_index"),
        "lane_count": record.get("lane_count"),
        "lane_bounds": record.get("lane_bounds"),
        "structural_region_id": record.get("structural_region_id"),
        "structural_region_type": record.get("structural_region_type"),
        "anchor_row_index": record.get("anchor_row_index"),
        "row_indices": record.get("row_indices"),
        "original_text": record.get("original_text"),
        "normalized_fields": record.get("normalized_fields"),
        "cells": [
            {
                "column_index": cell.get("column_index"),
                "text": cell.get("text"),
                "contributing_rows": cell.get("contributing_rows"),
                "fragments": [
                    {
                        "row_index": fragment.get("row_index"),
                        "text": fragment.get("text"),
                        "bbox": fragment.get("bbox"),
                    }
                    for fragment in cell.get("fragments", [])
                ],
            }
            for cell in record.get("cells", [])
        ],
        "boundary_evidence": record.get("boundary_evidence"),
        "recovered_fragments": record.get("recovered_fragments"),
    }


def _record_field_text(record):
    values = []

    for field in record.get("normalized_fields", []):
        value = str(field.get("text", "")).strip()
        if value and value not in values:
            values.append(value)

    for cell in record.get("cells", []):
        value = str(cell.get("text", "")).strip()
        if value and value not in values:
            values.append(value)

    original_text = str(record.get("original_text") or "").strip()
    if original_text and original_text not in values:
        values.insert(0, original_text)

    return values


def print_summary_page(page):
    page_number = page.get("page_number")
    records = page.get("records", [])
    hypotheses = page.get("association_hypotheses", [])
    unassigned = page.get("unassigned_content", [])

    print()
    print("=" * 88)
    print(
        f"PAGE {page_number} — ROSTER SUMMARY "
        f"({len(records)} candidates, {len(hypotheses)} associations)"
    )
    print("=" * 88)

    for record in records:
        fields = " | ".join(_record_field_text(record)) or "[no extracted field text]"
        print(
            f"CANDIDATE {record.get('record_id', '?')} "
            f"[{record.get('confidence', '?')} "
            f"{record.get('confidence_score', '?')}] "
            f"{fields}"
        )

    if hypotheses:
        print()
        print("CROSS-LANE ASSOCIATIONS:")
        for record in hypotheses:
            fields = " | ".join(_record_field_text(record)) or "[no extracted field text]"
            print(
                f"ASSOCIATION {record.get('record_id', '?')} "
                f"[{record.get('confidence', '?')} "
                f"{record.get('confidence_score', '?')}] "
                f"{fields}"
            )

    if unassigned:
        print()
        print(f"UNASSIGNED CONTENT ({len(unassigned)} items):")
        for item in unassigned:
            text = str(item.get("text", "")).strip()
            if text:
                print(f"- {text} (reason: {item.get('reason', 'unknown')})")


def print_page(page):
    diagnostics = page.get("diagnostics", {})
    page_number = page.get("page_number")

    print_section(
        f"PAGE {page_number} — SUMMARY",
        diagnostics,
    )

    print_section(
        f"PAGE {page_number} — STRUCTURAL REGIONS / LANE DETECTION",
        page.get("structural_regions", []),
    )

    rows = page.get("visual_rows", [])
    print()
    print("=" * 88)
    print(f"PAGE {page_number} — ALL VISUAL ROWS ({len(rows)})")
    print("=" * 88)

    for row in rows:
        features = row.get("features", {})
        print(
            f"row={row.get('row_index', '?'):>4} "
            f"bbox={row.get('bbox')} "
            f"words={row.get('word_count', '?'):>3} "
            f"anchor={features.get('is_anchor', False)} "
            f"anchor_type={features.get('anchor_type')} "
            f"strength={features.get('anchor_strength')} "
            f"text={row.get('text', '')}"
        )

    records = page.get("records", [])
    print_section(
        f"PAGE {page_number} — RECONSTRUCTED CANDIDATES ({len(records)})",
        [summarize_record(record) for record in records],
    )

    hypotheses = page.get("association_hypotheses", [])
    print_section(
        f"PAGE {page_number} — CROSS-LANE ASSOCIATION HYPOTHESES ({len(hypotheses)})",
        [summarize_record(record) for record in hypotheses],
    )

    unassigned = page.get("unassigned_content", [])
    print_section(
        f"PAGE {page_number} — UNASSIGNED CONTENT ({len(unassigned)})",
        [
            {
                "row_index": item.get("row_index"),
                "bbox": item.get("bbox"),
                "reason": item.get("reason"),
                "text": item.get("text"),
            }
            for item in unassigned
        ],
    )


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Print detailed diagnostics from the roster PDF "
            "reconstruction pipeline without changing the PDF."
        )
    )
    parser.add_argument(
        "pdf_path",
        help="Path to the local PDF to inspect.",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print compact candidate fields and cross-lane associations only.",
    )
    parser.add_argument(
        "--pages",
        nargs="+",
        default=None,
        metavar="PAGE",
        help=(
            "Optional 1-based page numbers to inspect. "
            "Accepts spaces or comma-separated values, e.g. --pages 7 14 "
            "or --pages 7,14. If omitted, every page is printed."
        ),
    )

    args = parser.parse_args()
    pdf_path = Path(args.pdf_path).expanduser()

    if not pdf_path.exists():
        parser.error(f"PDF not found: {pdf_path}")

    if not pdf_path.is_file():
        parser.error(f"Path is not a file: {pdf_path}")

    if pdf_path.suffix.casefold() != ".pdf":
        parser.error("The input file must have a .pdf extension.")

    try:
        requested_pages = parse_page_numbers(args.pages)
    except argparse.ArgumentTypeError as error:
        parser.error(str(error))

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    print(f"PDF: {pdf_path.resolve()}")
    print("Running the same analyze_roster_pdf() function used by the PDF tester...")
    print("No files will be created and no database writes will occur.")

    try:
        result = analyze_roster_pdf(str(pdf_path))
    except Exception as error:
        print(
            f"\nPDF ANALYSIS FAILED: {type(error).__name__}: {error}",
            file=sys.stderr,
        )
        raise

    if args.summary:
        print_section("DOCUMENT SUMMARY", result.get("diagnostics", {}))

    pages = result.get("pages", [])
    if requested_pages:
        selected_pages = [
            page for page in pages
            if page.get("page_number") in requested_pages
        ]
        found_pages = {
            page.get("page_number") for page in selected_pages
        }
        missing_pages = sorted(requested_pages - found_pages)
        if missing_pages:
            print(
                "\nWARNING: Requested page number(s) not found: "
                + ", ".join(map(str, missing_pages))
            )
    else:
        selected_pages = pages

    if not selected_pages:
        print("No pages selected for diagnostics.")
        return 1

    for page in selected_pages:
        if args.summary:
            print_summary_page(page)
        else:
            print_page(page)

    print()
    print("=" * 88)
    print("DIAGNOSTICS COMPLETE")
    print("=" * 88)
    print(
        "Share the console output for the affected page(s). "
        "The PDF itself does not need to leave your computer."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

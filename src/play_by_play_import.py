"""Football play-by-play ingestion, alignment, and reviewed persistence.

All source formats enter one canonical event envelope. Original source text and
payloads remain immutable in the import tables; accepted changes are applied
to the manual play log only after explicit review.
"""

from __future__ import annotations

import csv
import hashlib
from copy import deepcopy
import json
import re
import shutil
import zlib
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from game_participation import sync_game_roster_participants
from player_identity import (
    record_player_alias, resolve_player, detect_team_mentions, resolve_team,
)
from football_participant_roles import (
    save_play_participant,
    normalize_participation_role,
    role_side_of_ball,
)
from statistics_repository import seed_global_stat_catalog
from football_stat_catalog import STAT_BY_CODE, stat_matches_scope_group

from play_by_play_core import (
    EVENT_ADMIN,
    EVENT_FIELD_GOAL,
    EVENT_KICKOFF,
    EVENT_NO_PLAY,
    EVENT_PENALTY_ONLY,
    EVENT_PUNT,
    EVENT_QUARTER_BREAK,
    EVENT_REPLAY,
    EVENT_SCRIMMAGE,
    EVENT_TIMEOUT,
    EVENT_TRY,
    EVENT_UNKNOWN,
    NormalizedPbpEvent,
    normalize_event,
    normalize_events,
)


_TIMELINE_ONLY = {
    EVENT_ADMIN,
    EVENT_TIMEOUT,
    EVENT_REPLAY,
    EVENT_QUARTER_BREAK,
}
_PLAY_CANDIDATES = {
    EVENT_SCRIMMAGE,
    EVENT_KICKOFF,
    EVENT_PUNT,
    EVENT_FIELD_GOAL,
    EVENT_TRY,
    EVENT_NO_PLAY,
    EVENT_PENALTY_ONLY,
    EVENT_UNKNOWN,
}
_HEADER_ALIASES = {
    "qtr": "quarter",
    "quarter": "quarter",
    "period": "quarter",
    "time": "clock",
    "game time": "clock",
    "clock": "clock",
    "down": "down",
    "down & distance": "down_distance",
    "down distance": "down_distance",
    "down/distance": "down_distance",
    "down and distance": "down_distance",
    "distance": "distance",
    "to go": "distance",
    "yards to go": "distance",
    "spot": "yardline",
    "ball on": "yardline",
    "ball spot": "yardline",
    "field pos": "yardline",
    "field position": "yardline",
    "yardline": "yardline",
    "yard line": "yardline",
    "location": "yardline",
    "play": "description",
    "play by play": "description",
    "description": "description",
    "play description": "description",
    "result": "result",
    "yards": "yards_gained",
    "yards gained": "yards_gained",
    "gain": "yards_gained",
    "team": "possession_team_name",
    "team name": "possession_team_name",
    "offense": "possession_team_name",
    "offensive team": "possession_team_name",
    "offense team": "possession_team_name",
    "possession": "possession_team_name",
    "possession team": "possession_team_name",
    "play type": "play_type",
    "type": "event_type",
    "sequence": "source_sequence",
    "play number": "source_sequence",
    "event id": "source_event_id",
}


class ImportCancelledError(RuntimeError):
    """Raised when a user requests cancellation during source extraction."""


def _check_import_cancelled(cancel_callback=None):
    if cancel_callback is not None and cancel_callback():
        raise ImportCancelledError("Play-by-play extraction was cancelled.")


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def _header_key(value: Any) -> str:
    # Removing punctuation such as '&' can leave doubled spaces
    # ("Down & Distance" -> "down  distance"); normalize again.
    return re.sub(
        r"\s+", " ",
        re.sub(r"[^a-z0-9 ]+", "", _clean(value).casefold())
    ).strip()


def _build_source_field_evidence(headers: list[str], rows: list[list[str]], *, element_tag=None, element_classes=None) -> list[dict[str, Any]]:
    """Retain bounded column evidence for context-specific field intelligence."""
    evidence = []
    clean_headers = [_clean(value) for value in headers]
    for index, label in enumerate(clean_headers):
        if not label:
            continue
        samples = []
        observed_value_count = 0
        for row in rows:
            value = _clean(row[index]) if index < len(row) else ""
            if value:
                observed_value_count += 1
                if value not in samples and len(samples) < 12:
                    samples.append(value[:300])
        nearby = [value for offset, value in enumerate(clean_headers)
                  if offset != index and abs(offset - index) <= 2 and value]
        evidence.append({
            "source_label": label[:150],
            "sample_values": samples,
            "sampled_value_count": len(samples),
            "observed_value_count": observed_value_count,
            "nearby_headers": nearby[:8],
            "element_tag": element_tag,
            "element_classes": list(element_classes or [])[:12],
        })
    return evidence


def _mapped_row(headers: list[str], values: list[str]) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for header, value in zip(headers, values):
        key = _HEADER_ALIASES.get(_header_key(header))
        if key and _clean(value):
            record[key] = _clean(value)
    record["source_field_values"] = {
        _clean(header)[:150]: _clean(value)[:300]
        for header, value in zip(headers, values) if _clean(header) and _clean(value)
    }
    if "description" not in record:
        record["description"] = " | ".join(
            f"{h}: {v}" for h, v in zip(headers, values) if _clean(v)
        )
        record["_source_description_synthesized"] = True
    return record


def _looks_like_header(line: str) -> bool:
    normalized = _header_key(line)
    return (
        ("play" in normalized or "description" in normalized)
        and ("quarter" in normalized or "qtr" in normalized or "time" in normalized)
    )


def _infer_play_type_from_description(description: Any) -> str | None:
    """Infer run/pass only from an explicit action; leave ambiguous plays unknown."""
    text = _clean(description)
    if re.search(
        r"\b(?:pass(?:es|ed)?|throw(?:s|ing|n)?|incomplete|intercept(?:ed|ion)|"
        r"sack(?:ed)?|spike(?:s|d)?)\b",
        text,
        re.I,
    ):
        return "pass"
    if re.search(
        r"\b(?:rush(?:es|ed)?|run(?:s|ning)?|ran|scramble(?:s|d)?|"
        r"kneel(?:s|ed)?|keeper|keep(?:s|t)|carr(?:y|ies|ied))\b",
        text,
        re.I,
    ):
        return "run"
    return None


def _parse_free_text_line(line: str, order: int) -> dict[str, Any]:
    """Extract useful fields while retaining the exact source line."""
    source_text = str(line or "").strip()
    text = _clean(source_text)
    record: dict[str, Any] = {
        "description": text,
        "source_text": source_text,
        "source_sequence": str(order),
        "record_kind": "event",
        "extraction_status": "extracted",
    }

    compact_down_distance = re.match(
        r"^\s*([1-4])\s*[-–]\s*(\d{1,2})\s+([A-Z]{2,5}\d{1,2})\b",
        text,
        re.I,
    )
    prefix = None if compact_down_distance else re.match(
        r"^(?:play\s*)?#?(\d{1,4})[.): -]+(.+)$", text, re.I
    )
    if prefix:
        record["source_sequence"] = prefix.group(1)
        text = prefix.group(2)
        record["description"] = text

    quarter = re.search(
        r"\b(?:q(?:tr|uarter)?\s*)?([1-4])(?:st|nd|rd|th)?\s+quarter\b"
        r"|\bQ([1-4])\b"
        r"|\b(first|second|third|fourth)\s+quarter\b",
        text, re.I,
    )
    if quarter:
        word_quarters = {"first": "1", "second": "2", "third": "3", "fourth": "4"}
        record["quarter"] = (
            quarter.group(1) or quarter.group(2)
            or word_quarters.get((quarter.group(3) or "").casefold())
        )
    if compact_down_distance:
        record["down"] = compact_down_distance.group(1)
        record["distance"] = compact_down_distance.group(2)
        record["yardline"] = compact_down_distance.group(3).upper()

    clock = re.search(r"\b([0-9]{1,2}:[0-5][0-9])\b", text)
    if clock:
        record["clock"] = clock.group(1)

    down_distance = re.search(
        r"\b([1-4])(?:st|nd|rd|th)\s*(?:and|&)\s*(\d{1,2})\b",
        text, re.I,
    )
    if down_distance:
        record["down"] = down_distance.group(1)
        record["distance"] = down_distance.group(2)

    spot = re.search(r"\b(?:at|to)\s+([A-Z]{2,5}\s*\d{1,2})\b", text)
    if spot:
        record.setdefault("yardline", re.sub(r"\s+", "", spot.group(1).upper()))

    yards = re.search(
        r"\bfor\s+(-?\d+)\s+yards?\b|\b(-?\d+)\s+yard\s+(?:gain|loss)\b",
        text, re.I,
    )
    if yards:
        value = yards.group(1) or yards.group(2)
        record["yards_gained"] = value

    lower = text.casefold()
    inferred_play_type = _infer_play_type_from_description(text)
    if inferred_play_type:
        record["play_type"] = inferred_play_type
    elif re.search(r"\bno play\b", lower):
        record["play_type"] = "no_play"

    if "touchdown" in lower:
        record["result"] = "touchdown"
    elif "intercept" in lower:
        record["result"] = "interception"
    elif "fumble" in lower:
        record["result"] = "fumble"
    elif "incomplete" in lower:
        record["result"] = "incomplete"
    elif "first down" in lower:
        record["result"] = "first_down"
    return record


def _quarter_heading_number(line: str) -> str | None:
    value = _clean(line).casefold()
    word_match = re.search(r"\b(first|second|third|fourth)\s+quarter\b", value)
    if word_match:
        return {"first": "1", "second": "2", "third": "3", "fourth": "4"}[word_match.group(1)]
    numeric_match = re.search(
        r"\b(?:start of\s+)?(?:quarter\s*#?\s*([1-4])|([1-4])(?:st|nd|rd|th)\s+quarter)\b",
        value,
    )
    if numeric_match:
        return numeric_match.group(1) or numeric_match.group(2)
    return None


def _is_source_heading(line: str) -> bool:
    value = _header_key(line)
    return value in {
        "play by play", "scoring summary", "drive summary", "team",
        "quarter", "period", "game summary", "statistics", "box score",
        "first quarter", "second quarter", "third quarter", "fourth quarter",
    } or bool(re.fullmatch(
        r"(?:Q[1-4]|[1-4](?:st|nd|rd|th)\s+quarter|(?:first|second|third|fourth) quarter(?:\s+[A-Z]{2,5}){0,2}|first half|second half)",
        line.strip(), re.I,
    ))


def _parse_clipboard_structured_blocks(source, raw_lines, cancel_callback=None):
    """Extract multiple copied tables as typed source sections and PBP rows.

    Clipboard exports frequently contain several tab/pipe-delimited blocks:
    scoring, team stats, player stats, drives, and chronological plays. Each
    block is classified independently so statistical rows never become plays.
    """
    # Preserve leading/trailing tab cells: they carry blank grouped
    # headers and column alignment in copied multi-row tables.
    nonempty = [
        (index + 1, line.strip(" "))
        for index, line in enumerate(raw_lines) if line.strip()
    ]
    if not any("\t" in line or "|" in line for _line_number, line in nonempty):
        return None

    blocks = []
    current = []
    for line_number, line in nonempty:
        if current and line_number > current[-1][0] + 1:
            blocks.append(current)
            current = []
        current.append((line_number, line))
    if current:
        blocks.append(current)

    # Athletic sites commonly place several tables back-to-back without a
    # blank line. Split at a new recognizable header, retaining its preceding
    # un-delimited section title as the next table's heading.
    split_blocks = []
    for block in blocks:
        start = 0
        for index in range(1, len(block)):
            line = block[index][1]
            if not ("\t" in line or "|" in line):
                continue
            delimiter_for_split = "\t" if "\t" in line else "|"
            try:
                cells = [_clean(value) for value in next(csv.reader(
                    [line], delimiter=delimiter_for_split,
                    skipinitialspace=True
                ))]
            except (csv.Error, StopIteration):
                continue
            keys = {_header_key(value) for value in cells if value}
            header_markers = {
                "player", "player name", "name", "athlete", "statistic", "cmp", "att", "yds",
                "quarter", "qtr", "time", "down", "distance", "play",
                "description", "drive started", "drive ended",
            }
            if len(cells) >= 2 and len(keys & header_markers) >= 2:
                previous = block[index - 1][1]
                if not ("\t" in previous or "|" in previous):
                    split_blocks.append(block[start:index - 1])
                    start = max(start, index - 1)
        if start < len(block):
            split_blocks.append(block[start:])
    blocks = [block for block in split_blocks if block]

    records = []
    source_sections = []
    table_inventory = []
    ignored_lines = []
    consumed_lines = set()
    table_index = 0
    pending_heading = None

    def parse_cells(line, delimiter):
        try:
            cells = [_clean(value) for value in next(csv.reader(
                [line], delimiter=delimiter, skipinitialspace=True
            ))]
        except (csv.Error, StopIteration):
            return []
        if delimiter == "|":
            if cells and not cells[0]:
                cells = cells[1:]
            if cells and not cells[-1]:
                cells = cells[:-1]
        return cells

    def is_separator(cells):
        return bool(cells) and all(
            not value or re.fullmatch(r":?-{3,}:?", value)
            for value in cells
        )

    for block_index, block in enumerate(blocks):
        _check_import_cancelled(cancel_callback)
        lines = [item[1] for item in block]
        line_numbers = [item[0] for item in block]
        header_position = next(
            (
                index for index, line in enumerate(lines[:3])
                if "\t" in line or "|" in line
            ),
            None,
        )
        if header_position is None:
            # A copied heading may be separated from its table by a blank line.
            if len(lines) == 1 and block_index + 1 < len(blocks):
                next_lines = [item[1] for item in blocks[block_index + 1]]
                if next_lines and ("\t" in next_lines[0] or "|" in next_lines[0]):
                    pending_heading = lines[0]
                    consumed_lines.add(line_numbers[0])
                    ignored_lines.append({
                        "line": line_numbers[0], "text": lines[0],
                        "reason": "recognized_table_heading",
                    })
                    continue
            continue

        delimiter = "\t" if "\t" in lines[header_position] else "|"
        headers = parse_cells(lines[header_position], delimiter)
        if len(headers) < 2 or not any(headers):
            continue
        heading = (
            lines[header_position - 1]
            if header_position > 0 else pending_heading or ""
        )
        pending_heading = None

        # Flatten grouped drive-chart headers such as "Drive Started" above
        # "Spot / Time / Obtained" while retaining each leaf label.
        if header_position + 1 < len(lines):
            second_header = parse_cells(lines[header_position + 1], delimiter)
            if (
                abs(len(second_header) - len(headers)) <= 1
                and any(second_header)
                and sum(bool(value) for value in second_header) >= 2
                and any(not value for value in headers)
            ):
                column_count = max(len(headers), len(second_header))
                headers = (headers + [""] * (column_count - len(headers)))
                second_header = (
                    second_header + [""] * (column_count - len(second_header))
                )
                headers = [
                    _clean(f"{parent} {child}") if parent and child
                    else child or parent
                    for parent, child in zip(headers, second_header)
                ]
                header_position += 1

        data_rows = []
        data_line_numbers = []
        for offset in range(header_position + 1, len(lines)):
            values = parse_cells(lines[offset], delimiter)
            if not values or is_separator(values) or not any(values):
                continue
            data_rows.append(values)
            data_line_numbers.append(line_numbers[offset])

        if not data_rows:
            continue

        section_type = _classify_website_table_section(
            headers, heading=heading
        )
        header_signals = sum(
            1 for value in headers
            if (
                _header_key(value) in _HEADER_ALIASES
                or _header_key(value) in {
                    "player", "player name", "name", "athlete", "statistic",
                    "team", "teams", "team name", "school", "position",
                    "pos", "class", "year", "jersey", "jersey number",
                }
            )
        )
        if section_type == "unknown" and header_signals < 2:
            # A pipe can be part of a free-text play line; don't mistake it
            # for a table unless the row has credible column-header evidence.
            continue
        stat_group = _classify_website_stat_group(heading, "", headers)
        table_inventory.append({
            "source_table_index": table_index,
            "source_table_heading": heading or None,
            "section_type": section_type,
            "row_count": len(data_rows),
            "column_count": len(headers),
            "header_detected": True,
        })
        for line_number in line_numbers:
            consumed_lines.add(line_number)
        if header_position > 0:
            ignored_lines.append({
                "line": line_numbers[header_position - 1],
                "text": heading,
                "reason": "recognized_table_heading",
            })

        if section_type == "play_by_play":
            evidence = _build_source_field_evidence(headers, data_rows)
            for row_index, (values, line_number) in enumerate(
                zip(data_rows, data_line_numbers), start=1
            ):
                _check_import_cancelled(cancel_callback)
                record = _mapped_row(headers, values)
                record["source_sequence"] = (
                    record.get("source_sequence") or str(row_index)
                )
                record["source_text"] = lines[
                    line_numbers.index(line_number)
                ]
                record["source_line_start"] = line_number
                record["source_line_end"] = line_number
                record["source_table_index"] = table_index
                record["source_row_index"] = row_index
                record["record_kind"] = "event"
                record["extraction_status"] = "extracted"
                if not records:
                    record["source_field_evidence"] = evidence
                records.append(record)
        else:
            source_sections.append({
                "section_type": section_type,
                "stat_group": stat_group,
                "source_table_index": table_index,
                "source_table_heading": heading or None,
                "headers": headers,
                "rows": [
                    {
                        "source_row_index": row_index,
                        "source_line_start": data_line_numbers[row_index - 1],
                        "source_line_end": data_line_numbers[row_index - 1],
                        "values": values,
                        "source_field_values": {
                            _clean(headers[index])[:150]: value[:500]
                            for index, value in enumerate(values)
                            if index < len(headers) and _clean(headers[index]) and value
                        },
                    }
                    for row_index, values in enumerate(data_rows, start=1)
                ],
                "source_locator": {
                    "source_line_start": line_numbers[0],
                    "source_line_end": line_numbers[-1],
                    "source_table_index": table_index,
                },
                "extraction_status": "raw_section_extracted",
                "interpretation_status": "unreconciled",
            })
        table_index += 1

    if not table_inventory:
        return None

    leftover = [
        (line_number, line)
        for line_number, line in nonempty
        if line_number not in consumed_lines
    ]
    free_report = None
    if leftover:
        free_text = "\n".join(line for _line_number, line in leftover)
        try:
            free_report = parse_clipboard_text_with_report(
                free_text, cancel_callback=cancel_callback
            )
        except ValueError:
            free_report = None
        if free_report:
            line_map = [line_number for line_number, _line in leftover]
            for record in free_report["records"]:
                start = int(record.get("source_line_start") or 1)
                end = int(record.get("source_line_end") or start)
                if 1 <= start <= len(line_map):
                    record["source_line_start"] = line_map[start - 1]
                if 1 <= end <= len(line_map):
                    record["source_line_end"] = line_map[end - 1]
                records.append(record)
            ignored_lines.extend(free_report.get("ignored_lines") or [])

    records.sort(key=lambda item: int(item.get("source_line_start") or 0))
    if not records:
        records = [{
            "description": "Clipboard source contained structured statistical sections.",
            "source_sequence": "1",
            "event_type": EVENT_UNKNOWN,
            "record_kind": "source_page_context",
            "extraction_status": "statistical_sections_only",
            "source_line_start": min(consumed_lines) if consumed_lines else 1,
            "source_line_end": max(consumed_lines) if consumed_lines else 1,
        }]

    for record in records:
        record["source_document_text"] = source
    if source_sections and records:
        records[0]["source_sections"] = source_sections
        records[0]["source_table_inventory"] = table_inventory

    free_covered = (
        int(free_report.get("covered_line_count") or 0)
        if free_report else 0
    )
    covered = len(consumed_lines) + free_covered
    return {
        "records": records,
        "source_sections": source_sections,
        "table_inventory": table_inventory,
        # Blank separators are not source content; row locators still retain
        # their original physical line numbers.
        "source_line_count": len(nonempty),
        "covered_line_count": min(covered, len(nonempty)),
        "ignored_lines": ignored_lines,
        "unclassified_record_count": (
            int(free_report.get("unclassified_record_count") or 0)
            if free_report else 0
        ),
        "coverage_complete": covered >= len(nonempty),
        "extraction_mode": "clipboard_structured_sections",
    }


def _drive_context_from_line(line: str, quarter: int | None = None):
    """Extract a provider's explicit 'Team drive starts at 14:32' heading."""
    text = _clean(line).strip(" *#>\\t")
    match = re.search(
        r"(?P<prefix>.+?)\\s+drive\\s+starts?\\s+at\\s+(?P<clock>\\d{1,2}:[0-5]\\d)",
        text,
        re.I,
    )
    if not match:
        return None
    team_name = match.group("prefix").split("|")[-1].strip(" .:—-")
    team_name = re.sub(
        r"^(?:[1-4](?:st|nd|rd|th)\\s+and\\s+\\d{1,2}\\s+at\\s+\\S+\\s*)",
        "",
        team_name,
        flags=re.I,
    ).strip(" .:—-")
    if not team_name:
        return None
    return {
        "team_name": team_name,
        "clock": match.group("clock"),
        "quarter": quarter,
    }


def _attach_drive_context_to_records(records, raw_lines):
    """Attach the latest explicit drive-start team to source-ordered records."""
    if not records:
        return records
    ordered = sorted(
        records,
        key=lambda item: int(item.get("source_line_start") or 0),
    )
    current_drive = None
    current_quarter = None
    record_index = 0
    for line_number, line in enumerate(raw_lines, start=1):
        heading_quarter = _quarter_heading_number(line)
        if heading_quarter:
            current_quarter = heading_quarter
            if current_drive:
                current_drive = {**current_drive, "quarter": current_quarter}
        marker = _drive_context_from_line(line, current_quarter)
        if marker:
            current_drive = {**marker, "source_line": line_number}
        while record_index < len(ordered):
            record = ordered[record_index]
            record_line = int(record.get("source_line_start") or 0)
            if not record_line:
                # Context-only records without a line locator cannot inherit
                # line-specific context, but must not block later located rows.
                record_index += 1
                continue
            if record_line > line_number:
                break
            if current_quarter and record.get("quarter") in (None, ""):
                record["quarter"] = current_quarter
            if current_drive and not record.get("drive_context"):
                record["drive_context"] = dict(current_drive)
            record_index += 1
    return records


def parse_clipboard_text_with_report(text: str, cancel_callback=None) -> dict[str, Any]:
    """
    Parse the complete supplied text and return an auditable coverage report.

    Every non-empty source line is either attached to an extracted record or
    explicitly listed as a recognized heading. Unrecognized lines are retained
    as source events instead of being silently discarded.
    """
    _check_import_cancelled(cancel_callback)
    source = str(text or "")
    if not source.strip():
        raise ValueError("Paste play-by-play text before importing.")

    raw_lines = source.splitlines()
    nonempty = [(index + 1, line.strip()) for index, line in enumerate(raw_lines) if line.strip()]
    if not nonempty:
        raise ValueError("The supplied play-by-play text is empty.")

    structured_report = _parse_clipboard_structured_blocks(
        source, raw_lines, cancel_callback=cancel_callback
    )
    if structured_report is not None:
        structured_report["records"] = _attach_drive_context_to_records(
            structured_report.get("records") or [], raw_lines
        )
        return structured_report

    first_line = nonempty[0][1]
    delimiter = "\t" if "\t" in first_line else "|" if "|" in first_line else None
    if delimiter and _looks_like_header(first_line):
        parsed = list(csv.reader([line for _, line in nonempty], delimiter=delimiter))
        headers = [_clean(value) for value in parsed[0]]
        data_rows = [[_clean(value) for value in row] for row in parsed[1:]]
        source_field_evidence = _build_source_field_evidence(headers, data_rows)
        records = []
        for row_index, row in enumerate(data_rows, start=1):
            _check_import_cancelled(cancel_callback)
            values = [_clean(value) for value in row]
            if not any(values):
                continue
            record = _mapped_row(headers, values)
            record["source_sequence"] = record.get("source_sequence") or str(row_index)
            record["source_text"] = nonempty[row_index][1]
            record["source_line_start"] = nonempty[row_index][0]
            record["source_line_end"] = nonempty[row_index][0]
            record["record_kind"] = "event"
            record["source_extraction_method"] = "html_table"
            record["extraction_status"] = "extracted"
            record["source_document_text"] = source
            if not records:
                record["source_field_evidence"] = source_field_evidence
            records.append(record)
        if not records:
            raise ValueError("A table header was found, but it contained no data rows.")
        records = _attach_drive_context_to_records(records, raw_lines)
        return {
            "records": records,
            "source_line_count": len(nonempty),
            "covered_line_count": len(nonempty),
            "ignored_lines": [],
            "unclassified_record_count": sum(
                1 for record in records
                if not _clean(record.get("description"))
            ),
            "coverage_complete": True,
        }

    records: list[dict[str, Any]] = []
    ignored_lines: list[dict[str, Any]] = []
    current_quarter = None
    for line_number, line in nonempty:
        _check_import_cancelled(cancel_callback)
        heading_quarter = _quarter_heading_number(line)
        if heading_quarter:
            current_quarter = heading_quarter
        drive_marker = _drive_context_from_line(line, current_quarter)
        if drive_marker and not re.search(
            r"\b(?:rush|rushed|run|ran|pass|passed|punt|punted|kickoff|"
            r"field goal|return|sack|scramble|kneel|spike|intercept|fumble|"
            r"penalty|timeout)\\b",
            line,
            re.I,
        ):
            ignored_lines.append({
                "line": line_number,
                "text": line,
                "reason": "drive_start_context",
            })
            continue
        if _is_source_heading(line):
            ignored_lines.append({"line": line_number, "text": line, "reason": "recognized_source_heading"})
            continue

        previous = records[-1] if records else None
        previous_description = _clean(previous.get("description")) if previous else ""
        previous_lower = previous_description.casefold()
        has_sequence_context = bool(
            re.search(r"\b[1-4](?:st|nd|rd|th)\s*(?:and|&)\s*\d{1,2}\b", line, re.I)
            or re.match(r"^\s*[1-4]\s*[-–]\s*\d{1,2}\s+[A-Z]{2,5}\d{1,2}\b", line, re.I)
            or re.search(r"\b\d{1,2}:[0-5]\d\b", line)
            or re.search(r"\bQ[1-4]\b|\b[1-4](?:st|nd|rd|th)\s+quarter\b", line, re.I)
        )
        timeline_or_stoppage = bool(re.match(
            r"^\s*(?:team\s+)?(?:timeout|time out|quarter break|end of quarter|"
            r"end of half|end of game|replay|review|media timeout|injury timeout|"
            r"no play|penalty|officials)\b", line, re.I,
        ))
        player_action_line = bool(
            re.search(r"#\d{1,2}\s+[A-Z]\.?\s*[A-Za-z]", line)
            and re.search(
                r"\b(?:rush|rushed|run|ran|pass|passed|punt|kickoff|field goal|"
                r"return|sack|scramble|kneel|spike|intercept|fumble)\b",
                line, re.I,
            )
        )
        # Continuation lines commonly carry the second half of a single play:
        # forced/recovered fumbles, returns, laterals, and wrapped descriptions.
        continuation_marker = bool(re.search(
            r"^(?:for\b|at\b|to\b|forced by\b|recovered by\b|"
            r"fumbled by\b|lateral to\b|tackled by\b|assisted by\b|"
            r"pass broken up by\b|return(?:ed)?\b)",
            line, re.I,
        ))
        continuation_of_multi_action = any(
            marker in previous_lower
            for marker in ("fumbled by", "recovered by", "forced by", "lateral to")
        )
        action_line = bool(re.search(
            r"\b(?:rush|rushed|run|ran|pass|passed|punt|punted|kickoff|"
            r"field goal|return|returned|sack|scramble|kneel|spike|"
            r"intercept|interception|fumble|penalty|timeout|touchdown|no play)\b",
            line, re.I,
        ))
        previous_has_sequence_context = bool(
            previous and (
                (previous.get("down") not in (None, "") and previous.get("distance") not in (None, ""))
                or re.search(r"\b[1-4](?:st|nd|rd|th)\s*(?:and|&)\s*\d{1,2}\b", previous_description, re.I)
            )
        )
        previous_has_action = bool(re.search(
            r"\b(?:rush|rushed|run|ran|pass|passed|punt|punted|kickoff|"
            r"field goal|return|returned|sack|scramble|kneel|spike|"
            r"intercept|interception|fumble|penalty|timeout|touchdown|no play)\b",
            previous_description, re.I,
        ))
        # Some providers put down/distance/clock context in one DOM node and
        # the actual player action in the next. Join that pair into one play
        # before normalizing; otherwise one play becomes two fake records.
        if (
            previous is not None
            and previous_has_sequence_context
            and not previous_has_action
            and not (
                re.search(r"\b[1-4](?:st|nd|rd|th)\s*(?:and|&)\s*\d{1,2}\b", line, re.I)
                or re.match(r"^\s*[1-4]\s*[-–]\s*\d{1,2}\s+[A-Z]{2,5}\d{1,2}\b", line, re.I)
            )
            and action_line
        ):
            previous["description"] = _clean(previous_description + " " + line)
            previous["source_text"] = str(previous.get("source_text", "")) + "\n" + line
            previous["source_line_end"] = line_number
            sequence = previous.get("source_sequence")
            start_line = previous.get("source_line_start")
            combined = _parse_free_text_line(previous["source_text"], len(records))
            previous.update(combined)
            previous["source_sequence"] = sequence
            previous["source_line_start"] = start_line
            previous["source_line_end"] = line_number
            continue

        # A line that is neither a play start nor a recognizable continuation
        # is retained as its own unknown event. This prevents officials' notes,
        # provider annotations, and unfamiliar event labels from disappearing
        # inside the preceding play description.
        player_continuation = bool(
            line.startswith("#") and continuation_of_multi_action
        )
        starts_new_record = (
            previous is None
            or has_sequence_context
            or timeline_or_stoppage
            or (player_action_line and not continuation_marker and not continuation_of_multi_action)
            or (previous is not None and not continuation_marker and not player_continuation)
        )

        if starts_new_record:
            record = _parse_free_text_line(line, len(records) + 1)
            if current_quarter and not record.get("quarter"):
                record["quarter"] = current_quarter
            record["source_line_start"] = line_number
            record["source_line_end"] = line_number
            records.append(record)
        else:
            previous["description"] = _clean(previous.get("description", "") + " " + line)
            previous["source_text"] = str(previous.get("source_text", "")) + "\n" + line
            previous["source_line_end"] = line_number
            # Re-run field extraction on the complete wrapped source while
            # preserving the original record sequence and source line span.
            sequence = previous.get("source_sequence")
            start_line = previous.get("source_line_start")
            end_line = previous.get("source_line_end")
            combined = _parse_free_text_line(previous["source_text"], len(records))
            previous.update(combined)
            previous["source_sequence"] = sequence
            previous["source_line_start"] = start_line
            previous["source_line_end"] = end_line

    if not records:
        raise ValueError("No play-by-play records could be read from the text.")

    records = _attach_drive_context_to_records(records, raw_lines)
    for record in records:
        record["source_document_text"] = source

    covered = sum(
        int(record.get("source_line_end", 0)) - int(record.get("source_line_start", 0)) + 1
        for record in records
    ) + len(ignored_lines)
    source_line_count = len(nonempty)
    unclassified = sum(
        1 for record in records
        if not _clean(record.get("description"))
    )
    return {
        "records": records,
        "source_line_count": source_line_count,
        "covered_line_count": min(covered, source_line_count),
        "ignored_lines": ignored_lines,
        "unclassified_record_count": unclassified,
        "coverage_complete": covered >= source_line_count,
    }



def _attach_source_coverage(records, report, extraction_mode=None):
    """Copy compact document-level extraction coverage onto staged records."""
    summary = {
        "source_line_count": int(report.get("source_line_count") or 0),
        "covered_line_count": int(report.get("covered_line_count") or 0),
        "ignored_line_count": len(report.get("ignored_lines") or []),
        "unclassified_record_count": int(
            report.get("unclassified_record_count") or 0
        ),
        "coverage_complete": bool(report.get("coverage_complete", False)),
        "record_coverage_complete": bool(report.get("record_coverage_complete", report.get("coverage_complete", False))),
        "page_section_identified": bool(report.get("page_section_identified", False)),
        "page_section_boundary_status": report.get("page_section_boundary_status") or "not_reported",
        "page_section_coverage_complete": bool(report.get("page_section_coverage_complete", False)),
        "source_retained": bool(report.get("source_retained", True)),
        "extraction_mode": extraction_mode or report.get("extraction_mode"),
        "source_url": report.get("source_url"),
        "provider_family": (report.get("provider") or {}).get("provider_family"),
        "provider_kind": (report.get("provider") or {}).get("provider_kind"),
        "tables_discovered": int(report.get("tables_discovered") or report.get("table_count") or 0),
        "tables_recognized": int(report.get("tables_recognized") or 0),
        "tables_structurally_recognized": int(report.get("tables_structurally_recognized") or 0),
        "tables_classified": int(report.get("tables_classified") or 0),
        "pbp_tables_recognized": int(report.get("pbp_tables_recognized") or 0),
        "table_coverage": dict(report.get("table_coverage") or {}),
        "pbp_extraction_sources": dict(report.get("pbp_extraction_sources") or {}),
        "pbp_rows_extracted": int(
            report["pbp_rows_extracted"]
            if report.get("pbp_rows_extracted") is not None
            else len(records)
        ),
        "non_play_sections_extracted": int(report.get("non_play_sections_extracted") or len(report.get("source_sections") or [])),
        "unclassified_table_count": int(report.get("unclassified_table_count") or 0),
        "unclassified_table_indices": list(report.get("unclassified_table_indices") or []),
        "embedded_data_discovered": len(report.get("embedded_data_inventory") or []),
        "embedded_json_play_rows_extracted": int(report.get("embedded_json_play_rows_extracted") or 0),
        "extraction_warnings": list(report.get("extraction_warnings") or []),
    }
    unclassified_tables = [
        {
            "table_index": item.get("source_table_index"),
            "table_id": item.get("source_table_id"),
            "heading": item.get("source_table_heading"),
            "caption": item.get("source_table_caption"),
            "row_count": item.get("row_count", 0),
            "column_count": item.get("column_count", 0),
            "headers": list(item.get("unclassified_headers") or []),
            "sample_rows": [
                list(row) for row in item.get("unclassified_sample_rows") or []
            ],
        }
        for item in report.get("table_inventory") or []
        if item.get("section_type") == "unknown"
    ][:5] if report.get("tables_discovered") is not None else []
    for record in records:
        record["source_coverage"] = dict(summary)
    if records and unclassified_tables:
        # Keep detailed examples once per import; the compact counts remain
        # available on every row without multiplying page evidence.
        records[0]["source_coverage"]["unclassified_tables"] = unclassified_tables
    if records:
        # Keep the extracted non-play sections once at document scope, not
        # duplicated across every event row.
        if report.get("source_sections"):
            records[0]["source_sections"] = report["source_sections"]
        if report.get("table_inventory"):
            records[0]["source_table_inventory"] = report["table_inventory"]
        if report.get("embedded_data_inventory"):
            records[0]["embedded_data_inventory"] = report["embedded_data_inventory"]
    return records


def parse_clipboard_text(text: str, cancel_callback=None) -> list[dict[str, Any]]:
    """Backward-compatible list API backed by the auditable parser."""
    report = parse_clipboard_text_with_report(text, cancel_callback=cancel_callback)
    return _compact_repeated_source_payloads(_attach_source_coverage(
        report["records"], report, extraction_mode="clipboard_text"
    ))



_WEBSITE_PROVIDER_FAMILIES = {
    "sidearm": {
        "label": "SIDEARM Sports",
        "kind": "website_platform",
        # SIDEARM's production assets are also served from this known
        # CloudFront distribution on some school sites (including Harding).
        "domains": (
            "sidearmsports.com", "dbukjj6eu5tsf.cloudfront.net",
            "goccusports.com", "uabsports.com", "gohuskies.com",
            "broncosports.com", "famuathletics.com",
            # Official athletics hosts confirmed by the live game-page
            # matrix. Some embed StatBroadcast widgets for auxiliary live
            # stats, but the game/boxscore pages themselves are Sidearm.
            "bceagles.com", "georgiadogs.com", "gophersports.com",
            "msubobcats.com", "ohiostatebuckeyes.com", "utmsports.com",
            # Additional official SIDEARM game-page hosts confirmed by live
            # extraction. Embedded StatBroadcast widgets do not change the
            # platform hosting the official game page.
            "ballstatesports.com", "cubuffs.com", "goduke.com",
            "seminoles.com", "fightingillini.com", "jaxstatesports.com",
            "kuathletics.com", "latechsports.com", "umterps.com",
            "meangreensports.com", "soonersports.com", "olemisssports.com",
            "goducks.com", "scarletknights.com", "smumustangs.com",
            "utsports.com", "umassathletics.com", "unipanthers.com",
            "utahutes.com", "godeacs.com", "wvusports.com",
            # SIDEARM pages can be served from dedicated CloudFront
            # distributions rather than the school's public hostname.
            "d11rxijfksshz7.cloudfront.net",
            "d195hqvwre713v.cloudfront.net",
            "d1tacpi2k4cwvj.cloudfront.net",
            "d36uvayrreleya.cloudfront.net",
            "d3jycsk0m72ya7.cloudfront.net",
            "d3164imkzcru7c.cloudfront.net",
        ),
        "signatures": (
            "sidearm-responsive.js", "assets.sidearmsports.com",
            "statcollector.sidearmsports.com", "sidearm sports",
        ),
    },
    "prestosports": {
        "label": "PrestoSports",
        "kind": "website_platform",
        "domains": ("prestosports.com", "prestostats.com", "prestolivestats.com"),
        "signatures": (
            "presto sports", "prestoweb", "prestosports", "prestostats",
            "prestolivestats.com", "presto stats", "statview",
        ),
    },
    "wmt_digital": {
        "label": "WMT Digital",
        "kind": "website_platform",
        # Clemson's official site is WMT Digital; its game-book PDFs are
        # served from a separate data subdomain without the CMS footer.
        "domains": ("wmt.digital", "clemsontigers.com", "data.clemsontigers.com"),
        "signatures": ("wmt digital", "astra cms", "wmt.digital"),
    },
    "statbroadcast": {
        "label": "StatBroadcast",
        "kind": "live_stats_feed",
        "domains": ("statbroadcast.com",),
        "signatures": ("statbroadcast", "stat broadcast", "statbroadcast.php"),
    },
}


def detect_website_provider(html: str, url: str | None = None) -> dict[str, Any]:
    """Identify a website/report provider from URL and page-level evidence.

    Provider recognition is deliberately independent of football-field
    interpretation. A provider is reported as unknown when the evidence is
    insufficient; the importer must not guess based on page appearance alone.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    url_text = _clean(url).casefold()
    asset_urls = [
        _clean(tag.get(attribute))
        for tag in soup.find_all(["script", "link", "iframe", "embed", "object"])
        for attribute in ("src", "href", "data")
        if tag.get(attribute)
    ]
    asset_text = " ".join(asset_urls).casefold()

    def provider_host(value):
        raw = _clean(value)
        if not raw:
            return ""
        parsed = urlparse(raw if "://" in raw or raw.startswith("//") else "//" + raw)
        return (parsed.hostname or "").casefold().rstrip(".")

    source_host = provider_host(url_text)
    asset_hosts = {
        host for host in (provider_host(value) for value in asset_urls) if host
    }

    def matches_provider_domain(host, domain):
        return bool(host) and (
            host == domain or host.endswith("." + domain)
        )
    metadata_text = " ".join(
        _clean(tag.get("content"))
        for tag in soup.find_all("meta")
        if tag.get("content")
    ).casefold()
    anchor_text = " ".join(
        _clean(anchor.get("href")) + " " + _clean(anchor.get_text(" ", strip=True))
        for anchor in soup.find_all("a")
    ).casefold()
    class_text = " ".join(
        " ".join(tag.get("class") or []) + " " + _clean(tag.get("id"))
        for tag in soup.find_all(True)
    ).casefold()
    title_text = _clean(soup.title.get_text(" ", strip=True)) if soup.title else ""
    evidence_text = " ".join((asset_text, metadata_text, anchor_text, class_text, title_text.casefold()))

    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    for family, profile in _WEBSITE_PROVIDER_FAMILIES.items():
        scores[family] = 0.0
        evidence[family] = []
        for domain in profile["domains"]:
            if matches_provider_domain(source_host, domain):
                scores[family] += 1.0
                evidence[family].append("source_url_domain:" + domain)
            if any(matches_provider_domain(host, domain) for host in asset_hosts):
                scores[family] += 0.95
                evidence[family].append("page_asset_domain:" + domain)
        for signature in profile["signatures"]:
            if "." in signature and not signature.endswith((".js", ".php")):
                matched = any(matches_provider_domain(host, signature) for host in asset_hosts)
            else:
                matched = signature in evidence_text
            if matched:
                scores[family] += 0.55
                evidence[family].append("page_signature:" + signature)

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    best_family, best_score = ranked[0]
    second_score = ranked[1][1] if len(ranked) > 1 else 0.0
    if best_score < 0.55 or best_score - second_score < 0.25:
        return {
            "provider_family": "unknown",
            "provider_label": "Unknown website provider",
            "provider_kind": "unknown",
            "confidence": 0.0,
            "evidence": [],
            "candidate_scores": scores,
        }

    confidence = min(0.99, 0.55 + best_score * 0.18)
    if any(item.startswith("source_url_domain:") for item in evidence[best_family]):
        confidence = max(confidence, 0.95)
    return {
        "provider_family": best_family,
        "provider_label": _WEBSITE_PROVIDER_FAMILIES[best_family]["label"],
        "provider_kind": _WEBSITE_PROVIDER_FAMILIES[best_family]["kind"],
        "confidence": round(confidence, 2),
        "evidence": evidence[best_family],
        "candidate_scores": scores,
    }


def _website_table_rows(table):
    """Return rows owned by this table, excluding nested-table descendants."""
    return [
        row for row in table.find_all("tr")
        if row.find_parent("table") is table
    ]


def _table_header_score(row) -> tuple[int, list[str]]:
    cells = row.find_all(["th", "td"], recursive=False)
    headers = [_clean(cell.get_text(" ", strip=True)) for cell in cells]
    mapped = [
        _HEADER_ALIASES.get(_header_key(value))
        for value in headers
    ]
    score = sum(2 for value in mapped if value == "description")
    score += sum(1 for value in mapped if value in {
        "quarter", "clock", "down", "distance", "yardline",
        "possession_team_name", "source_sequence",
    })
    if len(headers) == 1 and _header_key(headers[0]) in {
        "play", "play by play", "game start", "halftime",
    }:
        score -= 2
    return score, headers


def _find_website_table_header(rows, table=None):
    """Find the strongest actual header row, including explicit thead rows."""
    candidate_rows = []
    if table is not None:
        thead = table.find("thead")
        if thead and thead.find_parent("table") is table:
            candidate_rows.extend(
                row for row in thead.find_all("tr")
                if row.find_parent("table") is table
            )
    for row in rows[:15]:
        if row not in candidate_rows:
            candidate_rows.append(row)

    candidates = []
    for row in candidate_rows:
        try:
            index = rows.index(row)
        except ValueError:
            continue
        score, headers = _table_header_score(row)
        if score >= 2 and any(
            _HEADER_ALIASES.get(_header_key(value)) == "description"
            for value in headers
        ):
            candidates.append((score, -index, index, row, headers))
    if not candidates:
        return None, [], None
    _score, _negative_index, index, row, headers = max(candidates)
    return row, headers, index


def _parse_compound_down_distance(value: Any) -> dict[str, str]:
    text = _clean(value)
    match = re.search(
        r"\b([1-4])(?:st|nd|rd|th)\s*(?:and|&)\s*(\d{1,2})"
        r"(?:\s+at\s+([A-Z]{2,5}\s*\d{1,2}))?",
        text,
        re.I,
    )
    if not match:
        return {}
    result = {"down": match.group(1), "distance": match.group(2)}
    if match.group(3):
        result["yardline"] = re.sub(r"\s+", "", match.group(3).upper())
    return result


def _table_context(table, table_index: int) -> dict[str, Any]:
    caption = table.find("caption")
    heading = ""
    previous = table.find_previous(["h1", "h2", "h3", "h4", "h5", "h6"])
    if previous:
        heading = _clean(previous.get_text(" ", strip=True))
    return {
        "source_table_index": table_index,
        "source_table_id": _clean(table.get("id")) or None,
        "source_table_classes": list(table.get("class") or [])[:12],
        "source_table_caption": _clean(caption.get_text(" ", strip=True)) if caption else None,
        "source_table_heading": heading or None,
    }


def _classify_website_table_section(headers, heading="", caption="", table_id="", classes=None):
    """Classify a table by its own labels and nearby section context."""
    header_text = " ".join(_clean(value) for value in (headers or []))
    context = " ".join([
        _clean(heading), _clean(caption), _clean(table_id),
        " ".join(_clean(value) for value in (classes or [])),
    ])
    combined = f"{context} {header_text}".casefold()
    normalized_headers = {_header_key(value) for value in (headers or [])}
    has_player = bool(normalized_headers & {
        "player", "player name", "name", "athlete", "individual",
    })
    has_team = bool(normalized_headers & {"team", "teams", "team name"})
    has_play = any(
        _HEADER_ALIASES.get(_header_key(value)) == "description"
        for value in (headers or [])
    )

    if re.search(r"scoring summary|scoring plays|score by quarter", combined):
        return "scoring_summary"
    if has_play or re.search(r"play[- ]by[- ]play|game events|play log", context, re.I):
        return "play_by_play"
    if re.search(r"drive chart|all drives|drive summary|drive details", combined):
        return "drive_summary"
    if re.search(r"drive started.*drive ended|drive started drive ended", combined):
        return "drive_summary"
    if re.search(r"participation report|players who participated", combined):
        return "participation"
    if re.search(r"participation|players who participated|participating players", combined):
        return "participation"
    if re.search(r"roster|depth chart", combined):
        return "roster"
    if re.search(r"team statistics|team stats|game statistics", combined):
        return "team_statistics"
    if has_player and re.search(
        r"passing|rushing|receiving|defensive|tackles|interceptions|"
        r"punting|kicking|returns|individual statistics|player stats",
        combined, re.I,
    ):
        return "player_statistics"
    if has_player and len(normalized_headers) >= 2:
        return "player_statistics"
    if "statistic" in normalized_headers and len(normalized_headers) >= 3:
        return "team_statistics"
    if has_team and re.search(r"score|points|quarter|period", combined):
        return "scoring_summary"
    # Metadata is frequently presented in compact tables without a
    # surrounding heading, so inspect the actual column labels as well as
    # table-level context (Date / Time / Venue / Attendance / Weather).
    if re.search(r"game information|game notes|venue|attendance|weather|game date|kickoff time", combined, re.I):
        return "game_metadata"
    if re.search(r"team statistics|first downs|total offense|turnovers", combined):
        return "team_statistics"
    return "unknown"


def _classify_website_stat_group(heading="", caption="", headers=None):
    text = " ".join([
        _clean(heading), _clean(caption),
        " ".join(_clean(value) for value in (headers or [])),
    ]).casefold()
    patterns = (
        ("passing", r"passing|passer|completion"),
        ("rushing", r"rushing|rusher|rush attempts"),
        ("receiving", r"receiving|receiver|receptions"),
        ("defense", r"defensive|tackles|sacks|interceptions|pass break"),
        ("punting", r"punting|punter"),
        ("kick_returns", r"kickoff returns|kick returns"),
        ("punt_returns", r"punt returns"),
        ("kicking", r"kicking|place.?kicking|field goals|extra points"),
        ("scoring", r"scoring|touchdowns"),
    )
    for group, pattern in patterns:
        if re.search(pattern, text, re.I):
            return group
    return None


def _infer_website_stat_group_from_headers(headers, section_type=None):
    """Infer a player-stat group only from distinctive multi-column signatures."""
    keys = {_header_key(value) for value in (headers or [])}
    if not keys:
        return None
    has_player_identity = bool(keys & {"player", "player name", "name", "athlete"})
    if section_type is not None and section_type != "player_statistics":
        return None
    if section_type is None and not has_player_identity:
        return None

    if keys & {"solo", "sol", "ast", "assists", "tfl", "pbu", "pd", "forced fumbles", "ff", "fumble recoveries", "fr"}:
        return "defense"
    if keys & {"fgm", "fg made", "fga", "fg att", "xpm", "pat made", "xpa", "pat att"}:
        return "kicking"
    if keys & {"punts", "punt attempts", "net yds", "net", "in20", "in 20"}:
        if keys & {"in20", "in 20", "punt attempts", "punts"}:
            return "punting"
    if keys & {"kick returns", "kickoff returns", "kr"}:
        return "kick_returns"
    if keys & {"punt returns", "pr"}:
        return "punt_returns"
    if keys & {"rec", "receptions"} and keys & {
        "tgt", "tgts", "targets", "yds", "yards", "td",
    }:
        return "receiving"
    if keys & {"car", "carries", "rush attempts", "rush"}:
        return "rushing"
    if (
        keys & {"cmp", "comp", "completions"}
        and "att" in keys
        and keys & {"yds", "yards", "td", "int", "ints", "interceptions"}
    ):
        return "passing"
    return None


def _extract_website_source_sections(soup, cancel_callback=None):
    """Capture non-play statistical tables as typed, provenance-bearing sections.

    The source HTML remains the archival authority. These bounded structured
    rows make common game-book sections independently reviewable without
    treating their totals as play events or stat credits.
    """
    sections = []
    inventory = []
    for table_index, table in enumerate(soup.find_all("table")):
        _check_import_cancelled(cancel_callback)
        rows = _website_table_rows(table)
        caption_node = table.find("caption")
        heading_node = table.find_previous(["h1", "h2", "h3", "h4", "h5", "h6"])
        caption = _clean(caption_node.get_text(" ", strip=True)) if caption_node else ""
        heading = _clean(heading_node.get_text(" ", strip=True)) if heading_node else ""
        classes = list(table.get("class") or [])[:12]
        table_id = _clean(table.get("id"))
        header_row, headers, header_index = _find_website_table_header(rows, table=table)
        if header_row is None:
            # Statistical tables do not necessarily have a "Play" column.
            # Find their own header row without confusing it with PBP headers.
            candidates = []
            for candidate_index, candidate_row in enumerate(rows[:8]):
                cells = candidate_row.find_all(["th", "td"], recursive=False)
                candidate_headers = [
                    _clean(cell.get_text(" ", strip=True)) for cell in cells
                ]
                if len(candidate_headers) < 2:
                    continue
                th_count = sum(cell.name == "th" for cell in cells)
                tokens = " ".join(candidate_headers).casefold()
                signal_count = sum(
                    token in tokens for token in (
                        "player", "team", "quarter", "score", "att",
                        "yds", "yards", "tackles", "first downs",
                        "drive", "result", "time",
                    )
                )
                if th_count >= 2 or (candidate_index == 0 and th_count == len(cells)):
                    candidates.append((
                        th_count * 3 + signal_count, -candidate_index,
                        candidate_index, candidate_row, candidate_headers,
                    ))
            if candidates:
                _score, _negative_index, header_index, header_row, headers = max(candidates)
        if header_row is not None:
            values_rows = [
                [_clean(cell.get_text(" ", strip=True)) for cell in row.find_all(["th", "td"], recursive=False)]
                for row in rows[header_index + 1:]
            ]
            values_rows = [
                values for values in values_rows
                if values and any(values) and values != headers
            ]
        else:
            headers = []
            values_rows = [
                [_clean(cell.get_text(" ", strip=True)) for cell in row.find_all(["th", "td"], recursive=False)]
                for row in rows
            ]
            values_rows = [values for values in values_rows if values and any(values)]
        section_type = _classify_website_table_section(
            headers, heading, caption, table_id, classes
        )
        nonempty_cells = sum(bool(value) for row in values_rows for value in row)
        inventory.append({
            "source_table_index": table_index,
            "source_table_id": table_id or None,
            "source_table_caption": caption or None,
            "source_table_heading": heading or None,
            "source_table_classes": classes,
            "section_type": section_type,
            "row_count": len(values_rows),
            "column_count": max((len(row) for row in values_rows), default=len(headers)),
            "nonempty_cell_count": nonempty_cells,
            "header_detected": header_row is not None,
            "unclassified_headers": (
                list(headers[:16]) if section_type == "unknown" else []
            ),
            "unclassified_sample_rows": (
                [
                    [str(value)[:120] for value in row[:10]]
                    for row in values_rows[:3]
                ] if section_type == "unknown" else []
            ),
        })
        # Keep unknown tables as first-class source sections. The table inventory
        # is useful for coverage, but sample rows alone are not enough to review
        # unfamiliar source content or recover unmapped columns later.
        if section_type == "play_by_play" or not values_rows:
            continue
        sections.append({
            "section_type": section_type,
            "stat_group": (
                _classify_website_stat_group(heading, caption, headers)
                or _infer_website_stat_group_from_headers(headers, section_type)
            ),
            "source_table_index": table_index,
            "source_table_id": table_id or None,
            "source_table_caption": caption or None,
            "source_table_heading": heading or None,
            "source_table_classes": classes,
            "headers": list(headers),
            "rows": [
                {
                    "source_row_index": row_index,
                    "values": values,
                    "source_field_values": {
                        _clean(headers[index])[:150]: value[:500]
                        for index, value in enumerate(values)
                        if index < len(headers) and _clean(headers[index]) and value
                    },
                }
                for row_index, values in enumerate(values_rows, start=1)
            ],
            "source_field_evidence": _build_source_field_evidence(
                headers, values_rows, element_tag="table",
                element_classes=classes,
            ) if headers else [],
            "extraction_status": "raw_section_extracted",
            "interpretation_status": "unreconciled",
        })
    return sections, inventory


def _finalize_website_table_inventory(table_inventory, records, source_sections):
    """Attach independent discovery, recognition, extraction, and interpretation states."""
    sections_by_table = {}
    for section in source_sections or []:
        table_index = section.get("source_table_index")
        if table_index is not None:
            sections_by_table.setdefault(table_index, []).append(section)

    records_by_table = {}
    for record in records or []:
        table_index = record.get("source_table_index")
        if table_index is not None and record.get("record_kind") != "source_page_context":
            records_by_table[table_index] = records_by_table.get(table_index, 0) + 1

    status_counts = {}
    for table in table_inventory or []:
        table_index = table.get("source_table_index")
        section_type = table.get("section_type") or "unknown"
        structurally_recognized = bool(table.get("header_detected"))
        classified = section_type != "unknown"
        extracted_record_count = records_by_table.get(table_index, 0)
        matching_sections = sections_by_table.get(table_index, [])
        extracted_section_count = len(matching_sections)
        extracted_section_row_count = sum(
            len(section.get("rows") or []) for section in matching_sections
        )
        extracted_row_count = max(
            extracted_record_count, extracted_section_row_count
        )

        if not classified:
            extraction_status = (
                "unclassified_rows_extracted"
                if extracted_record_count or extracted_section_count
                else "not_structured_extracted"
            )
        elif section_type == "play_by_play":
            extraction_status = (
                "play_rows_extracted" if extracted_record_count
                else "recognized_no_play_rows_extracted"
            )
        elif extracted_section_count:
            extraction_status = "structured_section_extracted"
        else:
            extraction_status = "recognized_no_section_rows_extracted"

        table["structural_status"] = (
            "header_detected" if structurally_recognized
            else "header_not_detected"
        )
        table["classification_status"] = (
            "classified" if classified else "unclassified"
        )
        table["extraction_status"] = extraction_status
        table["extracted_record_count"] = extracted_record_count
        table["extracted_section_count"] = extracted_section_count
        table["extracted_row_count"] = extracted_row_count
        # Table rows are captured as source evidence here; canonical event and
        # field interpretation is a later stage and must not be implied.
        table["interpretation_status"] = "not_evaluated"
        table["recognized"] = classified
        status_counts[extraction_status] = status_counts.get(extraction_status, 0) + 1

    inventory = list(table_inventory or [])
    return {
        "tables_discovered": len(inventory),
        "tables_structurally_recognized": sum(
            1 for item in inventory if item.get("structural_status") == "header_detected"
        ),
        "tables_classified": sum(
            1 for item in inventory if item.get("classification_status") == "classified"
        ),
        "pbp_tables_identified": sum(
            1 for item in inventory if item.get("section_type") == "play_by_play"
        ),
        "tables_with_extracted_rows": sum(
            1 for item in inventory
            if item.get("extracted_row_count", 0)
        ),
        "tables_unclassified": sum(
            1 for item in inventory if item.get("classification_status") == "unclassified"
        ),
        "by_extraction_status": status_counts,
    }


def _website_pbp_extraction_source_counts(records):
    """Count play rows by their actual extraction path, not by provider guess."""
    counts = {
        "html_table": 0,
        "embedded_json": 0,
        "visible_text": 0,
        "other": 0,
    }
    for record in records or []:
        if record.get("record_kind") == "source_page_context":
            continue
        method = _clean(record.get("source_extraction_method")).casefold()
        if method == "network_json_endpoint":
            method = "embedded_json"
        if not method and record.get("source_json_locator"):
            method = "embedded_json"
        if not method and record.get("source_table_index") is not None:
            method = "html_table"
        if method in {"html_table", "embedded_json", "visible_text"}:
            counts[method] += 1
        else:
            counts["other"] += 1
    return counts


def _json_value_name(value):
    if isinstance(value, Mapping):
        for key in ("displayName", "fullName", "name", "playerName", "athleteName", "shortName"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return _clean(candidate)
    if isinstance(value, str):
        return _clean(value)
    return ""


def _classify_embedded_json_section(key, sample_rows=None):
    normalized = re.sub(r"[^a-z0-9]+", "", str(key or "").casefold())
    if normalized == "events":
        # Generic provider "events" collections often mix timeouts,
        # reviews, substitutions, and other timeline entries with plays.
        # Only call this PBP when the row shape carries both a description
        # and multiple situational fields used by the play extractor.
        play_context_keys = {
            "quarter", "period", "clock", "time", "down", "distance",
            "yardline", "yardline100", "fieldposition", "playnumber",
            "sequencenumber", "sequence", "playtype",
        }
        play_specific_keys = {
            "down", "distance", "yardline", "yardline100", "fieldposition",
            "playnumber", "sequencenumber", "sequence", "playtype",
        }
        # Some providers expose a generic "events" key as a count,
        # status object, or scalar rather than a collection of event rows.
        # Only inspect list-shaped samples; non-row payloads are not PBP.
        rows = sample_rows if isinstance(sample_rows, (list, tuple)) else []
        for row in rows[:100]:
            if not isinstance(row, Mapping):
                continue
            keys = {
                re.sub(r"[^a-z0-9]+", "", str(field).casefold())
                for field in row
            }
            has_description = bool(keys & {
                "description", "playtext", "playdescription", "shorttext", "text",
            })
            if (
                has_description
                and len(keys & play_context_keys) >= 2
                and bool(keys & play_specific_keys)
            ):
                return "play_by_play"
        return "game_events"
    if normalized in {
        "plays", "playbyplay", "playbyplays", "playevents",
        "gameplays", "pbp",
    }:
        return "play_by_play"
    if "drive" in normalized:
        return "drive_summary"
    if "scoring" in normalized or "scoreplay" in normalized:
        return "scoring_summary"
    if "teamstat" in normalized or normalized in {"teamstatistics", "boxscoreteam"}:
        return "team_statistics"
    if "playerstat" in normalized or normalized in {"playerstatistics", "athletestats"}:
        return "player_statistics"
    if "participat" in normalized or "lineup" in normalized:
        return "participation"
    if "roster" in normalized or normalized in {"players", "athletes"}:
        return "roster"
    if "gameinfo" in normalized or "metadata" in normalized:
        return "game_metadata"
    return "unknown"


def _extract_embedded_website_json(soup, source_url=None, cancel_callback=None):
    """Discover structured game data embedded in JSON script elements."""
    play_records = []
    sections = []
    inventory = []
    seen_events = set()
    seen_sections = set()
    decoder = json.JSONDecoder()
    action_pattern = re.compile(
        r"\b(?:rush|rushed|run|ran|pass|passed|incomplete|complete|"
        r"intercept|fumble|punt|punted|kickoff|field goal|return|"
        r"sack|scramble|kneel|spike|touchdown|penalty|no play)\b",
        re.I,
    )
    context_keys = {
        "quarter", "period", "clock", "time", "down", "distance",
        "yardline", "yardline100", "fieldposition", "playnumber",
        "sequencenumber", "sequence", "playtype",
    }

    for script_index, script in enumerate(soup.find_all("script")):
        _check_import_cancelled(cancel_callback)
        raw = script.string or script.get_text() or ""
        raw = str(raw).strip()
        if not raw or len(raw) > 8_000_000:
            continue
        script_type = _clean(script.get("type")).casefold()
        script_id = _clean(script.get("id"))
        is_json_script = (
            "json" in script_type
            or script_id in {"__NEXT_DATA__", "__NUXT_DATA__", "__INITIAL_STATE__"}
            or bool(re.search(
                r"(?:__INITIAL_STATE__|__NEXT_DATA__|gameData|playByPlay|play_by_play)\s*=",
                raw[:1200],
                re.I,
            ))
        )
        if not is_json_script:
            continue
        parsed = None
        parse_offset = None
        for match in re.finditer(r"[\[{]", raw):
            try:
                parsed, _end = decoder.raw_decode(raw[match.start():])
                parse_offset = match.start()
                break
            except (json.JSONDecodeError, TypeError):
                continue
        if parsed is None:
            inventory.append({
                "script_index": script_index,
                "script_id": script_id or None,
                "script_type": script_type or None,
                "status": "json_parse_failed",
                "source_url": source_url,
            })
            continue

        inventory.append({
            "script_index": script_index,
            "script_id": script_id or None,
            "script_type": script_type or None,
            "status": "json_parsed",
            "source_url": source_url,
            "payload_offset": parse_offset,
        })

        def walk(node, path=(), depth=0):
            _check_import_cancelled(cancel_callback)
            if depth > 14:
                return
            if isinstance(node, Mapping):
                normalized_keys = {
                    re.sub(r"[^a-z0-9]+", "", str(key).casefold()): key
                    for key in node
                }
                description = ""
                description_key = None
                for key in (
                    "description", "playText", "play_text", "text",
                    "playDescription", "shortText", "summary",
                ):
                    value = node.get(key)
                    if isinstance(value, str) and value.strip():
                        description = _clean(value)
                        description_key = key
                        break
                if (
                    description
                    and action_pattern.search(description)
                    and any(key in normalized_keys for key in context_keys)
                ):
                    source_sequence = next((
                        node.get(key) for key in (
                            "sourceSequence", "sequence", "sequenceNumber",
                            "playNumber", "playNo", "number",
                        ) if node.get(key) not in (None, "")
                    ), None)
                    quarter = next((
                        node.get(key) for key in ("quarter", "period", "periodNumber")
                        if node.get(key) not in (None, "")
                    ), None)
                    clock = next((
                        node.get(key) for key in ("clock", "gameClock", "time", "gameTime")
                        if node.get(key) not in (None, "")
                    ), None)
                    down = node.get("down")
                    distance = next((
                        node.get(key) for key in ("distance", "yardsToGo", "toGo")
                        if node.get(key) not in (None, "")
                    ), None)
                    yardline = next((
                        node.get(key) for key in (
                            "yardline", "yardLine", "fieldPosition",
                            "yardLineText", "spot",
                        ) if node.get(key) not in (None, "")
                    ), None)
                    yards = next((
                        node.get(key) for key in ("yardsGained", "yards_gained", "netYards", "gain")
                        if node.get(key) not in (None, "")
                    ), None)
                    possession = next((
                        node.get(key) for key in (
                            "possessionTeam", "possessionTeamName",
                            "offenseTeam", "offensiveTeam", "offense",
                        ) if node.get(key) not in (None, "")
                    ), None)
                    possession_name = _json_value_name(possession)
                    record = {
                        "record_kind": "event",
                        "description": description,
                        "source_sequence": str(source_sequence) if source_sequence is not None else None,
                        "quarter": quarter,
                        "clock": str(clock) if clock is not None else None,
                        "down": down,
                        "distance": distance,
                        "yardline": _json_value_name(yardline) or (str(yardline) if yardline is not None else None),
                        "yards_gained": yards,
                        "result": node.get("result") or node.get("outcome"),
                        "play_type": node.get("playType") or node.get("play_type"),
                        "possession_team_name": possession_name or None,
                        "source_event_id": next((
                            str(node.get(key)) for key in ("eventId", "playId", "id")
                            if node.get(key) not in (None, "")
                        ), None),
                        "source_url": source_url,
                        "source_extraction_method": "embedded_json",
                        "source_json_locator": {
                            "script_index": script_index,
                            "script_id": script_id or None,
                            "json_path": list(path),
                            "description_key": description_key,
                        },
                        "source_json_payload": dict(node),
                        "source_text": description,
                        "extraction_status": "extracted",
                    }
                    for target, aliases in {
                        "passer": ("passer", "passerName", "thrower"),
                        "receiver": ("receiver", "receiverName", "target", "targetName"),
                        "rusher": ("rusher", "rusherName", "ballCarrier", "runner"),
                        "kicker": ("kicker", "kickerName"),
                        "punter": ("punter", "punterName"),
                        "returner": ("returner", "returnerName"),
                        "tackler": ("tackler", "tacklerName"),
                        "interceptor": ("interceptor", "interceptorName"),
                    }.items():
                        player = next((
                            node.get(key) for key in aliases
                            if node.get(key) not in (None, "")
                        ), None)
                        name = _json_value_name(player)
                        if name:
                            record[target] = name
                    identity = (
                        record.get("source_event_id")
                        or (record.get("source_sequence"), description.casefold())
                    )
                    if identity not in seen_events:
                        seen_events.add(identity)
                        record["source_record_index"] = len(play_records) + 1
                        play_records.append(record)

                for key, value in node.items():
                    section_type = _classify_embedded_json_section(key, value)
                    if (
                        isinstance(value, list)
                        and value
                        and any(isinstance(item, Mapping) for item in value[:100])
                        and all(isinstance(item, Mapping) for item in value[:100])
                    ):
                        section_key = (script_index, tuple(path), str(key))
                        if section_key not in seen_sections:
                            seen_sections.add(section_key)
                            headers = list(dict.fromkeys(
                                str(field)
                                for item in value[:100]
                                for field in item.keys()
                            ))
                            classified = section_type != "unknown"
                            preview_rows = [
                                {
                                    "source_row_index": row_index,
                                    "values": [
                                        _json_value_name(item.get(header))
                                        or item.get(header)
                                        for header in headers
                                    ],
                                    "source_field_values": dict(item),
                                }
                                for row_index, item in enumerate(value, start=1)
                            ]
                            section_path = list(path) + [str(key)]
                            inventory.append({
                                "script_index": script_index,
                                "script_id": script_id or None,
                                "script_type": script_type or None,
                                "status": (
                                    "structured_section_classified"
                                    if classified else "structured_section_unclassified"
                                ),
                                "section_type": (
                                    section_type if classified else "unclassified_embedded_data"
                                ),
                                "source_key": str(key),
                                "source_json_path": section_path,
                                "row_count": len(value),
                                "column_count": len(headers),
                                "headers": headers[:80],
                                "sample_rows": [
                                    {
                                        "source_row_index": row["source_row_index"],
                                        "values": [
                                            str(item)[:180] if item is not None else None
                                            for item in row["values"][:16]
                                        ],
                                    }
                                    for row in preview_rows[:3]
                                ],
                                "source_url": source_url,
                            })
                            if section_type != "play_by_play":
                                sections.append({
                                    "section_type": (
                                        section_type if classified else "unclassified_embedded_data"
                                    ),
                                    "stat_group": (
                                        _classify_website_stat_group(str(key), "", headers)
                                        if classified else None
                                    ),
                                    "title": str(key),
                                    "source_json_script_index": script_index,
                                    "source_json_path": section_path,
                                    "headers": headers,
                                    "rows": preview_rows,
                                    "row_count": len(value),
                                    "extraction_status": "raw_section_extracted",
                                    "interpretation_status": (
                                        "unreconciled" if classified else "unclassified"
                                    ),
                                })
                    if isinstance(value, (Mapping, list)):
                        walk(value, path + (str(key),), depth + 1)
            elif isinstance(node, list):
                for index, item in enumerate(node[:50000]):
                    if isinstance(item, (Mapping, list)):
                        walk(item, path + (index,), depth + 1)

        walk(parsed, (script_id or f"script-{script_index}",))
    for item in inventory:
        if item.get("status") == "json_parsed":
            item["structured_sections_discovered"] = sum(
                1 for section in inventory
                if section.get("script_index") == item.get("script_index")
                and section.get("status", "").startswith("structured_section_")
            )
            item["unclassified_structured_sections"] = sum(
                1 for section in inventory
                if section.get("script_index") == item.get("script_index")
                and section.get("status") == "structured_section_unclassified"
            )
    return play_records, sections, inventory


def parse_website_html_with_report(html: str, cancel_callback=None, source_url: str | None = None) -> dict[str, Any]:
    """Extract structured PBP tables and report provider/page coverage honestly."""
    _check_import_cancelled(cancel_callback)
    soup = BeautifulSoup(html or "", "html.parser")
    records: list[dict[str, Any]] = []
    source_text = soup.get_text("\n", strip=True)
    provider = detect_website_provider(html or "", source_url)
    source_sections, table_inventory = _extract_website_source_sections(
        soup, cancel_callback=cancel_callback
    )
    json_records, json_sections, embedded_data_inventory = (
        _extract_embedded_website_json(
            soup, source_url=source_url, cancel_callback=cancel_callback
        )
    )
    source_sections.extend(json_sections)
    recognized_tables = [
        section["source_table_index"]
        for section in source_sections
        if section.get("source_table_index") is not None
    ]
    pbp_table_indices = []
    table_count = len(soup.find_all("table"))

    for table_index, table in enumerate(soup.find_all("table")):
        _check_import_cancelled(cancel_callback)
        rows = _website_table_rows(table)
        if len(rows) < 2:
            continue
        table_context = _table_context(table, table_index)
        context_section = _classify_website_table_section(
            [], table_context.get("source_table_heading") or "",
            table_context.get("source_table_caption") or "",
            table_context.get("source_table_id") or "",
            table_context.get("source_table_classes") or [],
        )
        if context_section in {
            "scoring_summary", "team_statistics", "player_statistics",
            "drive_summary", "participation", "roster",
        }:
            continue
        header_row, headers, header_index = _find_website_table_header(rows, table=table)
        if header_row is None:
            continue
        table_rows = [
            [_clean(cell.get_text(" ", strip=True)) for cell in row.find_all(["th", "td"], recursive=False)]
            for row in rows[header_index + 1:]
        ]
        source_field_evidence = _build_source_field_evidence(
            headers, table_rows, element_tag="table",
            element_classes=list(table.get("class") or [])[:12],
        )
        context = _table_context(table, table_index)
        table_quarter = _quarter_heading_number(" ".join((
            context.get("source_table_heading") or "",
            context.get("source_table_caption") or "",
            context.get("source_table_id") or "",
            " ".join(context.get("source_table_classes") or []),
        )))
        table_record_start = len(records)
        for row_index, row in enumerate(rows[header_index + 1:], start=1):
            _check_import_cancelled(cancel_callback)
            values = [
                _clean(cell.get_text(" ", strip=True))
                for cell in row.find_all(["th", "td"], recursive=False)
            ]
            if not values or not any(values):
                continue
            # Quarter labels may be headings inside a single table or a
            # separate heading for each quarter-specific table.
            row_quarter = _quarter_heading_number(" ".join(values))
            if row_quarter:
                table_quarter = row_quarter
            # Skip repeated header rows and obvious section labels.
            if values == headers or (
                len(values) == 1 and _header_key(values[0]) in {
                    "play", "play by play", "game start", "halftime",
                }
            ):
                continue
            record = _mapped_row(headers, values)
            if table_quarter and record.get("quarter") in (None, ""):
                record["quarter"] = table_quarter
            compound = next((
                value for header, value in zip(headers, values)
                if _HEADER_ALIASES.get(_header_key(header)) == "down_distance"
            ), None)
            if compound:
                for field, value in _parse_compound_down_distance(compound).items():
                    record.setdefault(field, value)
            record["source_sequence"] = record.get("source_sequence") or str(len(records) + 1)
            record["source_text"] = " | ".join(values)
            record["source_row_index"] = row_index
            record.setdefault("source_event_id", f"html-table-{table_index}-row-{row_index}")
            record["source_record_index"] = len(records) + 1
            record["record_kind"] = "event"
            record["source_extraction_method"] = "html_table"
            record["extraction_status"] = "extracted"
            record["source_provider_family"] = provider["provider_family"]
            record["source_provider_label"] = provider["provider_label"]
            record["source_provider_kind"] = provider["provider_kind"]
            record["source_provider_confidence"] = provider["confidence"]
            record.update(context)
            if len(records) == table_record_start:
                record["source_field_evidence"] = source_field_evidence
            records.append(record)
        if len(records) > table_record_start:
            recognized_tables.append(table_index)
            pbp_table_indices.append(table_index)

    records.extend(json_records)
    table_coverage = _finalize_website_table_inventory(
        table_inventory, records, source_sections
    )
    recognized_tables = sorted({
        item["source_table_index"] for item in table_inventory
        if item.get("classification_status") == "classified"
    })
    pbp_table_indices = sorted({
        item["source_table_index"] for item in table_inventory
        if item.get("section_type") == "play_by_play"
    })
    # Expose document-level non-play sections on the first extracted record
    # for callers of the report API as well as the list compatibility wrapper.
    if records and source_sections:
        records[0]["source_sections"] = source_sections
    if records and embedded_data_inventory:
        records[0]["source_embedded_data_inventory"] = embedded_data_inventory
    unclassified_table_indices = [
        item["source_table_index"] for item in table_inventory
        if item.get("section_type") == "unknown"
    ]
    if records:
        for record in records:
            record["source_document_text"] = source_text
            record["source_html"] = html or ""
            record["source_provider_family"] = provider["provider_family"]
            record["source_provider_label"] = provider["provider_label"]
            record["source_provider_kind"] = provider["provider_kind"]
            record["source_provider_confidence"] = provider["confidence"]
        nonempty_lines = len([line for line in source_text.splitlines() if line.strip()])
        return {
            "records": records,
            "source_text": source_text,
            "provider": provider,
            "table_count": table_count,
            "tables_discovered": table_count,
            "tables_recognized": len(set(recognized_tables)),
            "pbp_table_indices": pbp_table_indices,
            "pbp_tables_recognized": len(pbp_table_indices),
            "pbp_rows_extracted": sum(1 for record in records if record.get("record_kind") != "source_page_context"),
            "non_play_sections_extracted": len(source_sections),
            "unclassified_table_indices": unclassified_table_indices,
            "unclassified_table_count": len(unclassified_table_indices),
            "extraction_warnings": [],
            "source_url": source_url,
            "source_sections": source_sections,
            "table_inventory": table_inventory,
            "embedded_data_inventory": embedded_data_inventory,
            "embedded_json_play_rows_extracted": len(json_records),
            "pbp_extraction_sources": _website_pbp_extraction_source_counts(records),
            "table_coverage": table_coverage,
            "tables_structurally_recognized": table_coverage["tables_structurally_recognized"],
            "tables_classified": table_coverage["tables_classified"],
            "recognized_table_indices": recognized_tables,
            "unrecognized_table_count": max(0, table_count - len(recognized_tables)),
            "source_line_count": nonempty_lines,
            "covered_line_count": 0,
            "ignored_lines": [],
            "unclassified_record_count": 0,
            "coverage_complete": False,
            "record_coverage_complete": True,
            "page_section_identified": False,
            "page_section_boundary_status": "not_applicable_structured_table_extraction",
            "page_section_coverage_complete": False,
            "source_retained": True,
            "extraction_mode": f"html_tables_{provider['provider_family']}",
        }

    if not source_text.strip() and not source_sections:
        raise ValueError("The supplied webpage contains no readable text or structured game data.")

    if source_sections:
        # Many SIDEARM pages publish statistics in semantic HTML tables but
        # render chronological PBP in separate div/list content. Parse that
        # explicitly marked section independently so the presence of stat
        # tables cannot suppress the actual plays or turn stat rows into plays.
        source_lines = source_text.splitlines()
        heading_matches = [
            match for match in re.finditer(
                r"(?im)^\s*(?:play[- ]by[- ]play)\s*$", source_text
            )
        ]
        pbp_report = None
        pbp_text = ""
        if heading_matches:
            pbp_text = source_text[heading_matches[-1].end():].strip()
        else:
            # Some SIDEARM templates expose the PBP tab in a combined
            # navigation line rather than a standalone heading. Locate the
            # chronological sequence without parsing scoring/stat tables.
            play_line_indexes = [
                index for index, line in enumerate(source_lines)
                if re.search(r"\b[1-4](?:st|nd|rd|th)\s*(?:and|&)\s*\d{1,2}\b", line, re.I)
                and re.search(
                    r"\b(?:rush|pass|punt|kickoff|field goal|sack|penalty|timeout|intercept|fumble)\b",
                    " ".join(source_lines[index:index + 4]), re.I,
                )
            ]
            if len(play_line_indexes) >= 2:
                pbp_text = "\n".join(source_lines[max(0, play_line_indexes[0] - 4):]).strip()

        if pbp_text:
            candidate_report = parse_clipboard_text_with_report(
                pbp_text, cancel_callback=cancel_callback
            )
            candidates = []
            for record in candidate_report.get("records") or []:
                if record.get("record_kind") == "source_page_context":
                    continue
                normalized = normalize_event(record)
                description = _clean(record.get("description"))
                has_down_distance = (
                    record.get("down") not in (None, "")
                    and record.get("distance") not in (None, "")
                )
                has_action = bool(re.search(
                    r"\b(?:rush|rushed|run|ran|pass|passed|punt|punted|kickoff|"
                    r"field goal|return|returned|sack|scramble|kneel|spike|"
                    r"intercept|interception|fumble|recovered|penalty|timeout|"
                    r"touchdown|no play|quarter|half|end of game)\b",
                    description, re.I,
                ))
                has_time = bool(re.search(
                    r"(?:\(\d{1,2}:\d{2}\)|\b\d{1,2}:\d{2}\b)",
                    description,
                ))
                scoring_summary_row = bool(re.match(
                    r"^\s*(?:1st|2nd|3rd|4th)\s+\d{1,2}:\d{2}\s+[A-Z]{2,5}\s*[-–]",
                    description, re.I,
                ))
                timeline_type = normalized.event_type in {
                    EVENT_ADMIN, EVENT_TIMEOUT, EVENT_REPLAY, EVENT_QUARTER_BREAK,
                    EVENT_NO_PLAY, EVENT_PENALTY_ONLY,
                }
                if (
                    has_down_distance
                    or timeline_type
                    or (has_action and has_time and not scoring_summary_row)
                ):
                    record["source_extraction_method"] = "visible_text"
                    candidates.append(record)
            if candidates:
                pbp_report = dict(candidate_report)
                pbp_report["records"] = candidates

        if pbp_report is not None:
            report = pbp_report
            report["extraction_mode"] = (
                "html_visible_pbp_with_structured_sections"
                if heading_matches
                else "html_visible_pbp_sequence_fallback"
            )
            report["source_sections"] = source_sections
            report["table_inventory"] = table_inventory
            report["non_play_sections_extracted"] = len(source_sections)
            # A heading proves that a section start was found, not that its
            # end boundary or all of its contents were captured. The current
            # visible-text fallback parses through the remaining page text, so
            # completeness must remain false until a real end boundary is
            # identified and enforced.
            report["page_section_identified"] = bool(heading_matches)
            report["page_section_boundary_status"] = (
                "start_heading_identified_end_unbounded"
                if heading_matches else "sequence_start_inferred_end_unbounded"
            )
            report["page_section_coverage_complete"] = False
        else:
            # Statistical-only pages remain useful input; do not manufacture
            # chronological plays from scoring or box-score table rows.
            records = [{
                "description": "Structured website sections extracted; no chronological play-by-play section was recognized.",
                "source_text": source_text,
                "source_sequence": "1",
                "event_type": EVENT_UNKNOWN,
                "record_kind": "source_page_context",
                "extraction_status": "statistical_sections_only",
            }]
            report = {
                "records": records,
                "source_line_count": len([line for line in source_lines if line.strip()]),
                "covered_line_count": 0,
                "ignored_lines": [],
                "unclassified_record_count": 1,
                "coverage_complete": False,
                "record_coverage_complete": False,
                "page_section_identified": False,
                "page_section_boundary_status": "not_identified",
                "page_section_coverage_complete": False,
                "source_retained": True,
                "extraction_mode": "html_statistical_sections_without_pbp",
            }
    else:
        report = parse_clipboard_text_with_report(source_text, cancel_callback=cancel_callback)
        for record in report.get("records") or []:
            if record.get("record_kind") != "source_page_context":
                record["source_extraction_method"] = "visible_text"
    report["source_text"] = source_text
    report["provider"] = provider
    report["source_url"] = source_url
    report["table_count"] = table_count
    report["tables_discovered"] = table_count
    report["tables_recognized"] = len(set(recognized_tables))
    report["pbp_table_indices"] = pbp_table_indices
    report["pbp_tables_recognized"] = len(pbp_table_indices)
    report["pbp_rows_extracted"] = sum(
        1 for record in report.get("records") or []
        if record.get("record_kind") != "source_page_context"
    )
    report["non_play_sections_extracted"] = len(source_sections)
    report["unclassified_table_indices"] = unclassified_table_indices
    report["unclassified_table_count"] = len(unclassified_table_indices)
    report["extraction_warnings"] = []
    report["source_sections"] = source_sections
    report["table_inventory"] = table_inventory
    report["embedded_data_inventory"] = embedded_data_inventory
    if report.get("records") and embedded_data_inventory:
        report["records"][0]["source_embedded_data_inventory"] = embedded_data_inventory
    report["embedded_json_play_rows_extracted"] = len(json_records)
    table_coverage = _finalize_website_table_inventory(
        table_inventory, report.get("records") or [], source_sections
    )
    recognized_tables = sorted({
        item["source_table_index"] for item in table_inventory
        if item.get("classification_status") == "classified"
    })
    pbp_table_indices = sorted({
        item["source_table_index"] for item in table_inventory
        if item.get("section_type") == "play_by_play"
    })
    report["pbp_extraction_sources"] = _website_pbp_extraction_source_counts(
        report.get("records") or []
    )
    report["table_coverage"] = table_coverage
    report["tables_structurally_recognized"] = table_coverage["tables_structurally_recognized"]
    report["tables_classified"] = table_coverage["tables_classified"]
    report["recognized_table_indices"] = list(recognized_tables)
    report["unrecognized_table_count"] = max(
        0, table_count - len(recognized_tables)
    )
    report["record_coverage_complete"] = False
    report["coverage_complete"] = False
    report["page_section_identified"] = bool(
        report.get("page_section_identified", False)
    )
    report["page_section_boundary_status"] = (
        report.get("page_section_boundary_status") or "not_reported"
    )
    # Keep this false unless the parser has both identified and enforced a
    # concrete section end boundary. A heading alone is not completeness.
    report["page_section_coverage_complete"] = bool(
        report.get("page_section_coverage_complete", False)
        and report.get("page_section_identified", False)
        and report.get("page_section_boundary_status") == "bounded"
    )
    if not source_sections:
        report["extraction_mode"] = "html_visible_text_unclassified"
    for record in report["records"]:
        record["source_document_text"] = source_text
        record["source_html"] = html or ""
        record["source_provider_family"] = provider["provider_family"]
        record["source_provider_label"] = provider["provider_label"]
        record["source_provider_kind"] = provider["provider_kind"]
        record["source_provider_confidence"] = provider["confidence"]
    return report


def parse_website_html(html: str, cancel_callback=None, source_url: str | None = None) -> list[dict[str, Any]]:
    """Backward-compatible list API backed by the auditable HTML parser."""
    report = parse_website_html_with_report(html, cancel_callback=cancel_callback, source_url=source_url)
    return _compact_repeated_source_payloads(_attach_source_coverage(
        report["records"], report, extraction_mode=report.get("extraction_mode", "website_html")
    ))


def _classify_pdf_page_section(page_text: str) -> tuple[str, str | None]:
    """Identify a PDF page's primary game-book section without guessing plays."""
    # Preserve line boundaries: PDF section headings and PBP rows are often
    # identified by their position at the start of a line.
    text = str(page_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lower = text.casefold()
    if re.search(r"(?m)^\s*(?:play[- ]by[- ]play(?:\s+report)?|game play by play)\s*$", lower):
        return "play_by_play", None
    if re.search(r"(?m)^\s*(?:scoring summary|scoring plays|score by quarter)\s*$", lower):
        return "scoring_summary", "scoring"
    if re.search(r"(?m)^\s*(?:team statistics|team stats)\s*$", lower):
        return "team_statistics", None
    if re.search(
        r"team statistics report|total offense plays|penalties:?\s*number[- ]yards|"
        r"third[- ]down conversions|fourth[- ]down conversions",
        lower,
    ):
        return "team_statistics", None
    if re.search(r"(?m)^\s*(?:drive chart|all drives|drive summary)\s*$", lower):
        return "drive_summary", None
    # Some game books use a multi-row drive-chart header rather than a
    # standalone section title. Require several structural labels so a
    # chronological play description mentioning a drive is not misclassified.
    drive_header_markers = (
        r"\bdrive\s+started\b",
        r"\bdrive\s+ended\b",
        r"\bconsumed\b",
        r"\bobtained\b",
        r"\bhow\s+lost\b",
    )
    if sum(bool(re.search(pattern, lower)) for pattern in drive_header_markers) >= 3:
        return "drive_summary", None
    if re.search(r"(?m)^\s*(?:participation(?:\s+report)?|players who participated)\s*$", lower):
        return "participation", None
    if re.search(r"(?m)^\s*(?:roster|team roster)\s*$", lower):
        return "roster", None
    # Detect chronological down-and-distance rows before broad statistical
    # vocabulary. A game-book PBP page may also contain a running header/footer
    # mentioning rushing or passing statistics; that must not mask the plays.
    # Clemson-style game books use compact rows such as "1-10 CLE37 (01:47)".
    if re.search(
        r"(?m)^\s*(?:[1-4]\s*[-–]\s*\d{1,2}\s+[A-Z]{2,5}\d{1,2}\b"
        r"|[1-4](?:st|nd|rd|th)\s+(?:and|&)\s+\d{1,2}\b)",
        text, re.I,
    ):
        return "play_by_play", None
    stat_group = _classify_website_stat_group(text)
    if stat_group:
        return "player_statistics", stat_group
    if re.search(r"(?m)^\s*(?:Q[1-4]|[1-4](?:st|nd|rd|th) quarter)\b", text, re.I):
        if re.search(r"\b(?:rush|pass|punt|kickoff|sack|incomplete|touchdown)\b", lower):
            return "play_by_play", None
    return "unknown", None


def _drop_empty_pdf_table_columns(rows):
    """Remove grid-artifact columns that contain no source text in any row."""
    column_count = max((len(row) for row in rows), default=0)
    retained_columns = [
        index for index in range(column_count)
        if any(index < len(row) and row[index] for row in rows)
    ]
    if len(retained_columns) == column_count:
        return rows
    return [
        [row[index] if index < len(row) else "" for index in retained_columns]
        for row in rows
    ]


def _build_pdf_table_inventory(page, page_text, page_number, cancel_callback=None):
    """Inventory every discoverable PDF table, including unclassified tables."""
    inventory = []
    try:
        finder = page.find_tables()
        tables = list(getattr(finder, "tables", []) or [])
    except Exception:
        tables = []
    try:
        blocks = page.get_text("blocks") or []
    except Exception:
        blocks = []
    for local_index, table in enumerate(tables):
        _check_import_cancelled(cancel_callback)
        try:
            extracted = table.extract() or []
        except Exception:
            extracted = []
        rows = [[_clean(value) for value in (row or [])] for row in extracted]
        rows = [row for row in rows if row and any(row)]
        rows = _drop_empty_pdf_table_columns(rows)
        header_index, best_score = None, 0
        for row_index, candidate in enumerate(rows[:6]):
            keys = {_header_key(value) for value in candidate}
            score = len(keys & {
                "player", "player name", "name", "athlete", "team", "quarter",
                "time", "score", "att", "yds", "yards", "tackles", "solo",
                "ast", "gain", "loss", "net", "result", "drive", "plays",
                "no", "down", "distance", "play", "description", "venue",
                "date", "attendance", "weather",
            })
            if score > best_score and len(candidate) >= 2:
                best_score, header_index = score, row_index
        # Unknown tables still need a usable structural preview. If no
        # football/statistics header vocabulary is detected, preserve the
        # first row as a provisional header rather than burying it in samples.
        if header_index is None and rows and len(rows[0]) >= 2:
            header_index = 0
        headers = rows[header_index] if header_index is not None else []
        values_rows = rows[header_index + 1:] if header_index is not None else rows
        bbox = getattr(table, "bbox", None)
        heading_parts = []
        if bbox and len(bbox) >= 2:
            table_top = float(bbox[1])
            for block in blocks:
                if len(block) >= 5 and float(block[3]) <= table_top + 2 and table_top - float(block[3]) <= 90:
                    value = _clean(block[4])
                    if value:
                        heading_parts.append(value)
        heading = " ".join(heading_parts[-3:])[-500:]
        section_type = _classify_website_table_section(headers, heading)
        table_index = page_number * 1000 + local_index
        inventory.append({
            "source_table_index": table_index,
            "source_page": page_number,
            "source_table_heading": heading or None,
            "section_type": section_type,
            "row_count": len(values_rows),
            "column_count": max((len(row) for row in values_rows), default=len(headers)),
            "nonempty_cell_count": sum(bool(value) for row in values_rows for value in row),
            "header_detected": header_index is not None,
            "unclassified_headers": list(headers[:16]) if section_type == "unknown" else [],
            "unclassified_sample_rows": (
                [[str(value)[:120] for value in row[:10]] for row in values_rows[:3]]
                if section_type == "unknown" else []
            ),
            "source_locator": {"kind": "pdf_table", "page": page_number,
                               "table_index": table_index, "bbox": list(bbox) if bbox else None},
        })
    return inventory


def _extract_pdf_source_sections(page, page_text, page_number, table_index_start=0, cancel_callback=None):
    """Extract identifiable PDF game-book tables as structured source sections.

    PyMuPDF's table finder is preferred because it retains cell boundaries.
    Text-only pages remain archived as page context; they are never guessed
    into player/stat rows when the column structure cannot be established.
    """
    sections = []
    try:
        finder = page.find_tables()
        tables = list(getattr(finder, "tables", []) or [])
    except Exception:
        tables = []

    try:
        blocks = page.get_text("blocks") or []
    except Exception:
        blocks = []

    for local_index, table in enumerate(tables):
        _check_import_cancelled(cancel_callback)
        try:
            extracted = table.extract() or []
        except Exception:
            continue
        normalized = [
            [_clean(value) for value in (row or [])]
            for row in extracted
        ]
        normalized = [row for row in normalized if row and any(value for value in row)]
        normalized = _drop_empty_pdf_table_columns(normalized)
        if len(normalized) < 2:
            continue

        bbox = getattr(table, "bbox", None)
        heading_parts = []
        if bbox and len(bbox) >= 2:
            table_top = float(bbox[1])
            for block in blocks:
                if len(block) >= 5 and float(block[3]) <= table_top + 2:
                    if table_top - float(block[3]) <= 90:
                        block_text = _clean(block[4])
                        if block_text:
                            heading_parts.append(block_text)
        heading = " ".join(heading_parts[-3:])[-500:]

        header_index = None
        best_score = 0
        for row_index, candidate in enumerate(normalized[:5]):
            keys = {_header_key(value) for value in candidate}
            score = sum(bool(key) for key in keys & {
                "player", "player name", "name", "athlete", "team",
                "quarter", "time", "score", "att", "yds", "yards",
                "tackles", "solo", "ast", "gain", "loss", "net",
                "result", "drive", "plays", "no",
            })
            if score > best_score and len(candidate) >= 2:
                best_score = score
                header_index = row_index
        if header_index is None or best_score < 2:
            # A detected PDF table is still source evidence even when its
            # columns are not recognizable. Preserve every cell in a neutral
            # column layout instead of silently dropping the table.
            source_table_index = table_index_start + local_index
            raw_width = max((len(row) for row in normalized), default=0)
            raw_headers = [f"Column {index + 1}" for index in range(raw_width)]
            sections.append({
                "section_type": "unknown",
                "stat_group": None,
                "source_page": page_number,
                "source_table_index": source_table_index,
                "source_table_heading": heading or None,
                "source_table_caption": None,
                "headers": raw_headers,
                "rows": [
                    {
                        "source_row_index": row_index,
                        "values": [
                            row[column] if column < len(row) else ""
                            for column in range(raw_width)
                        ],
                    }
                    for row_index, row in enumerate(normalized, start=1)
                ],
                "source_locator": {
                    "kind": "pdf_table", "page": page_number,
                    "table_index": source_table_index,
                    "bbox": list(bbox) if bbox else None,
                },
                "extraction_status": "pdf_table_extracted_unclassified",
                "interpretation_status": "not_interpreted",
            })
            continue

        raw_headers = normalized[header_index]
        raw_values_rows = normalized[header_index + 1:]
        if not raw_values_rows:
            continue

        # PDF table detection can create spacer columns between real columns
        # when text is positioned near grid boundaries. Keep named columns
        # aligned with the shared website contract, but never discard data
        # found under an empty header: retain those cells as explicit
        # unresolved source evidence on each row.
        named_column_indexes = [
            index for index, value in enumerate(raw_headers) if _clean(value)
        ]
        if len(named_column_indexes) < 2:
            continue
        headers = [raw_headers[index] for index in named_column_indexes]
        unmapped_column_indexes = [
            index for index, value in enumerate(raw_headers) if not _clean(value)
        ]
        values_rows = [
            [row[index] if index < len(row) else "" for index in named_column_indexes]
            for row in raw_values_rows
        ]
        unmapped_cells_by_row = [
            [
                {"source_column_index": index,
                 "source_value": row[index][:500]}
                for index in unmapped_column_indexes
                if index < len(row) and row[index]
            ]
            for row in raw_values_rows
        ]
        stat_group = (
            _classify_website_stat_group(heading, "", headers)
            or _classify_website_stat_group(page_text[:500], "", headers)
        )
        section_type = _classify_website_table_section(headers, heading, "", "", [])
        if section_type in {"unknown", "play_by_play"}:
            section_type = _classify_website_table_section(
                headers, page_text[:500], "", "", []
            )
        if section_type == "player_statistics" and not stat_group:
            stat_group = _infer_website_stat_group_from_headers(
                headers, section_type
            )
        # Clemson-style player tables use the section label in the first
        # header cell (for example "RUSHING No. Gain Loss Net ...") rather
        # than a literal "Player" column. The first data column is the name.
        if section_type in {"unknown", "play_by_play"} and stat_group:
            section_type = "player_statistics"
        if section_type == "player_statistics" and stat_group:
            if not any(_header_key(value) in {
                "player", "player name", "name", "athlete",
            } for value in headers):
                first_key = _header_key(headers[0]) if headers else ""
                if first_key in {"", stat_group, "full game", "individual statistics"} or first_key.startswith(stat_group + " "):
                    headers[0] = "Player"
        # Preserve classified-but-unmapped table content as an unknown source
        # section. PBP tables are represented by chronological event records.
        if section_type == "play_by_play":
            continue

        source_table_index = table_index_start + local_index
        sections.append({
            "section_type": section_type,
            "stat_group": stat_group,
            "source_page": page_number,
            "source_table_index": source_table_index,
            "source_table_heading": heading or None,
            "source_table_caption": None,
            "headers": headers,
            "rows": [
                {
                    "source_row_index": row_index,
                    "values": values,
                    "source_field_values": {
                        _clean(headers[column])[:150]: value[:500]
                        for column, value in enumerate(values)
                        if column < len(headers) and _clean(headers[column]) and value
                    },
                    "source_unmapped_cells": unmapped_cells_by_row[row_index - 1],
                }
                for row_index, values in enumerate(values_rows, start=1)
            ],
            "source_locator": {
                "kind": "pdf_table", "page": page_number,
                "table_index": source_table_index,
                "bbox": list(bbox) if bbox else None,
            },
            "extraction_status": "pdf_table_extracted",
            "interpretation_status": "unreconciled",
        })
    return sections


def _extract_pdf_text_layout_sections(page, page_text, page_number, table_index_start=0, cancel_callback=None):
    """Conservative fallback for unruled PDF tables using word coordinates."""
    try:
        words = page.get_text("words") or []
    except Exception:
        return []
    positioned = []
    for word in words:
        if len(word) < 5:
            continue
        try:
            x0, y0, x1, y1 = map(float, word[:4])
        except (TypeError, ValueError):
            continue
        token = _clean(word[4])
        if not token:
            continue
        positioned.append((y0, x0, x1, token))
    positioned.sort(key=lambda item: (item[0], item[1]))

    lines = []
    for y0, x0, x1, token in positioned:
        target = next(
            (line for line in reversed(lines) if abs(line["y"] - y0) <= 3.0),
            None,
        )
        if target is None:
            target = {"y": y0, "words": []}
            lines.append(target)
        target["words"].append((x0, x1, token))
    for line in lines:
        line["words"].sort(key=lambda item: item[0])
        line["text"] = " ".join(item[2] for item in line["words"])

    sections = []
    known_headers = {
        "player", "name", "no", "number", "att", "car", "rush",
        "yds", "yards", "td", "cmp", "comp", "int", "solo", "ast",
        "tot", "tkl", "sacks", "gain", "loss", "net", "punts",
        "team", "first", "downs", "penalties", "plays", "result",
    }
    for header_line_index, line in enumerate(lines):
        _check_import_cancelled(cancel_callback)
        tokens = line["words"]
        normalized_tokens = [_header_key(token[2]) for token in tokens]
        signal_count = sum(token in known_headers for token in normalized_tokens)
        if len(tokens) < 2 or signal_count < 2:
            continue

        header_groups = []
        for token in tokens:
            if not header_groups or token[0] - header_groups[-1][-1][1] > 14:
                header_groups.append([token])
            else:
                header_groups[-1].append(token)
        headers = [" ".join(item[2] for item in group) for group in header_groups]
        if len(headers) < 2:
            continue
        header_x = [group[0][0] for group in header_groups]
        preceding = [
            item["text"] for item in lines[max(0, header_line_index - 4):header_line_index]
            if item["text"]
        ]
        heading = " ".join(preceding[-3:])
        context = heading or page_text[:400]
        stat_group = (
            _classify_website_stat_group(heading, "", headers)
            or _classify_website_stat_group(page_text[:500], "", headers)
        )
        section_type = _classify_website_table_section(headers, context, "", "", [])
        if section_type in {"unknown", "play_by_play"}:
            section_type = _classify_website_table_section(
                headers, page_text[:500], "", "", []
            )
        if section_type == "player_statistics" and not stat_group:
            stat_group = _infer_website_stat_group_from_headers(
                headers, section_type
            )
        if section_type in {"unknown", "play_by_play"} and stat_group:
            section_type = "player_statistics"
        if section_type == "player_statistics" and stat_group:
            if not any(_header_key(value) in {
                "player", "player name", "name", "athlete",
            } for value in headers):
                first_key = _header_key(headers[0]) if headers else ""
                if first_key in {"", stat_group, "full game", "individual statistics"}:
                    headers[0] = "Player"
        # If a layout-based PDF table is discoverable but cannot be
        # classified, retain its cells as unresolved source evidence.
        if section_type == "play_by_play":
            continue

        values_rows = []
        for data_line in lines[header_line_index + 1:]:
            if data_line["y"] - line["y"] > 260:
                break
            row_values = [[] for _header in headers]
            for x0, _x1, token in data_line["words"]:
                column = min(
                    range(len(header_x)),
                    key=lambda index: abs(x0 - header_x[index]),
                )
                row_values[column].append(token)
            values = [" ".join(value) for value in row_values]
            if sum(bool(value) for value in values) < 2:
                if values_rows:
                    break
                continue
            if sum(_header_key(value) in known_headers for value in values) >= 2:
                break
            values_rows.append(values)
        if not values_rows:
            continue

        sections.append({
            "section_type": section_type,
            "stat_group": stat_group,
            "source_page": page_number,
            "source_table_index": table_index_start + len(sections),
            "source_table_heading": heading or None,
            "source_table_caption": None,
            "headers": headers,
            "rows": [
                {"source_row_index": row_index, "values": values}
                for row_index, values in enumerate(values_rows, start=1)
            ],
            "source_locator": {
                "kind": "pdf_text_layout", "page": page_number,
                "header_y": line["y"],
            },
            "extraction_status": "pdf_text_layout_extracted",
            "interpretation_status": "unreconciled",
        })
    return sections


def _extract_pdf_team_statistics_layout(page, page_number, table_index_start=0, cancel_callback=None):
    """Extract two-team transposed team-stat tables from positioned PDF text."""
    try:
        words = page.get_text("words") or []
    except Exception:
        return None
    positioned = []
    for word in words:
        if len(word) < 5:
            continue
        try:
            x0, y0, x1 = float(word[0]), float(word[1]), float(word[2])
        except (TypeError, ValueError):
            continue
        positioned.append((y0, x0, x1, _clean(word[4])))
    positioned.sort(key=lambda item: (item[0], item[1]))

    lines = []
    for y0, x0, x1, token in positioned:
        line = next(
            (item for item in reversed(lines) if abs(item["y"] - y0) <= 3.0),
            None,
        )
        if line is None:
            line = {"y": y0, "words": []}
            lines.append(line)
        line["words"].append((x0, x1, token))
    for line in lines:
        line["words"].sort(key=lambda item: item[0])
        line["text"] = " ".join(item[2] for item in line["words"])

    header_index = next((
        index for index, line in enumerate(lines)
        if "full" in [_header_key(item[2]) for item in line["words"]]
        and "game" in [_header_key(item[2]) for item in line["words"]]
        and len([item for item in line["words"] if item[0] > 350]) >= 2
    ), None)
    if header_index is None:
        return None

    header_words = lines[header_index]["words"]
    team_words = [item for item in header_words if item[0] > 350]
    if len(team_words) < 2:
        return None
    team_words = team_words[-2:]
    team_labels = [item[2] for item in team_words]
    team_x = [item[0] for item in team_words]
    if not all(re.fullmatch(r"[A-Za-z0-9]{2,8}", label) for label in team_labels):
        return None

    rows = []
    for line in lines[header_index + 1:]:
        _check_import_cancelled(cancel_callback)
        if line["y"] - lines[header_index]["y"] > 1100:
            break
        values = [[], [], []]
        for x0, _x1, token in line["words"]:
            column = min(
                range(3),
                key=lambda index: abs(x0 - ([50.0, team_x[0], team_x[1]][index])),
            )
            values[column].append(token)
        values = [" ".join(value) for value in values]
        if values[0] and values[1] and values[2]:
            rows.append({
                "source_row_index": len(rows) + 1,
                "values": values,
            })
    if not rows:
        return None

    return {
        "section_type": "team_statistics",
        "stat_group": None,
        "source_page": page_number,
        "source_table_index": table_index_start + 900,
        "source_table_heading": "Team Statistics",
        "source_table_caption": None,
        "headers": ["Statistic", *team_labels],
        "rows": rows,
        "source_locator": {
            "kind": "pdf_text_layout",
            "page": page_number,
            "header_y": lines[header_index]["y"],
        },
        "extraction_status": "pdf_text_layout_extracted",
        "interpretation_status": "unreconciled",
    }



def _extract_pdf_page_text(page, fitz, page_number):
    """Extract selectable text and OCR image-backed pages with sparse text.

    OCR is attempted on image-only pages and on image-backed pages whose text
    layer is unusually sparse. When both layers exist, only OCR lines not
    already represented in selectable text are appended as supplemental
    evidence; original selectable text is never replaced.
    """
    diagnostic = {
        "page_number": page_number,
        "selectable_text_status": "unavailable",
        "selectable_character_count": 0,
        "selectable_word_count": 0,
        "image_count": 0,
        "ocr_attempted": False,
        "ocr_status": "not_needed",
        "ocr_character_count": 0,
        "ocr_added_line_count": 0,
        "error": None,
    }
    try:
        text = page.get_text("text") or ""
        diagnostic["selectable_text_status"] = "present" if _clean(text) else "empty"
    except Exception as error:
        text = ""
        diagnostic["selectable_text_status"] = "failed"
        diagnostic["error"] = f"selectable_text:{type(error).__name__}: {error}"
    diagnostic["selectable_character_count"] = len(_clean(text))
    diagnostic["selectable_word_count"] = len(_clean(text).split())
    try:
        diagnostic["image_count"] = len(page.get_images(full=True) or [])
    except Exception:
        diagnostic["image_count"] = 0

    needs_ocr = (
        not _clean(text)
        or (
            diagnostic["image_count"] > 0
            and diagnostic["selectable_word_count"] < 35
        )
    )
    mode = "pdf_text"
    if not needs_ocr:
        return text, mode, diagnostic

    diagnostic["ocr_attempted"] = True
    try:
        import io
        import pytesseract
        from PIL import Image
    except ImportError as error:
        diagnostic["ocr_status"] = "dependency_missing"
        diagnostic["error"] = f"{type(error).__name__}: {error}"
        return text, mode, diagnostic

    try:
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        image = Image.open(io.BytesIO(pixmap.tobytes("png")))
        ocr_text = pytesseract.image_to_string(image) or ""
        diagnostic["ocr_character_count"] = len(_clean(ocr_text))
        if not _clean(ocr_text):
            diagnostic["ocr_status"] = "completed_no_text"
            return text, mode, diagnostic
        diagnostic["ocr_status"] = "succeeded"
        if not _clean(text):
            mode = "pdf_ocr"
            return ocr_text, mode, diagnostic

        existing_lines = {
            re.sub(r"\s+", " ", line).strip().casefold()
            for line in text.splitlines() if _clean(line)
        }
        supplemental_lines = []
        for line in ocr_text.splitlines():
            normalized = re.sub(r"\s+", " ", line).strip().casefold()
            if normalized and normalized not in existing_lines:
                supplemental_lines.append(line)
                existing_lines.add(normalized)
        diagnostic["ocr_added_line_count"] = len(supplemental_lines)
        if supplemental_lines:
            mode = "pdf_text_ocr_supplement"
            text = text.rstrip() + "\n" + "\n".join(supplemental_lines)
        return text, mode, diagnostic
    except Exception as error:
        diagnostic["ocr_status"] = "failed"
        diagnostic["error"] = f"{type(error).__name__}: {error}"
        return text, mode, diagnostic


def parse_pdf_file(path: str | Path, cancel_callback=None) -> list[dict[str, Any]]:
    """Extract every PDF page; use OCR when selectable text is unavailable."""
    try:
        import fitz
    except ImportError as error:
        raise RuntimeError(
            "PDF import requires PyMuPDF. Install the project's PDF dependencies."
        ) from error

    _check_import_cancelled(cancel_callback)
    pdf_path = Path(path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    document = fitz.open(pdf_path)
    try:
        document_page_count = len(document)
    except TypeError:
        document_page_count = sum(1 for _page in document)
    records: list[dict[str, Any]] = []
    page_texts: list[tuple[int, str]] = []
    pages_with_play_rows: list[int] = []
    unreadable_pages: list[int] = []
    page_extraction_diagnostics: list[dict[str, Any]] = []
    pdf_source_sections: list[dict[str, Any]] = []
    pdf_table_inventory: list[dict[str, Any]] = []
    try:
        for page_number, page in enumerate(document, start=1):
            _check_import_cancelled(cancel_callback)
            page_text, page_extraction_mode, page_diagnostic = _extract_pdf_page_text(
                page, fitz, page_number
            )
            page_extraction_diagnostics.append(page_diagnostic)

            if not _clean(page_text):
                unreadable_pages.append(page_number)
                continue

            page_texts.append((page_number, page_text))
            extracted_sections = _extract_pdf_source_sections(
                page, page_text, page_number,
                table_index_start=page_number * 1000,
                cancel_callback=cancel_callback,
            )
            pdf_table_inventory.extend(_build_pdf_table_inventory(
                page, page_text, page_number, cancel_callback=cancel_callback
            ))
            layout_sections = _extract_pdf_text_layout_sections(
                page, page_text, page_number,
                table_index_start=page_number * 1000,
                cancel_callback=cancel_callback,
            )
            known_section_keys = {
                (item.get("section_type"), item.get("stat_group"),
                 tuple(item.get("headers") or []))
                for item in extracted_sections
            }
            extracted_sections.extend(
                item for item in layout_sections
                if (item.get("section_type"), item.get("stat_group"),
                    tuple(item.get("headers") or [])) not in known_section_keys
            )
            team_statistics_section = _extract_pdf_team_statistics_layout(
                page, page_number,
                table_index_start=page_number * 1000,
                cancel_callback=cancel_callback,
            )
            if team_statistics_section and not any(
                item.get("section_type") == "team_statistics"
                for item in extracted_sections
            ):
                extracted_sections.append(team_statistics_section)
            pdf_source_sections.extend(extracted_sections)
            page_section_type, page_stat_group = _classify_pdf_page_section(page_text)
            if page_section_type not in {"unknown", "play_by_play"}:
                # A box-score/statistics page is source evidence, not a stream
                # of individual plays. Keep it as one typed page context.
                page_records = [{
                    "description": f"PDF {page_section_type.replace('_', ' ')} section on page {page_number}.",
                    "source_text": page_text,
                    "source_sequence": str(len(records) + 1),
                    "event_type": EVENT_UNKNOWN,
                    "record_kind": "source_page_context",
                    "extraction_status": "typed_statistical_page",
                    "source_section_type": page_section_type,
                    "source_stat_group": page_stat_group,
                }]
            else:
                try:
                    report = parse_clipboard_text_with_report(
                        page_text, cancel_callback=cancel_callback
                    )
                except ValueError:
                    # A readable page can contain a title or administrative note.
                    report = {"records": []}
                page_records = report["records"]
                if page_records:
                    pages_with_play_rows.append(page_number)
                else:
                    page_records = [{
                        "description": _clean(page_text)[:1200] or f"Readable PDF page {page_number}",
                        "source_text": page_text,
                        "source_sequence": str(len(records) + 1),
                        "event_type": EVENT_UNKNOWN,
                        "record_kind": "source_page_context",
                        "extraction_status": "readable_unclassified_page",
                    }]
            for record in page_records:
                _check_import_cancelled(cancel_callback)
                record["source_page"] = page_number
                record.setdefault("source_section_type", page_section_type)
                record.setdefault("source_stat_group", page_stat_group)
                record["source_extraction_mode"] = page_extraction_mode
                record["source_page_extraction_diagnostic"] = dict(page_diagnostic)
                record["source_page_text"] = page_text
                record["source_document_text"] = page_text
                record["source_text"] = record.get("source_text") or record.get("description", "")
                record["source_line_start"] = record.get("source_line_start")
                record["source_line_end"] = record.get("source_line_end")
                records.append(record)
    finally:
        document.close()

    if not records:
        if unreadable_pages:
            pages = ", ".join(str(page) for page in unreadable_pages)
            raise ValueError(
                "The PDF did not contain any readable pages. Pages without "
                f"extractable text: {pages}. Install Tesseract OCR and "
                "pytesseract/Pillow, or provide a text-based PDF."
            )
        raise ValueError("The PDF did not contain any readable pages.")
    partial_extraction = bool(unreadable_pages)
    extraction_warnings = []
    if unreadable_pages:
        pages = ", ".join(str(page) for page in unreadable_pages)
        extraction_warnings.append(
            "Some PDF pages could not be extracted and remain explicitly unresolved: "
            f"{pages}. Install Tesseract OCR and pytesseract/Pillow or provide a "
            "text-based PDF to attempt recovery."
        )

    ocr_failure_pages = [
        item["page_number"] for item in page_extraction_diagnostics
        if item.get("ocr_status") in {"failed", "dependency_missing"}
    ]
    if ocr_failure_pages:
        extraction_warnings.append(
            "OCR recovery was attempted but failed or was unavailable on pages: "
            + ", ".join(str(page) for page in ocr_failure_pages)
            + ". Selectable text, if any, remains preserved."
        )

    full_document_text = "\n\n".join(
        f"--- Page {page_number} ---\n{page_text}"
        for page_number, page_text in page_texts
    )
    pdf_sections = []
    seen_section_pages = set()
    for record in records:
        page_number = record.get("source_page")
        if page_number in seen_section_pages:
            continue
        if (
            record.get("record_kind") == "source_page_context"
            or record.get("source_section_type") == "play_by_play"
        ):
            seen_section_pages.add(page_number)
            pdf_sections.append({
                "source_page": page_number,
                "section_type": record.get("source_section_type", "play_by_play"),
                "stat_group": record.get("source_stat_group"),
                "record_kind": record.get("record_kind"),
            })
    pages_with_records = sorted(set(pages_with_play_rows))
    pages_without_records = sorted(
        page_number for page_number, _page_text in page_texts
        if page_number not in pages_with_play_rows
    )
    ocr_pages = sorted({
        record.get("source_page")
        for record in records
        if record.get("source_extraction_mode") in {"pdf_ocr", "pdf_text_ocr_supplement"}
    })
    coverage = {
        "page_count": document_page_count,
        "readable_page_count": len(page_texts),
        "pages_with_play_rows": pages_with_records,
        "pages_without_play_rows": pages_without_records,
        "ocr_pages": ocr_pages,
        "unreadable_pages": unreadable_pages,
        "page_extraction_diagnostics": page_extraction_diagnostics,
        "ocr_attempted_pages": [item["page_number"] for item in page_extraction_diagnostics if item["ocr_attempted"]],
        "ocr_failed_pages": [item["page_number"] for item in page_extraction_diagnostics if item["ocr_status"] in {"failed", "dependency_missing"}],
        "partial_extraction": partial_extraction,
        "extraction_warnings": extraction_warnings,
        "coverage_complete": len(page_texts) == document_page_count,
        "extraction_mode": "pdf_text_and_ocr" if ocr_pages else "pdf_text",
        "tables_discovered": len(pdf_table_inventory),
        "tables_recognized": sum(1 for item in pdf_table_inventory if item.get("section_type") != "unknown"),
        "unclassified_table_count": sum(1 for item in pdf_table_inventory if item.get("section_type") == "unknown"),
        "unclassified_tables": [item for item in pdf_table_inventory if item.get("section_type") == "unknown"],
    }
    if records and pdf_source_sections:
        records[0]["source_sections"] = pdf_source_sections
    if records and pdf_table_inventory:
        records[0]["source_table_inventory"] = pdf_table_inventory
    if records and pdf_sections:
        records[0]["source_pdf_page_sections"] = pdf_sections
    for record in records:
        record["source_document_text"] = full_document_text
        record["source_document_page_count"] = document_page_count
        record["source_pages_with_records"] = pages_with_records
        record["source_pages_without_records"] = pages_without_records
        record["source_coverage"] = dict(coverage)
    return _compact_repeated_source_payloads(records)



def parse_pdf_bytes(data: bytes, cancel_callback=None) -> list[dict[str, Any]]:
    """Extract every PDF page; use OCR when selectable text is unavailable."""
    try:
        import fitz
    except ImportError as error:
        raise RuntimeError(
            "PDF import requires PyMuPDF. Install the project's PDF dependencies."
        ) from error

    _check_import_cancelled(cancel_callback)
    pdf_bytes = bytes(data or b"")
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("The website response is not a valid PDF document.")

    document = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        document_page_count = len(document)
    except TypeError:
        document_page_count = sum(1 for _page in document)
    records: list[dict[str, Any]] = []
    page_texts: list[tuple[int, str]] = []
    pages_with_play_rows: list[int] = []
    unreadable_pages: list[int] = []
    page_extraction_diagnostics: list[dict[str, Any]] = []
    pdf_source_sections: list[dict[str, Any]] = []
    pdf_table_inventory: list[dict[str, Any]] = []
    try:
        for page_number, page in enumerate(document, start=1):
            _check_import_cancelled(cancel_callback)
            page_text, page_extraction_mode, page_diagnostic = _extract_pdf_page_text(
                page, fitz, page_number
            )
            page_extraction_diagnostics.append(page_diagnostic)

            if not _clean(page_text):
                unreadable_pages.append(page_number)
                continue

            page_texts.append((page_number, page_text))
            extracted_sections = _extract_pdf_source_sections(
                page, page_text, page_number,
                table_index_start=page_number * 1000,
                cancel_callback=cancel_callback,
            )
            pdf_table_inventory.extend(_build_pdf_table_inventory(
                page, page_text, page_number, cancel_callback=cancel_callback
            ))
            layout_sections = _extract_pdf_text_layout_sections(
                page, page_text, page_number,
                table_index_start=page_number * 1000,
                cancel_callback=cancel_callback,
            )
            known_section_keys = {
                (item.get("section_type"), item.get("stat_group"),
                 tuple(item.get("headers") or []))
                for item in extracted_sections
            }
            extracted_sections.extend(
                item for item in layout_sections
                if (item.get("section_type"), item.get("stat_group"),
                    tuple(item.get("headers") or [])) not in known_section_keys
            )
            team_statistics_section = _extract_pdf_team_statistics_layout(
                page, page_number,
                table_index_start=page_number * 1000,
                cancel_callback=cancel_callback,
            )
            if team_statistics_section and not any(
                item.get("section_type") == "team_statistics"
                for item in extracted_sections
            ):
                extracted_sections.append(team_statistics_section)
            pdf_source_sections.extend(extracted_sections)
            page_section_type, page_stat_group = _classify_pdf_page_section(page_text)
            if page_section_type not in {"unknown", "play_by_play"}:
                page_records = [{
                    "description": f"PDF {page_section_type.replace('_', ' ')} section on page {page_number}.",
                    "source_text": page_text,
                    "source_sequence": str(len(records) + 1),
                    "event_type": EVENT_UNKNOWN,
                    "record_kind": "source_page_context",
                    "extraction_status": "typed_statistical_page",
                    "source_section_type": page_section_type,
                    "source_stat_group": page_stat_group,
                }]
            else:
                try:
                    report = parse_clipboard_text_with_report(
                        page_text, cancel_callback=cancel_callback
                    )
                except ValueError:
                    report = {"records": []}
                page_records = report["records"]
                if page_records:
                    pages_with_play_rows.append(page_number)
                else:
                    page_records = [{
                        "description": _clean(page_text)[:1200] or f"Readable PDF page {page_number}",
                        "source_text": page_text,
                        "source_sequence": str(len(records) + 1),
                        "event_type": EVENT_UNKNOWN,
                        "record_kind": "source_page_context",
                        "extraction_status": "readable_unclassified_page",
                    }]
            for record in page_records:
                _check_import_cancelled(cancel_callback)
                record["source_page"] = page_number
                record.setdefault("source_section_type", page_section_type)
                record.setdefault("source_stat_group", page_stat_group)
                record["source_extraction_mode"] = page_extraction_mode
                record["source_page_text"] = page_text
                record["source_document_text"] = page_text
                record["source_text"] = record.get("source_text") or record.get("description", "")
                record["source_line_start"] = record.get("source_line_start")
                record["source_line_end"] = record.get("source_line_end")
                records.append(record)
    finally:
        document.close()

    if not records:
        if unreadable_pages:
            pages = ", ".join(str(page) for page in unreadable_pages)
            raise ValueError(
                "The PDF did not contain any readable pages. Pages without "
                f"extractable text: {pages}. Install Tesseract OCR and "
                "pytesseract/Pillow, or provide a text-based PDF."
            )
        raise ValueError("The PDF did not contain any readable pages.")
    partial_extraction = bool(unreadable_pages)
    extraction_warnings = []
    if unreadable_pages:
        pages = ", ".join(str(page) for page in unreadable_pages)
        extraction_warnings.append(
            "Some PDF pages could not be extracted and remain explicitly unresolved: "
            f"{pages}. Install Tesseract OCR and pytesseract/Pillow or provide a "
            "text-based PDF to attempt recovery."
        )

    ocr_failure_pages = [
        item["page_number"] for item in page_extraction_diagnostics
        if item.get("ocr_status") in {"failed", "dependency_missing"}
    ]
    if ocr_failure_pages:
        extraction_warnings.append(
            "OCR recovery was attempted but failed or was unavailable on pages: "
            + ", ".join(str(page) for page in ocr_failure_pages)
            + ". Selectable text, if any, remains preserved."
        )

    full_document_text = "\n\n".join(
        f"--- Page {page_number} ---\n{page_text}"
        for page_number, page_text in page_texts
    )
    pdf_sections = []
    seen_section_pages = set()
    for record in records:
        page_number = record.get("source_page")
        if page_number in seen_section_pages:
            continue
        if (
            record.get("record_kind") == "source_page_context"
            or record.get("source_section_type") == "play_by_play"
        ):
            seen_section_pages.add(page_number)
            pdf_sections.append({
                "source_page": page_number,
                "section_type": record.get("source_section_type", "play_by_play"),
                "stat_group": record.get("source_stat_group"),
                "record_kind": record.get("record_kind"),
            })
    pages_with_records = sorted(set(pages_with_play_rows))
    pages_without_records = sorted(
        page_number for page_number, _page_text in page_texts
        if page_number not in pages_with_play_rows
    )
    ocr_pages = sorted({
        record.get("source_page")
        for record in records
        if record.get("source_extraction_mode") in {"pdf_ocr", "pdf_text_ocr_supplement"}
    })
    coverage = {
        "page_count": document_page_count,
        "readable_page_count": len(page_texts),
        "pages_with_play_rows": pages_with_records,
        "pages_without_play_rows": pages_without_records,
        "ocr_pages": ocr_pages,
        "unreadable_pages": unreadable_pages,
        "partial_extraction": partial_extraction,
        "extraction_warnings": extraction_warnings,
        "coverage_complete": len(page_texts) == document_page_count,
        "extraction_mode": "pdf_text_and_ocr" if ocr_pages else "pdf_text",
        "tables_discovered": len(pdf_table_inventory),
        "tables_recognized": sum(
            1 for item in pdf_table_inventory
            if item.get("section_type") != "unknown"
        ),
        "unclassified_table_count": sum(
            1 for item in pdf_table_inventory
            if item.get("section_type") == "unknown"
        ),
        "unclassified_tables": [
            item for item in pdf_table_inventory
            if item.get("section_type") == "unknown"
        ],
    }
    if records and pdf_source_sections:
        records[0]["source_sections"] = pdf_source_sections
    if records and pdf_table_inventory:
        records[0]["source_table_inventory"] = pdf_table_inventory
    if records and pdf_sections:
        records[0]["source_pdf_page_sections"] = pdf_sections
    for record in records:
        record["source_document_text"] = full_document_text
        record["source_document_page_count"] = document_page_count
        record["source_pages_with_records"] = pages_with_records
        record["source_pages_without_records"] = pages_without_records
        record["source_coverage"] = dict(coverage)
    return _compact_repeated_source_payloads(records)


def parse_source(source_type: str, *, text: str | None = None,
                 url: str | None = None, pdf_path: str | Path | None = None,
                 cancel_callback=None):
    _check_import_cancelled(cancel_callback)
    source = _clean(source_type).casefold()
    if source == "clipboard":
        return parse_clipboard_text(text or "", cancel_callback=cancel_callback)
    if source == "website":
        return fetch_website_records(url or "", cancel_callback=cancel_callback)
    if source == "pdf":
        if pdf_path is None:
            raise ValueError("Select a PDF file before importing.")
        return parse_pdf_file(pdf_path, cancel_callback=cancel_callback)
    raise ValueError(f"Unsupported play-by-play source type: {source_type}")

def _update_website_record_diagnostics(
    records: list[dict[str, Any]],
    *,
    source_url: str,
    extraction_mode: str,
    frame_kind: str | None = None,
    parent_page_url: str | None = None,
    warning: str | None = None,
    response_metadata: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Attach consistent retrieval and extraction diagnostics to every staged row."""
    for record in records:
        record["source_url"] = source_url
        record["source_extraction_mode"] = extraction_mode
        if frame_kind:
            record["source_frame_url"] = source_url
            record["source_frame_kind"] = frame_kind
        if parent_page_url:
            record["source_parent_page_url"] = parent_page_url
        coverage = record.setdefault("source_coverage", {})
        if not isinstance(coverage, dict):
            coverage = {}
            record["source_coverage"] = coverage
        coverage["source_url"] = source_url
        coverage["provider_family"] = record.get("source_provider_family")
        coverage["provider_label"] = record.get("source_provider_label")
        coverage["provider_kind"] = record.get("source_provider_kind")
        coverage["provider_confidence"] = record.get("source_provider_confidence")
        coverage["source_extraction_mode"] = extraction_mode
        if response_metadata:
            record["source_requested_url"] = response_metadata.get("requested_url")
            record["source_resolved_url"] = response_metadata.get("resolved_url")
            record["source_http_status"] = response_metadata.get("http_status")
            record["source_content_type"] = response_metadata.get("content_type")
            coverage["retrieval"] = dict(response_metadata)
        coverage["frame_kind"] = frame_kind
        coverage["frame_url"] = source_url if frame_kind else None
        coverage["parent_page_url"] = parent_page_url
        coverage["source_retained"] = bool(
            record.get("source_static_html")
            or record.get("source_rendered_html")
            or record.get("source_html")
            or record.get("source_document_text")
            or record.get("source_visible_text")
            or record.get("source_pdf_bytes")
        )
        if warning:
            coverage.setdefault("extraction_warnings", [])
            if warning not in coverage["extraction_warnings"]:
                coverage["extraction_warnings"].append(warning)
            record["extraction_warning"] = warning
    return records


def _parse_website_text_fallback(html: str, cancel_callback=None, source_url: str | None = None) -> list[dict[str, Any]]:
    """Parse visible page text when a provider does not expose PBP tables."""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    visible_text = soup.get_text("\n")
    try:
        report = parse_clipboard_text_with_report(
            visible_text, cancel_callback=cancel_callback
        )
    except ValueError:
        return []
    records = report["records"]
    provider = detect_website_provider(html or "", source_url)
    for index, record in enumerate(records, start=1):
        record["source_document_text"] = html
        record["source_visible_text"] = visible_text
        record["source_extraction_mode"] = "html_text_fallback"
        record["source_provider_family"] = provider["provider_family"]
        record["source_provider_label"] = provider["provider_label"]
        record["source_provider_kind"] = provider["provider_kind"]
        record["source_provider_confidence"] = provider["confidence"]
        record["source_sequence"] = record.get("source_line_start") or index
    return _attach_source_coverage(records, report, extraction_mode="html_text_fallback")


def _website_record_origin(record: Mapping[str, Any]) -> str:
    """Identify the exact page/frame before comparing otherwise similar rows."""
    frame_kind = _clean(record.get("source_frame_kind")).casefold()
    if frame_kind.startswith("embedded_frame"):
        source = _clean(record.get("source_frame_url") or record.get("source_url"))
        return "frame:" + source.rstrip("/")
    source = _clean(
        record.get("source_parent_page_url")
        or record.get("source_url")
        or record.get("source_frame_url")
    )
    return "page:" + source.rstrip("/") if source else ""


def _aggregate_website_source_coverage(
    source_records: list[Mapping[str, Any]],
    merged_records: list[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Combine per-page/frame diagnostics without double-counting static/rendered copies."""
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    inventory_by_origin = {}
    for record in source_records:
        coverage = record.get("source_coverage")
        if not isinstance(coverage, Mapping):
            continue
        origin = _website_record_origin(record) or (
            "unlocated:" + _clean(coverage.get("source_url"))
        )
        grouped.setdefault(origin, []).append(coverage)
        inventory = record.get("source_table_inventory")
        if isinstance(inventory, list) and inventory:
            table_map = inventory_by_origin.setdefault(origin, {})
            for table in inventory:
                if not isinstance(table, Mapping):
                    continue
                table_id = _clean(table.get("source_table_id"))
                table_index = table.get("source_table_index")
                headers = tuple(str(value) for value in table.get("headers") or [])
                samples = tuple(
                    tuple(str(value) for value in row[:8])
                    for row in (table.get("unclassified_sample_rows") or [])[:2]
                    if isinstance(row, (list, tuple))
                )
                identity = (
                    ("id", table_id) if table_id else (
                        "locator", table_index,
                        _clean(table.get("source_table_heading")),
                        _clean(table.get("source_table_caption")),
                        headers, samples,
                    )
                )
                existing = table_map.get(identity)
                if existing is None or int(table.get("row_count") or 0) > int(
                    existing.get("row_count") or 0
                ):
                    table_map[identity] = {
                        **dict(table),
                        "_capture_source_url": record.get("source_url"),
                        "_capture_frame_url": record.get("source_frame_url"),
                        "_capture_interaction_kind": coverage.get("interaction_kind"),
                        "_capture_interaction_label": coverage.get("interaction_label"),
                    }

    if not grouped:
        return None

    def count(report, field):
        try:
            return int(report.get(field) or 0)
        except (TypeError, ValueError):
            return 0

    source_documents = []
    unclassified_tables = []
    provider_families = set()
    provider_labels = set()
    extraction_modes = set()
    warnings = set()
    source_frames = []
    for origin, captures in grouped.items():
        # The initial DOM and its lazy-scroll snapshots are alternative views
        # of one base state. Tab/disclosure/load-more captures are distinct
        # source states and must contribute their discovered sections instead
        # of being collapsed by a page-wide maximum.
        state_groups = {}
        for capture in captures:
            interaction_kind = _clean(capture.get("interaction_kind"))
            interaction_label = _clean(capture.get("interaction_label"))
            if interaction_kind in {"", "main_document", "main_document_lazy_load"}:
                state_key = ("base_dom", "")
            else:
                state_key = (interaction_kind, interaction_label)
            state_groups.setdefault(state_key, []).append(capture)
        state_best = {
            state_key: max(
                state_captures,
                key=lambda item: (
                    count(item, "pbp_rows_extracted"),
                    count(item, "tables_recognized"),
                    count(item, "tables_discovered"),
                ),
            )
            for state_key, state_captures in state_groups.items()
        }
        best = max(
            captures,
            key=lambda item: (
                count(item, "pbp_rows_extracted"),
                count(item, "tables_recognized"),
                count(item, "tables_discovered"),
            ),
        )
        modes = sorted({
            _clean(item.get("source_extraction_mode") or item.get("extraction_mode"))
            for item in captures
            if _clean(item.get("source_extraction_mode") or item.get("extraction_mode"))
        })
        providers = sorted({
            _clean(item.get("provider_family"))
            for item in captures if _clean(item.get("provider_family"))
        })
        provider_families.update(providers)
        provider_labels.update({
            _clean(item.get("provider_label"))
            for item in captures if _clean(item.get("provider_label"))
        })
        extraction_modes.update(modes)
        for item in captures:
            warnings.update(
                _clean(value) for value in item.get("extraction_warnings") or []
                if _clean(value)
            )
            frame_url = _clean(item.get("frame_url"))
            frame_kind = _clean(item.get("frame_kind"))
            if frame_url:
                frame = {
                    "url": frame_url,
                    "kind": frame_kind or None,
                    "parent_page_url": item.get("parent_page_url"),
                }
                if not any(
                    existing.get("url") == frame["url"]
                    and existing.get("parent_page_url") == frame["parent_page_url"]
                    for existing in source_frames
                ):
                    source_frames.append(frame)
            for table in item.get("unclassified_tables") or []:
                candidate = dict(table)
                candidate["source_origin"] = origin
                candidate["source_url"] = item.get("source_url")
                candidate["frame_url"] = item.get("frame_url")
                candidate["interaction_kind"] = item.get("interaction_kind")
                candidate["interaction_label"] = item.get("interaction_label")
                identity = (
                    origin,
                    item.get("interaction_kind"),
                    item.get("interaction_label"),
                    candidate.get("table_index"),
                    candidate.get("table_id"),
                    candidate.get("heading"),
                )
                if not any(
                    (
                        existing.get("source_origin"),
                        existing.get("interaction_kind"),
                        existing.get("interaction_label"),
                        existing.get("table_index"),
                        existing.get("table_id"),
                        existing.get("heading"),
                    ) == identity
                    for existing in unclassified_tables
                ):
                    unclassified_tables.append(candidate)

        state_table_coverage = {
            field: sum(
                count(item.get("table_coverage") or {}, field)
                for item in state_best.values()
            )
            for field in (
                "tables_discovered", "tables_structurally_recognized",
                "tables_classified", "pbp_tables_identified",
                "tables_with_extracted_rows", "tables_unclassified",
            )
        }
        extraction_statuses = {
            status
            for item in state_best.values()
            for status in (
                (item.get("table_coverage") or {}).get("by_extraction_status") or {}
            )
        }
        state_table_coverage["by_extraction_status"] = {
            status: sum(
                count(
                    (item.get("table_coverage") or {}).get("by_extraction_status") or {},
                    status,
                )
                for item in state_best.values()
            )
            for status in extraction_statuses
        }
        unique_inventory = list(inventory_by_origin.get(origin, {}).values())
        if not unique_inventory:
            state_table_coverage.update({
                "tables_discovered": sum(
                    count(item, "tables_discovered") for item in state_best.values()
                ),
                "tables_structurally_recognized": sum(
                    count(item, "tables_structurally_recognized")
                    for item in state_best.values()
                ),
                "tables_classified": sum(
                    count(item, "tables_classified") or count(item, "tables_recognized")
                    for item in state_best.values()
                ),
                "pbp_tables_identified": sum(
                    count(item, "pbp_tables_recognized") for item in state_best.values()
                ),
                "tables_with_extracted_rows": sum(
                    count(item, "tables_with_extracted_rows")
                    for item in state_best.values()
                ),
                "tables_unclassified": sum(
                    count(item, "unclassified_table_count")
                    for item in state_best.values()
                ),
            })
        if unique_inventory:
            state_table_coverage = {
                "tables_discovered": len(unique_inventory),
                "tables_structurally_recognized": sum(
                    1 for table in unique_inventory if table.get("header_detected")
                ),
                "tables_classified": sum(
                    1 for table in unique_inventory
                    if table.get("classification_status") == "classified"
                    or table.get("section_type") not in (None, "", "unknown")
                ),
                "pbp_tables_identified": sum(
                    1 for table in unique_inventory
                    if table.get("section_type") == "play_by_play"
                ),
                "tables_with_extracted_rows": sum(
                    1 for table in unique_inventory
                    if count(table, "extracted_row_count") > 0
                ),
                "tables_unclassified": sum(
                    1 for table in unique_inventory
                    if table.get("section_type") in (None, "", "unknown")
                ),
            }
            unique_statuses = {
                _clean(table.get("extraction_status")) or "not_reported"
                for table in unique_inventory
            }
            state_table_coverage["by_extraction_status"] = {
                status: sum(
                    1 for table in unique_inventory
                    if (_clean(table.get("extraction_status")) or "not_reported") == status
                )
                for status in unique_statuses
            }
            unclassified_tables = [
                item for item in unclassified_tables
                if item.get("source_origin") != origin
            ]
            for table in unique_inventory:
                if table.get("section_type") not in (None, "", "unknown"):
                    continue
                unclassified_tables.append({
                    "table_index": table.get("source_table_index"),
                    "table_id": table.get("source_table_id"),
                    "heading": table.get("source_table_heading"),
                    "caption": table.get("source_table_caption"),
                    "row_count": table.get("row_count", 0),
                    "column_count": table.get("column_count", 0),
                    "headers": list(table.get("unclassified_headers") or []),
                    "sample_rows": list(table.get("unclassified_sample_rows") or []),
                    "source_origin": origin,
                    "source_url": table.get("_capture_source_url"),
                    "frame_url": table.get("_capture_frame_url"),
                    "interaction_kind": table.get("_capture_interaction_kind"),
                    "interaction_label": table.get("_capture_interaction_label"),
                })
        retrieval_sources = []
        for capture in captures:
            retrieval = capture.get("retrieval")
            if isinstance(retrieval, Mapping) and retrieval not in retrieval_sources:
                retrieval_sources.append(dict(retrieval))
        source_documents.append({
            "origin": origin,
            "source_url": best.get("source_url"),
            "frame_url": best.get("frame_url"),
            "retrieval_sources": retrieval_sources,
            "frame_kind": best.get("frame_kind"),
            "capture_modes": modes,
            "interaction_states": [
                {"kind": state[0], "label": state[1]}
                for state in sorted(state_groups)
            ],
            "tables_discovered": state_table_coverage["tables_discovered"],
            "tables_recognized": state_table_coverage["tables_classified"],
            "tables_structurally_recognized": state_table_coverage["tables_structurally_recognized"],
            "tables_classified": state_table_coverage["tables_classified"],
            "pbp_tables_recognized": state_table_coverage["pbp_tables_identified"],
            "pbp_extraction_sources": {
                method: sum(
                    count(item.get("pbp_extraction_sources") or {}, method)
                    for item in state_best.values()
                )
                for method in ("html_table", "embedded_json", "visible_text", "other")
            },
            "table_coverage": state_table_coverage,
            "table_coverage_by_interaction_state": {
                f"{state[0]}:{state[1]}": dict(item.get("table_coverage") or {})
                for state, item in state_best.items()
            },
            "non_play_sections_extracted": sum(
                count(item, "non_play_sections_extracted") for item in state_best.values()
            ),
            "unclassified_table_count": state_table_coverage["tables_unclassified"],
        })

    modes = sorted(extraction_modes)
    providers = sorted(provider_families)
    aggregate_table_coverage = {
        field: sum(
            count(item.get("table_coverage") or {}, field)
            for item in source_documents
        )
        for field in (
            "tables_discovered", "tables_structurally_recognized",
            "tables_classified", "pbp_tables_identified",
            "tables_with_extracted_rows", "tables_unclassified",
        )
    }
    aggregate_extraction_statuses = {
        status
        for item in source_documents
        for status in (
            (item.get("table_coverage") or {}).get("by_extraction_status") or {}
        )
    }
    aggregate_table_coverage["by_extraction_status"] = {
        status: sum(
            count(
                (item.get("table_coverage") or {}).get("by_extraction_status") or {},
                status,
            )
            for item in source_documents
        )
        for status in aggregate_extraction_statuses
    }
    primary_url = next(
        (
            _clean(record.get("source_parent_page_url"))
            or _clean(record.get("source_url"))
            for record in source_records
            if _clean(record.get("source_parent_page_url") or record.get("source_url"))
        ),
        None,
    )
    return {
        "source_url": primary_url,
        "provider_family": providers[0] if len(providers) == 1 else "multiple" if providers else "unknown",
        "provider_families": providers,
        "provider_label": next(iter(provider_labels)) if len(provider_labels) == 1 else "Multiple providers" if provider_labels else "Unknown provider",
        "source_extraction_mode": modes[0] if len(modes) == 1 else "mixed" if modes else "unreported",
        "source_extraction_modes": modes,
        "tables_discovered": sum(item["tables_discovered"] for item in source_documents),
        "tables_recognized": sum(item["tables_recognized"] for item in source_documents),
        "pbp_tables_recognized": sum(item["pbp_tables_recognized"] for item in source_documents),
        "tables_structurally_recognized": sum(
            item["tables_structurally_recognized"] for item in source_documents
        ),
        "tables_classified": sum(item["tables_classified"] for item in source_documents),
        "table_coverage": aggregate_table_coverage,
        # Top-level extraction-method counts reconcile to the deduplicated
        # event records. Per-interaction-state discovery counts remain available
        # on each source document above and may legitimately include repeated
        # representations of the same event.
        "pbp_extraction_sources": _website_pbp_extraction_source_counts(merged_records),
        "pbp_rows_extracted": sum(
            1 for record in merged_records
            if record.get("record_kind") != "source_page_context"
        ),
        "non_play_sections_extracted": sum(
            item["non_play_sections_extracted"] for item in source_documents
        ),
        "unclassified_table_count": sum(
            item["unclassified_table_count"] for item in source_documents
        ),
        "unclassified_table_indices": [
            item.get("table_index") for item in unclassified_tables
        ],
        "unclassified_tables": unclassified_tables[:10],
        "source_documents": source_documents,
        "source_frames": source_frames,
        "retrieval": next((
            retrieval
            for document in source_documents
            for retrieval in document.get("retrieval_sources") or []
        ), None),
        "retrieval_sources": [
            retrieval
            for document in source_documents
            for retrieval in document.get("retrieval_sources") or []
        ],
        "frame_url": source_frames[0]["url"] if len(source_frames) == 1 else None,
        "frame_kind": source_frames[0]["kind"] if len(source_frames) == 1 else None,
        "parent_page_url": (
            source_frames[0]["parent_page_url"]
            if len(source_frames) == 1 else primary_url
        ),
        "extraction_warnings": sorted(warnings),
        "source_retained": all(
            bool(item.get("source_retained"))
            for captures in grouped.values() for item in captures
        ),
        "record_coverage_complete": all(
            bool(item.get("record_coverage_complete"))
            for captures in grouped.values() for item in captures
        ),
        "page_section_coverage_complete": all(
            bool(item.get("page_section_coverage_complete"))
            for captures in grouped.values() for item in captures
        ),
        "coverage_complete": all(
            bool(item.get("coverage_complete"))
            for captures in grouped.values() for item in captures
        ),
    }


def _merge_website_record_sets(
    static_records: list[dict[str, Any]],
    rendered_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge static/rendered copies only within the same source page or frame."""
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    unkeyed: list[dict[str, Any]] = []

    def occurrence(record):
        coverage = record.get("source_coverage")
        coverage = coverage if isinstance(coverage, Mapping) else {}
        return {
            "source_url": record.get("source_url"),
            "source_parent_page_url": record.get("source_parent_page_url"),
            "source_frame_url": record.get("source_frame_url"),
            "source_frame_kind": record.get("source_frame_kind"),
            "interaction_kind": coverage.get("interaction_kind"),
            "interaction_label": coverage.get("interaction_label"),
            "source_extraction_mode": record.get("source_extraction_mode"),
            "source_table_index": record.get("source_table_index"),
            "source_table_id": record.get("source_table_id"),
            "source_row_index": record.get("source_row_index"),
            "source_record_index": record.get("source_record_index"),
            "source_sequence": record.get("source_sequence"),
            "source_page": record.get("source_page"),
            "source_line_start": record.get("source_line_start"),
            "source_line_end": record.get("source_line_end"),
        }

    def retain_occurrence(target, source):
        candidate = occurrence(source)
        occurrences = target.setdefault("source_occurrences", [])
        if candidate not in occurrences:
            occurrences.append(candidate)

    def interaction_state(record):
        coverage = record.get("source_coverage")
        coverage = coverage if isinstance(coverage, Mapping) else {}
        kind = _clean(coverage.get("interaction_kind"))
        label = _clean(coverage.get("interaction_label"))
        origin = _website_record_origin(record)
        if kind in {"", "main_document", "main_document_lazy_load"}:
            return (origin, "base_dom", "")
        return (origin, kind, label)

    def merge_document_metadata(target, source):
        # A deduplicated play can be present in both static and rendered
        # captures. Keep every distinct source representation and every
        # document-level section/inventory from both captures.
        for field in _SOURCE_DOCUMENT_FIELDS:
            incoming = source.get(field)
            if incoming in (None, ""):
                continue
            current = target.get(field)
            current_values = list(current) if isinstance(current, (list, tuple)) else (
                [current] if current not in (None, "") else []
            )
            incoming_values = list(incoming) if isinstance(incoming, (list, tuple)) else [incoming]
            values = []
            fingerprints = set()
            for value in [*current_values, *incoming_values]:
                if value in (None, ""):
                    continue
                text_value = (
                    value.decode("utf-8", errors="replace")
                    if isinstance(value, (bytes, bytearray)) else str(value)
                )
                fingerprint = hashlib.sha256(
                    text_value.encode("utf-8", errors="replace")
                ).hexdigest()
                if fingerprint not in fingerprints:
                    fingerprints.add(fingerprint)
                    values.append(value)
            if values:
                if field == "source_document_text":
                    target[field] = "\n\n".join(
                        value.decode("utf-8", errors="replace")
                        if isinstance(value, (bytes, bytearray)) else str(value)
                        for value in values
                    )
                else:
                    target[field] = values[0] if len(values) == 1 else values

        list_fields = (
            "source_sections", "source_table_inventory",
            "source_embedded_data_inventory", "source_pdf_page_sections",
        )
        for field in list_fields:
            current = target.get(field) or []
            incoming = source.get(field) or []
            if not isinstance(current, list):
                current = []
            if not isinstance(incoming, list):
                continue
            combined = list(current)
            positions = {}

            def item_key(item):
                if not isinstance(item, Mapping):
                    return repr(item)
                state_kind = _clean(item.get("source_interaction_kind"))
                state_label = _clean(item.get("source_interaction_label"))
                state_origin = _clean(
                    item.get("source_interaction_origin")
                    or _website_record_origin(source)
                )
                if state_kind in {"", "main_document", "main_document_lazy_load"}:
                    state = (state_origin, "base_dom", "")
                else:
                    state = (state_origin, state_kind, state_label)
                if not state_kind:
                    state = interaction_state(source)
                if field == "source_sections":
                    return (
                        state, item.get("source_page"),
                        item.get("source_table_index"), item.get("source_table_id"),
                        item.get("section_type"), item.get("title"),
                        item.get("source_json_script_index"),
                        tuple(item.get("source_json_path") or ()),
                        repr(item.get("source_locator")), item.get("evidence_ref"),
                    )
                if field == "source_table_inventory":
                    return (
                        state, item.get("source_page"),
                        item.get("source_table_index"), item.get("source_table_id"),
                        item.get("source_table_heading"), item.get("source_table_caption"),
                        repr(item.get("source_locator")),
                    )
                if field == "source_embedded_data_inventory":
                    return (
                        state, item.get("source_json_script_index"),
                        tuple(item.get("source_json_path") or ()),
                        item.get("title"), repr(item.get("source_locator")),
                    )
                return (
                    item.get("source_page"), item.get("section_type"),
                    item.get("stat_group"), item.get("record_kind"),
                )

            def item_completeness(item):
                if not isinstance(item, Mapping):
                    return 0
                return (
                    len(item.get("rows") or []),
                    int(item.get("extracted_row_count") or item.get("row_count") or 0),
                    len(item.get("headers") or []),
                )

            for index, item in enumerate(combined):
                positions[item_key(item)] = index
            for item in incoming:
                key = item_key(item)
                if key not in positions:
                    positions[key] = len(combined)
                    combined.append(deepcopy(item))
                elif item_completeness(item) > item_completeness(combined[positions[key]]):
                    combined[positions[key]] = deepcopy(item)
            if combined:
                target[field] = combined

    for record in [*rendered_records, *static_records]:
        retain_occurrence(record, record)
        description = _clean(record.get("description")).casefold()
        table_index = record.get("source_table_index")
        row_index = record.get("source_row_index")
        origin = _website_record_origin(record)
        coverage = record.get("source_coverage")
        coverage = coverage if isinstance(coverage, Mapping) else {}
        interaction_kind = _clean(coverage.get("interaction_kind"))
        interaction_label = _clean(coverage.get("interaction_label"))
        if interaction_kind in {"", "main_document", "main_document_lazy_load"}:
            interaction_key = ("base_dom", "")
        else:
            interaction_key = (interaction_kind, interaction_label)
        if description and table_index is not None and row_index is not None:
            key = (
                "event_locator", origin, *interaction_key,
                table_index, row_index,
                _clean(record.get("quarter")), _clean(record.get("clock")),
                _clean(record.get("down")), _clean(record.get("distance")),
                _clean(record.get("possession_team_name")).casefold(), description,
            )
        elif description and record.get("source_sequence") not in (None, ""):
            key = (
                "event_sequence", origin, _clean(record.get("source_sequence")),
                _clean(record.get("quarter")), _clean(record.get("clock")),
                _clean(record.get("down")), _clean(record.get("distance")),
                _clean(record.get("possession_team_name")).casefold(), description,
            )
        elif table_index is not None and row_index is not None:
            key = ("locator", origin, table_index, row_index, description)
        else:
            # Repeated wording is not proof of duplication. Only collapse
            # records that share a stable source locator or source sequence.
            unkeyed.append(record)
            continue
        if key not in merged:
            merged[key] = record
            continue
        existing = merged[key]
        retain_occurrence(existing, record)
        if len(_clean(record.get("source_document_text"))) > len(_clean(existing.get("source_document_text"))):
            replacement = record
            replacement["source_occurrences"] = deepcopy(
                existing.get("source_occurrences") or []
            )
            merge_document_metadata(replacement, existing)
            retain_occurrence(replacement, record)
            merged[key] = replacement
        else:
            merge_document_metadata(existing, record)

    records = [*merged.values(), *unkeyed]
    aggregate_coverage = _aggregate_website_source_coverage(
        [*rendered_records, *static_records], records
    )
    if records and aggregate_coverage is not None:
        records[0]["source_coverage"] = aggregate_coverage
    records.sort(key=lambda item: (
        int(item.get("source_sequence") or item.get("source_record_index") or 0)
        if str(item.get("source_sequence") or item.get("source_record_index") or "").isdigit()
        else 10**9
    ))
    return records


def _mark_static_website_fallback(
    records: list[dict[str, Any]], warning: str
) -> list[dict[str, Any]]:
    for record in records:
        record["extraction_warning"] = warning
        record["source_extraction_mode"] = "static_html_fallback"
        coverage = record.setdefault("source_coverage", {})
        if isinstance(coverage, dict):
            coverage["source_extraction_mode"] = "static_html_fallback"
            coverage.setdefault("extraction_warnings", [])
            if warning not in coverage["extraction_warnings"]:
                coverage["extraction_warnings"].append(warning)
    return records


def _website_response_metadata(response, requested_url):
    """Retain safe HTTP retrieval facts, including redirect destinations."""
    headers = getattr(response, "headers", {}) or {}
    try:
        normalized_headers = {
            str(key).casefold(): value
            for key, value in headers.items()
        }
    except (AttributeError, TypeError, ValueError):
        normalized_headers = {}
    selected_headers = {}
    for name in ("content-type", "last-modified", "etag", "date", "cache-control"):
        value = normalized_headers.get(name)
        if value not in (None, "") and not isinstance(value, (dict, list, tuple)):
            selected_headers[name] = _clean(value)
    raw_resolved_url = getattr(response, "url", None)
    resolved_url = _clean(
        raw_resolved_url if isinstance(raw_resolved_url, str) and raw_resolved_url
        else requested_url
    )
    status = getattr(response, "status_code", None)
    if status is None:
        status = getattr(response, "status", None)
    return {
        "requested_url": _clean(requested_url),
        "resolved_url": resolved_url,
        "redirected": bool(resolved_url and resolved_url != _clean(requested_url)),
        "http_status": status if isinstance(status, int) else None,
        "content_type": selected_headers.get("content-type", ""),
        "response_headers": selected_headers,
    }


def _capture_interactive_page_documents(
    page, cancel_callback=None, *, kind_prefix="main_document", wait_page=None,
    max_interactions=20
):
    """Capture bounded lazy-load, tab, and disclosure states from a rendered page.

    Only semantic tab controls, explicit collapsed controls, and native details
    summaries are activated. Navigation links and arbitrary page buttons are
    never clicked. Every snapshot retains the same page URL and an interaction
    label so duplicate reconciliation can preserve source provenance.
    """
    snapshots = []
    seen_html = set()
    remaining_interactions = max(0, int(max_interactions))

    def capture(kind, label):
        _check_import_cancelled(cancel_callback)
        try:
            html = page.content()
        except Exception:
            return
        if not html or html in seen_html:
            return
        seen_html.add(html)
        snapshots.append({
            "url": _clean(getattr(page, "url", "")),
            "html": html,
            "kind": kind,
            "interaction_label": label,
        })

    wait = getattr(wait_page or page, "wait_for_timeout", None)
    evaluate = getattr(page, "evaluate", None)
    if callable(evaluate):
        for _ in range(3):
            _check_import_cancelled(cancel_callback)
            try:
                evaluate("window.scrollTo(0, document.body.scrollHeight)")
            except Exception:
                break
            if callable(wait):
                wait(250)
        capture(f"{kind_prefix}_lazy_load", "bounded page-bottom scrolling")

    locator_factory = getattr(page, "locator", None)
    if not callable(locator_factory):
        return snapshots

    def activate(selector, kind, limit, label_prefix):
        nonlocal remaining_interactions
        try:
            controls = locator_factory(selector)
            count = min(int(controls.count()), limit, remaining_interactions)
        except Exception:
            return
        for index in range(count):
            if remaining_interactions <= 0:
                break
            remaining_interactions -= 1
            _check_import_cancelled(cancel_callback)
            try:
                control = controls.nth(index)
                label = (
                    _clean(control.get_attribute("aria-label") or "")
                    or _clean(control.inner_text(timeout=300))
                    or f"{label_prefix} {index + 1}"
                )
                control.click(timeout=750)
                if callable(wait):
                    wait(100)
                capture(kind, label)
            except Exception:
                # One inaccessible or detached control must not discard other
                # page states or the original rendered document.
                continue

    activate(
        '[role="tab"], [data-bs-toggle="tab"], [data-toggle="tab"]',
        f"{kind_prefix}_tab", 8, "Tab",
    )
    activate(
        'details:not([open]) > summary',
        f"{kind_prefix}_disclosure", 4, "Disclosure",
    )
    activate(
        'button[aria-expanded="false"][aria-controls], '
        '[role="button"][aria-expanded="false"][aria-controls]',
        f"{kind_prefix}_collapsible", 4, "Collapsible section",
    )
    try:
        load_controls = locator_factory("button")
        load_count = min(int(load_controls.count()), 40, remaining_interactions)
    except Exception:
        load_count = 0
        load_controls = None
    if load_controls is not None:
        for index in range(load_count):
            if remaining_interactions <= 0:
                break
            _check_import_cancelled(cancel_callback)
            try:
                control = load_controls.nth(index)
                label = _clean(control.inner_text(timeout=300))
                if not re.search(
                    r"\b(?:load|show)\s+more\b|\bview\s+all\b|"
                    r"\bmore\s+(?:plays|stats|events)\b|\bshow\s+all\b",
                    label, re.I,
                ):
                    continue
                remaining_interactions -= 1
                control.click(timeout=750)
                if callable(wait):
                    wait(100)
                capture(f"{kind_prefix}_load_more", label)
            except Exception:
                continue
    # A second bounded scroll after activating controls can trigger content
    # that is loaded only when a tab or disclosure becomes visible.
    if callable(evaluate):
        try:
            evaluate("window.scrollTo(0, document.body.scrollHeight)")
            if callable(wait):
                wait(250)
            capture(f"{kind_prefix}_lazy_load", "post-interaction page-bottom scroll")
        except Exception:
            pass
    return snapshots


def fetch_website_records(
    url: str, timeout: int = 30, cancel_callback=None
) -> list[dict[str, Any]]:
    """Fetch a public PBP page, with optional Playwright fallback for JS sites."""
    _check_import_cancelled(cancel_callback)
    normalized_url = _clean(url)
    if not re.match(r"^https?://", normalized_url, re.I):
        raise ValueError("Enter a complete http:// or https:// play-by-play URL.")

    request_error = None
    static_records: list[dict[str, Any]] = []
    static_parse_error = None
    recognizable_static_event = False
    html = None
    response_content = None
    response_content_type = ""
    response_metadata = None
    try:
        response = requests.get(
            normalized_url,
            timeout=timeout,
            headers={"User-Agent": "FootballModel/1.0 play-by-play importer"},
        )
        response.raise_for_status()
        response_metadata = _website_response_metadata(response, normalized_url)
        _check_import_cancelled(cancel_callback)
        response_content = getattr(response, "content", None)
        response_content_type = _clean(
            getattr(response, "headers", {}).get("Content-Type", "")
        ).casefold()
        if (
            "application/pdf" in response_content_type
            or (
                isinstance(response_content, (bytes, bytearray))
                and b"%PDF" in bytes(response_content)[:1024]
            )
        ):
            pdf_records = parse_pdf_bytes(bytes(response_content), cancel_callback=cancel_callback)
            provider = detect_website_provider("", normalized_url)
            for record in pdf_records:
                record["source_url"] = normalized_url
                record["source_delivery_format"] = "pdf"
                record["source_provider_family"] = provider["provider_family"]
                record["source_provider_label"] = provider["provider_label"]
                record["source_provider_kind"] = provider["provider_kind"]
                record["source_provider_confidence"] = provider["confidence"]
                record["source_extraction_mode"] = "website_pdf"
                record["source_requested_url"] = response_metadata["requested_url"]
                record["source_resolved_url"] = response_metadata["resolved_url"]
                record["source_http_status"] = response_metadata["http_status"]
                record["source_content_type"] = response_metadata["content_type"]
                record.setdefault("source_coverage", {})["retrieval"] = dict(response_metadata)
            # The document-level archive consumes the original bytes once;
            # do not attach the full PDF payload to every parsed page record.
            pdf_records[0]["source_pdf_bytes"] = bytes(response_content)
            return pdf_records
        html = response.text
    except requests.RequestException as error:
        request_error = error

    if html is not None:
        try:
            static_records = parse_website_html(
                html, cancel_callback=cancel_callback, source_url=normalized_url
            )
            if not static_records:
                static_records = _parse_website_text_fallback(
                    html, cancel_callback=cancel_callback, source_url=normalized_url
                )
        except ValueError as error:
            static_parse_error = error
            static_records = _parse_website_text_fallback(
                html, cancel_callback=cancel_callback, source_url=normalized_url
            )
        for record in static_records:
            _check_import_cancelled(cancel_callback)
            record["source_static_html"] = html
        _update_website_record_diagnostics(
            static_records,
            source_url=normalized_url,
            extraction_mode="static_html_tables" if any(
                record.get("source_table_index") is not None for record in static_records
            ) else "static_html_sections" if any(
                record.get("record_kind") == "source_page_context" for record in static_records
            ) else "static_html_text_fallback",
            response_metadata=response_metadata,
        )
        _compact_repeated_source_payloads(static_records)

        # Static pages with actual football events do not need a browser.
        # Metadata-only shells and empty JavaScript app roots must continue to
        # the rendered-page fallback instead of being accepted as a full import.
        recognizable_static_event = any(
            re.search(
                r"\b(?:rush|rushed|run|ran|pass|passed|incomplete|intercept|"
                r"fumble|punt|kickoff|field goal|timeout|no play|penalty|"
                r"return|sack|touchdown)\b",
                _clean(record.get("description")), re.I,
            )
            for record in static_records
        ) or any(
            record.get("record_kind") == "source_page_context"
            and record.get("source_sections")
            for record in static_records
        )

    # Many athletics and live-stat pages render their tables client-side.
    # Playwright is optional; static text is retained as a fallback if browser
    # support is not installed or the dynamic page cannot be rendered.
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        if static_records and recognizable_static_event:
            return _mark_static_website_fallback(
                static_records,
                "Playwright is not installed. Static HTML was imported, but a JavaScript-rendered source may contain additional rows. Install Playwright and its Chromium browser for a rendered-page completeness check.",
            )
        detail = (
            f" The static request also failed: {request_error}"
            if request_error is not None else
            f" Static HTML contained no readable play records: {static_parse_error}"
            if static_parse_error is not None else ""
        )
        raise ValueError(
            "No play records were found in the static page HTML. This site may "
            "render its play-by-play with JavaScript. Install Playwright and its "
            "Chromium browser to use the dynamic-page fallback."
            + detail
        ) from error

    captured_json_documents = []
    captured_json_bytes = 0

    def capture_json_response(response):
        nonlocal captured_json_bytes
        if len(captured_json_documents) >= 40 or captured_json_bytes >= 20_000_000:
            return
        try:
            response_url = _clean(response.url)
            if not response_url.startswith(("http://", "https://")):
                return
            if response.status >= 400:
                return
            request = getattr(response, "request", None)
            request_url = _clean(getattr(request, "url", "") or response_url)
            redirect_request = request
            redirect_seen = set()
            while redirect_request is not None and id(redirect_request) not in redirect_seen:
                redirect_seen.add(id(redirect_request))
                previous_request = getattr(redirect_request, "redirected_from", None)
                if previous_request is None:
                    break
                request_url = _clean(getattr(previous_request, "url", "") or request_url)
                redirect_request = previous_request
            content_type = _clean(response.headers.get("content-type", "")).casefold()
            if "json" not in content_type:
                return
            if not re.search(
                r"(?:play|game|stat|score|football|event|live|pbp|drive|box|api)",
                response_url,
                re.I,
            ):
                return
            body = response.body()
            if (
                not body or len(body) > 8_000_000
                or captured_json_bytes + len(body) > 20_000_000
            ):
                return
            captured_json_bytes += len(body)
            captured_json_documents.append({
                "url": response_url,
                "requested_url": request_url,
                "response_metadata": _website_response_metadata(response, request_url),
                "http_status": response.status,
                "content_type": content_type,
                "body": bytes(body),
            })
        except Exception:
            # A response may be evicted or cancelled before its body is read.
            return

    try:
        with sync_playwright() as playwright:
            _check_import_cancelled(cancel_callback)
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            # Test doubles and alternate browser adapters may not expose
            # Playwright's response event API. DOM extraction must still work.
            if callable(getattr(page, "on", None)):
                page.on("response", capture_json_response)
            navigation_response = page.goto(
                normalized_url,
                wait_until="domcontentloaded",
                timeout=timeout * 1000,
            )
            _check_import_cancelled(cancel_callback)
            try:
                page.wait_for_load_state(
                    "networkidle", timeout=min(timeout * 1000, 5000)
                )
            except Exception:
                # Some athletics sites keep analytics or live-stat connections
                # open indefinitely; still inspect the rendered DOM after a
                # bounded wait instead of abandoning the source.
                pass
            for _ in range(12):
                _check_import_cancelled(cancel_callback)
                page.wait_for_timeout(100)
            # Embedded live-stat providers (notably Presto/StatView) often
            # render the actual tables in a child frame. Also inspect bounded
            # lazy-load, tab, and disclosure states before reading the DOM.
            main_document_url = _clean(
                getattr(page, "url", normalized_url)
            ) or normalized_url
            rendered_documents = [{
                "url": main_document_url,
                "html": page.content(),
                "kind": "main_document",
                "interaction_label": "initial rendered document",
            }]
            for interaction_document in _capture_interactive_page_documents(
                page, cancel_callback=cancel_callback
            ):
                interaction_document["url"] = (
                    interaction_document.get("url") or main_document_url
                )
                rendered_documents.append(interaction_document)
            # Include both the requested URL and any redirect destination so
            # Playwright's main frame is not parsed a second time as an iframe.
            seen_frame_urls = {
                normalized_url.rstrip("/"),
                main_document_url.rstrip("/"),
            }
            for frame_index, frame in enumerate(getattr(page, "frames", []) or []):
                if frame_index >= 6:
                    break
                frame_url = _clean(getattr(frame, "url", ""))
                if not frame_url or frame_url.rstrip("/") in seen_frame_urls:
                    continue
                seen_frame_urls.add(frame_url.rstrip("/"))
                _check_import_cancelled(cancel_callback)
                try:
                    frame_html = frame.content()
                except Exception:
                    # A frame can detach or navigate while the page settles.
                    # Keep the rest of the document importable.
                    continue
                if frame_html and frame_html.strip():
                    rendered_documents.append({
                        "url": frame_url,
                        "html": frame_html,
                        "kind": "embedded_frame",
                    })
                for interaction_document in _capture_interactive_page_documents(
                    frame,
                    cancel_callback=cancel_callback,
                    kind_prefix="embedded_frame",
                    wait_page=page,
                    max_interactions=4,
                ):
                    interaction_document["url"] = (
                        interaction_document.get("url") or frame_url
                    )
                    rendered_documents.append(interaction_document)

            rendered_records = []
            for document in rendered_documents:
                document_html = document["html"]
                document_url = document["url"]
                try:
                    document_records = parse_website_html(
                        document_html,
                        cancel_callback=cancel_callback,
                        source_url=document_url,
                    )
                except ValueError:
                    # An iframe shell or parent page can legitimately contain
                    # no visible text while its child frame holds the PBP.
                    document_records = []
                if not document_records:
                    document_records = _parse_website_text_fallback(
                        document_html,
                        cancel_callback=cancel_callback,
                        source_url=document_url,
                    )
                for record in document_records:
                    record["source_rendered_html"] = document_html
                    record["source_frame_url"] = document_url
                    record["source_frame_kind"] = document["kind"]
                    record["source_interaction_label"] = document.get("interaction_label")
                    record["source_interaction_kind"] = document["kind"]
                    record["source_parent_page_url"] = normalized_url
                    if html is not None:
                        record["source_static_html"] = html
                document_response_metadata = (
                    _website_response_metadata(navigation_response, normalized_url)
                    if document["kind"].startswith("main_document")
                    else {
                        "requested_url": normalized_url,
                        "resolved_url": document_url,
                        "redirected": document_url != normalized_url,
                        "http_status": None,
                        "content_type": "",
                        "response_headers": {},
                    }
                )
                _update_website_record_diagnostics(
                    document_records,
                    source_url=document_url,
                    extraction_mode="rendered_html_tables" if any(
                        record.get("source_table_index") is not None for record in document_records
                    ) else "rendered_html_sections" if any(
                        record.get("record_kind") == "source_page_context" for record in document_records
                    ) else "rendered_html_text_fallback",
                    frame_kind=(
                        "main_document" if document["kind"].startswith("main_document")
                        else document["kind"]
                    ),
                    parent_page_url=normalized_url,
                    response_metadata=document_response_metadata,
                )
                for record in document_records:
                    coverage = record.setdefault("source_coverage", {})
                    coverage["interaction_kind"] = document["kind"]
                    coverage["interaction_label"] = document.get("interaction_label")
                    for field in (
                        "source_sections", "source_table_inventory",
                        "source_embedded_data_inventory", "source_pdf_page_sections",
                    ):
                        for source_item in record.get(field) or []:
                            if isinstance(source_item, dict):
                                source_item.setdefault(
                                    "source_interaction_origin",
                                    _website_record_origin(record),
                                )
                                source_item.setdefault(
                                    "source_interaction_kind", document["kind"]
                                )
                                source_item.setdefault(
                                    "source_interaction_label",
                                    document.get("interaction_label"),
                                )
                rendered_records.extend(document_records)

            # Some providers keep the visible page shell empty and load the
            # actual game feed from a public JSON endpoint. Parse those
            # responses through the same embedded-data adapter as script JSON.
            for json_index, json_document in enumerate(captured_json_documents):
                _check_import_cancelled(cancel_callback)
                try:
                    json_payload = json.loads(json_document["body"].decode("utf-8"))
                    json_html = (
                        '<html><body><script type="application/json" id="captured-game-data">'
                        + json.dumps(json_payload, ensure_ascii=False)
                        + "</script></body></html>"
                    )
                    json_records = parse_website_html(
                        json_html,
                        cancel_callback=cancel_callback,
                        source_url=json_document["url"],
                    )
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    continue
                for record in json_records:
                    record["source_extraction_method"] = "network_json_endpoint"
                    record["source_json_response_url"] = json_document["url"]
                    record["source_json_response_index"] = json_index
                    record["source_parent_page_url"] = normalized_url
                    record["source_json_content_type"] = json_document["content_type"]
                    record["source_http_status"] = json_document.get("http_status")
                    record["source_requested_url"] = json_document.get(
                        "requested_url"
                    ) or json_document["url"]
                    record["source_resolved_url"] = json_document["url"]
                    retrieval_metadata = dict(
                        json_document.get("response_metadata") or {}
                    )
                    retrieval_metadata["parent_page_url"] = normalized_url
                    retrieval_metadata["response_kind"] = "captured_json_endpoint"
                    record.setdefault("source_coverage", {})["retrieval"] = (
                        retrieval_metadata
                    )
                rendered_records.extend(json_records)

            if rendered_records:
                return _compact_repeated_source_payloads(_merge_website_record_sets(static_records, rendered_records))
            if static_records and recognizable_static_event:
                return _compact_repeated_source_payloads(static_records)
            raise ValueError(
                "The rendered page did not contain recognizable play-by-play rows."
            )
    except Exception as error:
        if isinstance(error, ImportCancelledError):
            raise
        if isinstance(error, ValueError) and not (
            static_records and recognizable_static_event
        ):
            raise
        if static_records and recognizable_static_event:
            return _mark_static_website_fallback(
                static_records,
                f"Rendered-page extraction failed; only static HTML was imported: {error}",
            )
        raise ValueError(
            "Could not read the website with either the static HTML or browser "
            f"importer: {error}"
        ) from error


def _quarter_order_value(value):
    text = _clean(value).upper().replace("QUARTER", "").replace("Q", "").strip()
    if not text:
        return None
    if text == "OT" or text.startswith("OVERTIME"):
        return 5
    match = re.match(r"^(\d+)", text)
    if not match:
        return None
    number = int(match.group(1))
    return 4 + number if "OT" in text or "OVERTIME" in text else number


def _clock_seconds_remaining(value):
    match = re.match(r"^\s*(\d{1,2}):(\d{2})(?:\.\d+)?", _clean(value))
    if not match:
        return None
    minutes, seconds = int(match.group(1)), int(match.group(2))
    if seconds > 59:
        return None
    return minutes * 60 + seconds


def _is_combined_event(description: str) -> bool:
    """Flag likely concatenated play rows without trying to split them blindly."""
    down_markers = len(re.findall(
        r"\b[1-4](?:st|nd|rd|th)\s*(?:and|&)\s*\d{1,2}\b",
        description,
        re.I,
    ))
    clock_markers = len(re.findall(r"\b\d{1,2}:[0-5]\d\b", description))
    return down_markers > 1 or clock_markers > 1


def _tokens(value: Any) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _clean(value).casefold()))


def _event_score(event: NormalizedPbpEvent, existing: Mapping[str, Any]) -> float:
    score = 0.0
    if event.quarter is not None and existing.get("quarter") is not None:
        event_quarter = _quarter_order_value(event.quarter)
        existing_quarter = _quarter_order_value(existing["quarter"])
        if event_quarter is not None and existing_quarter is not None:
            score += 2.0 if event_quarter == existing_quarter else -2.0
    if event.clock and existing.get("game_time"):
        score += 3.0 if event.clock == _clean(existing["game_time"]) else -1.0
    if event.down is not None and existing.get("down") is not None:
        score += 2.0 if int(event.down) == int(existing["down"]) else -1.0
    if event.distance is not None and existing.get("distance") is not None:
        score += 1.5 if int(event.distance) == int(existing["distance"]) else -0.5
    if event.yards_gained is not None and existing.get("yards_gained") is not None:
        score += 2.0 if int(event.yards_gained) == int(existing["yards_gained"]) else -1.0
    existing_type = _clean(existing.get("event_type")).casefold()
    if existing_type:
        score += 1.5 if existing_type == event.event_type else -1.0
    else:
        rpn = _clean(existing.get("rpn")).casefold()
        if event.event_type == EVENT_SCRIMMAGE:
            score += 0.75 if rpn in {"r", "p", "run", "pass"} else 0.0
        elif event.event_type == EVENT_NO_PLAY:
            score += 1.0 if rpn in {"n", "no play"} else 0.0
    left = _tokens(event.description)
    right = _tokens(existing.get("result_reason"))
    if left and right:
        overlap = len(left & right) / max(len(left | right), 1)
        score += overlap * 3.0
    return score


_SOURCE_DOCUMENT_FIELDS = (
    "source_rendered_html",
    "source_static_html",
    "source_html",
    "source_document_text",
    "source_visible_text",
    "source_page_text",
    "source_pdf_bytes",
    "document_text",
    "original_clipboard",
)

def _compact_repeated_source_payloads(records):
    """Keep each identical document/page blob once across its event records.

    Source locators and per-event values remain on every record. Distinct page
    and frame payloads are retained once each so archive construction can
    recover every source representation without multiplying memory use.
    """
    seen = set()
    for record in records or []:
        for field in _SOURCE_DOCUMENT_FIELDS:
            raw_values = record.get(field)
            if raw_values in (None, ""):
                continue
            values = (
                list(raw_values) if isinstance(raw_values, (list, tuple))
                else [raw_values]
            )
            retained = []
            for value in values:
                if value in (None, ""):
                    continue
                raw = (
                    bytes(value) if isinstance(value, (bytes, bytearray))
                    else str(value).encode("utf-8", errors="replace")
                )
                identity = (field, hashlib.sha256(raw).hexdigest())
                if identity not in seen:
                    seen.add(identity)
                    retained.append(value)
            if retained:
                record[field] = retained[0] if len(retained) == 1 else retained
            else:
                record.pop(field, None)
    return records

_SOURCE_DOCUMENT_RECORD_FIELDS = frozenset({
    *_SOURCE_DOCUMENT_FIELDS,
    "source_sections",
    "source_pdf_page_sections",
    "source_table_inventory",
    "source_embedded_data_inventory",
    "source_document_page_count",
    "source_pages_with_records",
    "source_pages_without_records",
})


def _source_locator(record: Mapping[str, Any]) -> dict[str, Any]:
    """Keep a compact pointer from an event to its original source location."""
    keys = (
        "source_sequence", "source_event_id", "source_page",
        "source_line_start", "source_line_end", "source_row_index",
        "source_table_index", "source_table_id", "source_record_index",
        "source_url", "source_frame_url", "source_frame_kind",
        "source_parent_page_url", "source_provider_family",
        "source_provider_label", "source_provider_kind",
        "source_extraction_mode", "source_occurrences",
    )
    return {key: record[key] for key in keys if record.get(key) is not None}


def _strip_source_document_fields(record: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively remove archived document blobs from legacy JSON payloads.

    Older imports sometimes wrapped the original source object in nested
    raw_payload objects. Flatten those wrappers while preserving non-document
    evidence, then remove document/page fields at every depth.
    """
    def clean(value):
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return [clean(item) for item in value]
        if not isinstance(value, Mapping):
            return value

        cleaned = {}
        nested_payload = value.get("raw_payload")
        for key, item in value.items():
            if key in _SOURCE_DOCUMENT_RECORD_FIELDS or key == "raw_payload":
                continue
            cleaned[key] = clean(item)

        # Preserve legacy wrapper fields without retaining the wrapper itself.
        if isinstance(nested_payload, str):
            try:
                decoded_nested = json.loads(nested_payload)
            except (TypeError, ValueError):
                decoded_nested = None
            if isinstance(decoded_nested, (Mapping, list)):
                nested_payload = decoded_nested
            else:
                cleaned.setdefault("legacy_raw_payload_text", nested_payload)
                nested_payload = None
        if isinstance(nested_payload, (Mapping, list)):
            nested = clean(nested_payload)
            if isinstance(nested, Mapping):
                for key, item in nested.items():
                    cleaned.setdefault(key, item)
            elif isinstance(nested, list):
                cleaned.setdefault("source_items", nested)
        return cleaned

    result = clean(record)
    return dict(result) if isinstance(result, Mapping) else {}


def _prepare_source_document(
    records: list[Mapping[str, Any]],
    source_type: str,
    supplied_content: bytes | str | None = None,
) -> tuple[bytes | None, str | None, dict[str, Any]]:
    """Build one source archive payload per import, never one per event."""
    metadata: dict[str, Any] = {"source_type": source_type}

    def collect_source_items(field):
        collected = {}
        for record in records:
            raw_items = record.get(field) or []
            if not isinstance(raw_items, list):
                continue
            coverage = record.get("source_coverage")
            coverage = coverage if isinstance(coverage, Mapping) else {}
            for item in raw_items:
                if not isinstance(item, Mapping):
                    continue
                state_kind = _clean(
                    item.get("source_interaction_kind")
                    or coverage.get("interaction_kind")
                )
                state_label = _clean(
                    item.get("source_interaction_label")
                    or coverage.get("interaction_label")
                )
                state_origin = _clean(
                    item.get("source_interaction_origin")
                    or _website_record_origin(record)
                )
                state = (
                    (state_origin, "base_dom", "")
                    if state_kind in {"", "main_document", "main_document_lazy_load"}
                    else (state_origin, state_kind, state_label)
                )
                if field == "source_sections":
                    key = (
                        state, item.get("source_page"), item.get("source_table_index"),
                        item.get("source_table_id"), item.get("section_type"),
                        item.get("title"), item.get("source_json_script_index"),
                        tuple(item.get("source_json_path") or ()),
                        repr(item.get("source_locator")), item.get("evidence_ref"),
                    )
                elif field == "source_table_inventory":
                    key = (
                        state, item.get("source_page"), item.get("source_table_index"),
                        item.get("source_table_id"), item.get("source_table_heading"),
                        item.get("source_table_caption"), repr(item.get("source_locator")),
                    )
                elif field == "source_embedded_data_inventory":
                    key = (
                        state, item.get("source_json_script_index"),
                        tuple(item.get("source_json_path") or ()), item.get("title"),
                        repr(item.get("source_locator")),
                    )
                else:
                    key = (
                        item.get("source_page"), item.get("section_type"),
                        item.get("stat_group"), item.get("record_kind"),
                    )
                completeness = (
                    len(item.get("rows") or []),
                    int(item.get("extracted_row_count") or item.get("row_count") or 0),
                    len(item.get("headers") or []),
                )
                candidate = dict(item)
                if state_kind:
                    candidate.setdefault("source_interaction_kind", state_kind)
                if state_label:
                    candidate.setdefault("source_interaction_label", state_label)
                if state_origin:
                    candidate.setdefault("source_interaction_origin", state_origin)
                previous = collected.get(key)
                if previous is None or completeness > previous[0]:
                    collected[key] = (completeness, candidate)
        return [item for _score, item in collected.values()]

    page_section_index = (
        collect_source_items("source_sections")
        or collect_source_items("source_pdf_page_sections")
        or None
    )
    if supplied_content is not None:
        raw = (
            supplied_content.encode("utf-8")
            if isinstance(supplied_content, str)
            else bytes(supplied_content)
        )
        metadata["capture_method"] = (
            "original_file_bytes" if source_type == "pdf"
            else "original_clipboard_text" if source_type == "clipboard"
            else "supplied_source_bytes"
        )
        if page_section_index:
            metadata["section_index"] = page_section_index
    else:
        pdf_sources = set()
        for record in records:
            raw_pdf_values = record.get("source_pdf_bytes")
            if not isinstance(raw_pdf_values, (list, tuple)):
                raw_pdf_values = [raw_pdf_values]
            for pdf_value in raw_pdf_values:
                if isinstance(pdf_value, (bytes, bytearray)) and pdf_value:
                    pdf_sources.add(bytes(pdf_value))
        if len(pdf_sources) > 1:
            raise ValueError("One website import returned conflicting original PDF documents.")
        if pdf_sources:
            raw = next(iter(pdf_sources))
            metadata["capture_method"] = "original_website_pdf_bytes"
            metadata["representations"] = ["source_pdf_bytes"]
            if page_section_index:
                metadata["section_index"] = page_section_index
            return raw, hashlib.sha256(raw).hexdigest(), metadata

        representations: dict[str, Any] = {}
        representation_aliases: dict[str, str] = {}
        seen_document_content: dict[str, str] = {}
        for field in sorted(_SOURCE_DOCUMENT_FIELDS):
            values = []
            seen_field = set()
            for record in records:
                raw_values = record.get(field)
                if not isinstance(raw_values, (list, tuple)):
                    raw_values = [raw_values]
                for value in raw_values:
                    if value is None or value == "":
                        continue
                    text_value = (
                        value.decode("utf-8", errors="replace")
                        if isinstance(value, (bytes, bytearray)) else str(value)
                    )
                    identity = hashlib.sha256(
                        text_value.encode("utf-8", errors="replace")
                    ).hexdigest()
                    if identity in seen_document_content:
                        representation_aliases[field] = seen_document_content[identity]
                        continue
                    if identity not in seen_field:
                        seen_field.add(identity)
                        seen_document_content[identity] = field
                        values.append(text_value)
            if values:
                representations[field] = values[0] if len(values) == 1 else values
        # Store the structured interpretation beside the original page inside
        # the compressed source archive, not as oversized uncompressed JSON
        # metadata and not repeated inside every event payload.
        extracted_sections = collect_source_items("source_sections")
        table_inventory = collect_source_items("source_table_inventory")
        if extracted_sections:
            representations["extracted_sections"] = json.dumps(
                extracted_sections, ensure_ascii=False, separators=(",", ":"),
            )
        if table_inventory:
            representations["table_inventory"] = json.dumps(
                table_inventory, ensure_ascii=False, separators=(",", ":"),
            )
        embedded_inventory = collect_source_items("source_embedded_data_inventory")
        if embedded_inventory:
            representations["embedded_data_inventory"] = json.dumps(
                embedded_inventory, ensure_ascii=False, separators=(",", ":"),
            )
        if not representations:
            return None, None, metadata
        raw = json.dumps(
            representations, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        metadata["capture_method"] = "document_level_extraction_snapshot"
        metadata["representations"] = sorted(representations)
        metadata["representation_aliases"] = representation_aliases
    if not raw:
        return None, None, metadata
    return raw, hashlib.sha256(raw).hexdigest(), metadata


def _verify_source_document_archive(
    compressed_content: bytes,
    content_encoding: str,
    expected_sha256: str,
    expected_original_size: int,
    expected_compressed_size: int,
) -> bytes:
    """Decompress and independently verify an archived source before compaction."""
    if content_encoding != "zlib":
        raise ValueError(
            f"Unsupported source archive encoding: {content_encoding!r}"
        )
    compressed = bytes(compressed_content or b"")
    if len(compressed) != int(expected_compressed_size):
        raise ValueError("Stored source archive compressed size does not match metadata.")
    try:
        original = zlib.decompress(compressed)
    except zlib.error as exc:
        raise ValueError("Stored source archive could not be decompressed.") from exc
    if len(original) != int(expected_original_size):
        raise ValueError("Stored source archive original size does not match metadata.")
    actual_sha256 = hashlib.sha256(original).hexdigest()
    if actual_sha256 != str(expected_sha256):
        raise ValueError("Stored source archive SHA-256 does not match metadata.")
    return original


def _event_payload(
    event: NormalizedPbpEvent,
    team_labels: Iterable[str] | None = None,
    participants: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    payload = event.to_dict()
    # The exact source is archived once at document scope. It must never be
    # nested again inside every normalized event and reconciliation proposal.
    payload.pop("raw_payload", None)
    payload["fingerprint"] = event.fingerprint
    payload["combined_event_suspected"] = _is_combined_event(event.description)
    payload["action_sequence"] = _extract_action_sequence(
        event.description, team_labels=team_labels, participants=participants
    )
    payload["sentence_structure"] = _analyze_pbp_sentence(
        event.description,
        team_labels=team_labels,
        participants=participants,
        actions=payload["action_sequence"],
    )
    return payload


_PLAYER_MENTION = re.compile(
    r"#(?P<jersey>\d{1,2})\s*(?P<name>(?:[A-Z]\.?\s*)?"
    r"[A-Z][A-Za-z'’-]+(?:\s+(?:[A-Z]\.?(?=\s)|[A-Z][A-Za-z'’-]+)){0,2})"
)



# Football phrase families are interpreted in a participant's local clause.
# They expand ordinary language recognition without treating a keyword anywhere
# in the play as proof that every mentioned player performed that action.
_PBP_ACTION_TERMS = {
    "fumble": (r"fumbled by", r"fumble by", r"fumbles?", r"lost the ball", r"loses the ball",
               r"coughs? up the ball", r"ball comes loose", r"ball is loose"),
    "forced_fumble": (r"forced fumble by", r"forced by", r"forces? (?:the )?fumble",
                      r"forced the ball loose", r"caused the fumble"),
    "recovery": (r"recovered by", r"recovery by", r"recovers? (?:the )?fumble",
                 r"recovers? the ball"),
    "interception": (r"intercepted by", r"interception by", r"picked off by",
                     r"picks? off"),
    "tackle": (r"tackled by", r"tackle by", r"brought down by",
               r"taken down by", r"stopped by", r"wrapped up by"),
    "sack": (r"sacked by", r"sack by"),
    "pass_defense": (r"pass broken up by", r"pass defended by",
                     r"knocked away by", r"breaks? up the pass"),
}


_PBP_SUBJECT_ACTION_TERMS = (
    ("forced_fumble", r"\b(?:forces? (?:the )?fumble|forced the ball loose|caused the fumble)\b"),
    ("fumble", r"\b(?:fumbles?|loses the ball|lost the ball|coughs? up the ball)\b"),
    ("recovery", r"\brecovers? (?:the )?(?:fumble|ball)\b"),
    ("interception", r"\b(?:intercepts?|picks? off)\b"),
    ("tackle", r"\b(?:tackles?|brings? down|stops?|wraps? up)\b"),
    ("sack", r"\bsacks?\b"),
    ("receiver", r"\b(?:catches?|caught|receives?|reels? in)\b"),
    ("passer", r"\b(?:passes?|throws?|threw)\b"),
    ("ball_carrier", r"\b(?:rushes?|runs?|ran|scrambles?|carries?)\b"),
    ("returner", r"\breturns?\b"),
)


def _first_pbp_subject_action(text: str) -> str | None:
    """Find the first predicate attached to a player-name subject."""
    matches = []
    for category, pattern in _PBP_SUBJECT_ACTION_TERMS:
        match = re.search(pattern, text, re.I)
        if match:
            matches.append((match.start(), category))
    return min(matches, default=(None, None))[1]


def _has_pbp_action_term(category: str, text: str) -> bool:
    """Recognize a football phrase family inside the supplied local text span."""
    return any(
        re.search(r"\b(?:" + phrase + r")\b", text, re.I)
        for phrase in _PBP_ACTION_TERMS.get(category, ())
    )


def _latest_pbp_action_term(text: str, categories) -> str | None:
    """Return the last explicit actor/action phrase in a local clause span."""
    latest = None
    latest_end = -1
    latest_length = -1
    for category in categories:
        for phrase in _PBP_ACTION_TERMS.get(category, ()):
            for match in re.finditer(r"\b(?:" + phrase + r")\b", text, re.I):
                match_length = match.end() - match.start()
                if (
                    match.end() > latest_end
                    or (match.end() == latest_end and match_length > latest_length)
                ):
                    latest = category
                    latest_end = match.end()
                    latest_length = match_length
    return latest


def _extract_action_sequence(
    description: str,
    team_labels: Iterable[str] | None = None,
    participants: list[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Represent recognizable actions in source order without splitting the play.

    The action list is stored with the normalized source event. It is an
    interpretation of the provider description, not an official stat ruling.
    """
    text = str(description or "")
    mentions = _collect_player_mentions(text, participants or [], team_labels=team_labels)
    actions: list[dict[str, Any]] = []
    for index, mention in enumerate(mentions):
        start = mention["start"]
        end = mention["end"]
        jersey = mention["jersey"]
        source_name = mention["source_name"]
        next_start = (
            mentions[index + 1]["start"]
            if index + 1 < len(mentions) else len(text)
        )
        previous_end = mentions[index - 1]["end"] if index > 0 else 0
        prefix = text[max(0, start - 100):start]
        action_prefix = text[previous_end:start].casefold()
        segment = text[end:next_start]
        role, side = _infer_participant_role(
            text, start, end, next_start, participants=participants
        )
        # These are relationships to the preceding action, not the next verb.
        if re.search(r"\bpass\s+incomplete\s+intended\s+for\s*$", action_prefix, re.I):
            role, side = "target", "offense"
        if (
            role == "interceptor"
            and re.search(r"\bintercept(?:ed|ion)\s+by\s*$", action_prefix, re.I)
            and re.search(r"\breturn(?:s|ed)?\b", segment, re.I)
        ):
            role, side = "defensive_returner", "defense"
        intended_target_match = list(re.finditer(
            r"\bintended for\b",
            text[max(0, start - 180):start],
            re.I,
        ))
        intended_target_match = intended_target_match[-1] if intended_target_match else None
        ambiguous_target = False
        target_group_id = None
        if intended_target_match and re.search(
            r"\bincomplete\b",
            text[max(0, start - 180):max(0, start - 180) + intended_target_match.start()],
            re.I,
        ):
            target_phrase_start = max(0, start - 180) + intended_target_match.end()
            clause_end_match = re.search(r"[;)]", text[target_phrase_start:])
            target_clause_end = (
                target_phrase_start + clause_end_match.start()
                if clause_end_match else len(text)
            )
            target_mentions = [
                item for item in mentions
                if target_phrase_start <= item["start"] < target_clause_end
            ]
            if mention in target_mentions:
                role, side = "target", "offense"
                if len(target_mentions) > 1:
                    target_span = text[target_mentions[0]["end"]:target_mentions[-1]["start"]]
                    ambiguous_target = bool(re.search(r"\bor\b", target_span, re.I))
                    if ambiguous_target:
                        # Keep the canonical target role; the shared group and
                        # ambiguous confidence preserve the unresolved choice.
                        target_group_id = f"intended-target-{target_phrase_start}"
        if role is None:
            continue
        subject_action = _first_pbp_subject_action(segment)
        action_type = (
            "fumble" if "fumbled by" in action_prefix else
            "lateral" if "lateral to" in action_prefix else
            {
                "forced_fumble": "forced_fumble",
                "fumble": "fumble",
                "recovery": "fumble_recovery",
                "interception": "interception",
                "tackle": "tackle",
                "sack": "sack",
                "receiver": "reception",
                "target": "intended_target",
                "target_candidate": "ambiguous_intended_target",
                "passer": "pass",
                "ball_carrier": "rush_or_ball_advance",
                "returner": "return",
            }.get(subject_action, {
                "ball_carrier": "rush_or_ball_advance",
                "passer": "pass",
                "receiver": "reception",
                "target": "intended_target",
                "target_candidate": "ambiguous_intended_target",
                "fumble_recovery": "fumble_recovery",
                "forced_fumble": "forced_fumble",
                "defensive_returner": "fumble_or_interception_return",
                "lateral_receiver": "lateral_reception",
                "lateral_passer": "lateral",
                "tackler": "tackle",
                "assisted_tackler": "assisted_tackle",
                "sack_player": "sack",
                "pass_defender": "pass_breakup",
                "interceptor": "interception",
                "kick_blocker": "blocked_kick",
                "kick_recovery": "blocked_kick_recovery",
                "kickoff_kicker": "kickoff",
                "kick_returner": "kick_return",
                "punt_returner": "punt_return",
                "punter": "punt",
                "kicker": "kick_attempt",
                "returner": "return",
            }.get(role, role))
        )
        subject_action_roles = {
            "forced_fumble": {"forced_fumble"},
            "fumble": {"ball_carrier"},
            "recovery": {"fumble_recovery"},
            "interception": {"interceptor", "defensive_returner"},
            "tackle": {"tackler"},
            "sack": {"sack_player"},
            "receiver": {"receiver"},
            "passer": {"passer"},
            "ball_carrier": {"ball_carrier"},
            "returner": {
                "returner", "kick_returner", "punt_returner",
                "defensive_returner",
            },
        }
        if subject_action and role in subject_action_roles.get(subject_action, set()):
            action_type = {
                "forced_fumble": "forced_fumble",
                "fumble": "fumble",
                "recovery": "fumble_recovery",
                "interception": "interception",
                "tackle": "tackle",
                "sack": "sack",
                "receiver": "reception",
                "passer": "pass",
                "ball_carrier": "rush_or_ball_advance",
                "returner": {
                    "kick_returner": "kick_return",
                    "punt_returner": "punt_return",
                    "defensive_returner": "fumble_or_interception_return",
                }.get(role, "return"),
            }[subject_action]
        yard_match = re.search(
            r"\b(?:return(?:ed)?\s+)?for\s+(-?\d+)\s+yards?\b|"
            r"\breturn(?:ed)?\s+(-?\d+)\s+yards?\b",
            segment,
            re.I,
        )
        yards = (
            yard_match.group(1) or yard_match.group(2)
            if yard_match else None
        )
        spot_match = re.search(
            r"\b(?:at|to)\s+(?:the\s+)?([A-Z]{2,5}\s*\d{1,2})\b",
            segment,
            re.I,
        )
        reference = text[start:end]
        interception_prefix = _has_pbp_action_term("interception", action_prefix)
        if role == "defensive_returner" and interception_prefix:
            actions.append({
                "action_sequence": len(actions) + 1,
                "action_type": "interception",
                "participant_reference": reference,
                "jersey_number": jersey,
                "source_player_name": source_name,
                "source_mention_start": start,
                "participant_role": "interceptor",
                "side_of_ball": "defense",
                "yards": None,
                "field_position": None,
                "source_context_before": _clean(prefix),
                "source_context_after": _clean(segment[:180]),
                "_source_offset": start - 1,
            })
        actions.append({
            "action_sequence": len(actions) + 1,
            "action_type": (
                "lateral_reception"
                if role == "lateral_receiver" and "lateral to" in action_prefix
                else action_type
            ),
            "participant_reference": reference,
            "jersey_number": jersey,
            "source_player_name": source_name,
            "source_mention_start": start,
            "participant_role": role,
            "side_of_ball": side,
            "role_evidence": (
                "source_intended_target_phrase"
                if role in {"target", "target_candidate"}
                else "trailing_parenthetical_defender_group"
                if _is_parenthetical_tackle_inference(text, start, end, role)
                else "source_action_phrase_or_subject_predicate"
            ),
            "role_confidence": (
                "ambiguous"
                if ambiguous_target
                else "explicit"
                if role == "target"
                else "inferred"
                if _is_parenthetical_tackle_inference(text, start, end, role)
                else "explicit_or_contextual"
            ),
            "ambiguity_group_id": target_group_id,
            "yards": int(yards) if yards is not None else None,
            "field_position": re.sub(r"\s+", "", spot_match.group(1).upper()) if spot_match else None,
            "source_context_before": _clean(prefix),
            "source_context_after": _clean(segment[:240]),
            "_source_offset": start,
        })
        post_catch_match = (
            re.search(
                r"\b(?:after the catch|after reception|and then runs?|and runs?|"
                r"then runs?|turns? upfield|races? after the catch)\b",
                segment,
                re.I,
            )
            if role == "receiver" else None
        )
        if post_catch_match:
            actions.append({
                "action_sequence": len(actions) + 1,
                "action_type": "post_catch_advance",
                "participant_reference": reference,
                "jersey_number": jersey,
                "source_player_name": source_name,
                "source_mention_start": start,
                "participant_role": "ball_carrier",
                "side_of_ball": "offense",
                "role_evidence": "receiver_post_catch_action_phrase",
                "role_confidence": "explicit",
                # Whole-play passing yards are not yards-after-catch.
                # Preserve the carrier action without inventing a separate gain.
                "yards": None,
                "field_position": re.sub(r"\s+", "", spot_match.group(1).upper()) if spot_match else None,
                "source_context_before": _clean(prefix),
                "source_context_after": _clean(segment[post_catch_match.start():post_catch_match.start()+180]),
                "_source_offset": end + post_catch_match.start(),
            })
        lateral_match = re.search(r"\blateral\s+to\b", segment, re.I)
        if lateral_match and role in {"defensive_returner", "returner"}:
            actions.append({
                "action_sequence": len(actions) + 1,
                "action_type": "lateral",
                "participant_reference": reference,
                "jersey_number": jersey,
                "source_player_name": source_name,
                "source_mention_start": start,
                "participant_role": "lateral_passer",
                "side_of_ball": side,
                "yards": None,
                "field_position": None,
                "source_context_before": _clean(prefix),
                "source_context_after": _clean(segment[lateral_match.start():lateral_match.start()+180]),
                "_source_offset": end + lateral_match.start(),
            })
    # Preserve explicit action markers even when a provider omits a named actor.
    marker_patterns = (
        (
            "blocked_kick",
            r"\b(?:punt|field goal|kickoff|extra point|PAT|kick)\b[^.;]{0,80}\bblocked\b"
            r"|\bblocked\b[^.;]{0,80}\b(?:punt|field goal|kickoff|extra point|PAT|kick)\b",
        ),
        ("fumble", r"\b(?:fumbled by|fumble by|loses the ball|lost the ball|coughs? up the ball|ball comes loose)\b"),
        ("forced_fumble", r"\b(?:forced fumble by|forced by|forces? (?:the )?fumble)\b"),
        ("fumble_recovery", r"\b(?:recovered by|recovery by)\b"),
        ("lateral", r"\blateral to\b"),
    )
    for action_type, pattern in marker_patterns:
        for match in re.finditer(pattern, text, re.I):
            marker_action_type = action_type
            if action_type == "fumble_recovery":
                preceding_context = text[max(0, match.start() - 180):match.start()].casefold()
                if (
                    "fumbled by" not in preceding_context
                    and "blocked" in preceding_context
                    and re.search(
                        r"\b(?:punt|field goal|kickoff|extra point|PAT)\b",
                        preceding_context, re.I,
                    )
                ):
                    marker_action_type = "blocked_kick_recovery"
            nearby_recovery_actions = [
                item for item in actions
                if abs(item.get("_source_offset", len(text)) - match.start()) <= 45
                and item.get("participant_role") in {
                    "fumble_recovery", "kick_recovery",
                }
            ]
            if nearby_recovery_actions:
                # The player mention is the attributed recovery. Upgrade its
                # event type when the source makes clear this was a blocked
                # kick; do not add a second unattributed recovery event.
                if marker_action_type == "blocked_kick_recovery":
                    nearby_recovery_actions[0]["action_type"] = marker_action_type
                continue
            if not any(
                item["action_type"] == marker_action_type
                and abs(item.get("_source_offset", len(text)) - match.start()) <= 100
                for item in actions
            ):
                actions.append({
                    "action_sequence": 0,
                    "action_type": marker_action_type,
                    "participant_reference": None,
                    "jersey_number": None,
                    "source_player_name": None,
                    "participant_role": None,
                    "side_of_ball": "unknown",
                    "yards": None,
                    "field_position": None,
                    "source_context_before": _clean(text[max(0, match.start()-100):match.start()]),
                    "source_context_after": _clean(text[match.start():match.start()+180]),
                    "_source_offset": match.start(),
                })
    actions.sort(key=lambda item: item.pop("_source_offset", len(text)))
    for sequence, action in enumerate(actions, start=1):
        action["action_sequence"] = sequence
    return actions



def _is_parenthetical_tackle_inference(
    description: str, start: int, end: int, role: str | None
) -> bool:
    if role not in {"tackler", "assisted_tackler"}:
        return False
    prefix = description[max(0, start - 140):start]
    if _has_pbp_action_term("tackle", prefix):
        return False
    opening = description.rfind("(", 0, start)
    closing = description.find(")", opening) if opening >= 0 else -1
    return opening >= 0 and closing >= end


def _infer_participant_role(
    description: str,
    start: int,
    end: int,
    context_end: int | None = None,
    participants: list[Mapping[str, Any]] | None = None,
):
    raw_prefix = description[max(0, start - 100):start].casefold()
    # Use all recognized player references, not only jersey-tagged references,
    # so action verbs do not leak across unnumbered names.
    prior_mentions = _collect_player_mentions(description[:start], participants or [])
    prefix = (
        description[prior_mentions[-1]["end"]:start].casefold()
        if prior_mentions else raw_prefix
    )
    suffix = description[end:context_end].casefold() if context_end is not None else description[end:end + 60].casefold()
    # Many official play books omit "tackled by" and put the defender list
    # in trailing parentheses after a completed rush/pass result:
    # "... rush for 8 yards (#19 Defender; #47 Defender)". Read that layout
    # as a tackle group, while leaving incomplete/intercepted passes alone.
    open_parenthesis = description.rfind("(", 0, start)
    close_parenthesis = (
        description.find(")", open_parenthesis)
        if open_parenthesis >= 0 else -1
    )
    if open_parenthesis >= 0 and close_parenthesis >= end:
        # Restrict the trailing defender group to the most recent action
        # clause. Looking at the entire play would let an earlier sack
        # misclassify the tacklers after a later fumble return.
        preceding_text = description[:open_parenthesis]
        action_starts = list(re.finditer(
            r"\b(?:rush(?:es|ed)?|run(?:s|ning)?|pass(?:es|ed)?|"
            r"sacked?|return(?:ed)?|punt(?:s|ed)?|kickoff|"
            r"fumble(?:s|d)?|intercept(?:ed|ion)|recovered)\b",
            preceding_text,
            re.I,
        ))
        local_action_start = (
            action_starts[-1].start()
            if action_starts else max(0, open_parenthesis - 180)
        )
        play_text_before_group = preceding_text[local_action_start:].casefold()
        if re.search(r"\bsacked?\b", play_text_before_group, re.I):
            if prior_mentions and prior_mentions[-1]["start"] > open_parenthesis:
                prior_role, _prior_side = _infer_participant_role(
                    description,
                    prior_mentions[-1]["start"],
                    prior_mentions[-1]["end"],
                    start,
                    participants=participants,
                )
                if prior_role in {"sack_player", "assisted_tackler"}:
                    return "assisted_tackler", "defense"
            return "sack_player", "defense"
        if (
            re.search(
                r"\b(?:rush(?:es|ed)?|run(?:s|ning)?|pass complete|"
                r"caught|reception|return(?:ed)?)\b",
                play_text_before_group, re.I,
            )
            and not re.search(r"\b(?:incomplete|intercept(?:ed|ion))\b", play_text_before_group, re.I)
        ):
            if prior_mentions and prior_mentions[-1]["start"] > open_parenthesis:
                prior_role, _prior_side = _infer_participant_role(
                    description,
                    prior_mentions[-1]["start"],
                    prior_mentions[-1]["end"],
                    start,
                    participants=participants,
                )
                if prior_role in {"tackler", "assisted_tackler"}:
                    return "assisted_tackler", "defense"
            return "tackler", "defense"

    # A provider may list multiple defenders after one "tackled by" phrase,
    # separated only by commas, semicolons, or "and". Carry the relationship
    # across that list, but only when the intervening text contains no new
    # action phrase. The first defender is the primary tackler; later names
    # are assisted tacklers.
    if prior_mentions:
        prior = prior_mentions[-1]
        separator = description[prior["end"]:start]
        if re.fullmatch(r"[\s,;/&]*(?:and)?[\s,;/&]*", separator, re.I):
            prior_role, _prior_side = _infer_participant_role(
                description, prior["start"], prior["end"], start,
                participants=participants,
            )
            if prior_role in {"tackler", "assisted_tackler"}:
                return "assisted_tackler", "defense"
            if prior_role in {"pass_defender", "sack_player"}:
                return prior_role, "defense"

    # Resolve the action associated with this specific player mention.
    # A player can appear multiple times in one play (carrier, recovery,
    # returner, lateral passer), so later actions must take precedence over
    # older recovery markers elsewhere in the description.
    # A return belongs to the player locally associated with the recovery or
    # interception, not to every earlier player in a description that happens
    # to contain a later return. Require an actor-specific recovery/pick marker
    # immediately before this mention. This is sentence reading, not a global
    # keyword bag.
    jersey_match = re.search(r"#(\d{1,2})", description[start:end])
    prior_recovery_for_same_player = bool(
        jersey_match and re.search(
            r"\b(?:recovered by|intercepted by|interception by)\b"
            r"[^#]{0,80}#" + re.escape(jersey_match.group(1)) + r"\b",
            description[max(0, start - 220):start], re.I,
        )
    )
    if "return" in suffix and (
        _has_pbp_action_term("interception", prefix)
        or prior_recovery_for_same_player
    ):
        return "defensive_returner", "defense"
    if "lateral to" in prefix:
        lateral_side = (
            "unknown"
            if "fumble" in description.casefold() and "return" in description.casefold()
            else "offense"
        )
        return "lateral_receiver", lateral_side

    # A completed pass explicitly directed to this player establishes the
    # receiver role even when the same clause also describes a later run.
    if re.search(
        r"\b(?:complete(?:d)?\s+to|caught\s+by|reception\s+by)\s*$",
        prefix,
        re.I,
    ):
        return "receiver", "offense"

    # Also read active-voice provider sentences where the player is the
    # grammatical subject and the action follows the name (e.g. "Smith
    # fumbles", "Jones recovers the ball", or "Williams intercepts").
    subject_action = _first_pbp_subject_action(suffix)
    if subject_action == "forced_fumble":
        return "forced_fumble", "defense"
    if subject_action == "fumble":
        return "ball_carrier", "offense"
    if subject_action == "recovery":
        return "fumble_recovery", "unknown"
    if subject_action == "interception":
        return "interceptor", "defense"
    if subject_action == "tackle":
        return "tackler", "defense"
    if subject_action == "sack":
        return "sack_player", "defense"
    if subject_action == "receiver":
        return "receiver", "offense"
    if subject_action == "passer":
        return "passer", "offense"
    if subject_action == "ball_carrier":
        return "ball_carrier", "offense"
    if subject_action == "returner":
        if re.search(r"\b(?:punt|punts|punted|punter)\b", description, re.I):
            return "punt_returner", "special_teams"
        if re.search(r"\b(?:kickoff|kicks off|kicked off)\b", description, re.I):
            return "kick_returner", "special_teams"
        return "returner", "special_teams"

    # The role-specific prefix is bounded by the prior player mention.
    # When multiple action phrases occur before this player, the last one is
    # the actor relationship being described (e.g. "loses the ball, recovered
    # by #21" assigns recovery to #21, not the earlier fumble to #21).
    latest_actor_action = _latest_pbp_action_term(
        prefix, ("fumble", "forced_fumble", "recovery")
    )
    if latest_actor_action == "forced_fumble":
        return "forced_fumble", "defense"
    if latest_actor_action == "recovery":
        recovery_context = description[max(0, start - 180):start].casefold()
        last_blocked = recovery_context.rfind("blocked")
        last_fumble = max(
            recovery_context.rfind("fumbled by"),
            recovery_context.rfind("fumble by"),
        )
        if (
            last_blocked >= 0
            and last_blocked > last_fumble
            and re.search(
                r"\b(?:punt|field goal|kickoff|extra point|PAT)\b",
                recovery_context[:last_blocked],
                re.I,
            )
        ):
            return "kick_recovery", "special_teams"
        return "fumble_recovery", "unknown"
    if latest_actor_action == "fumble":
        return "ball_carrier", "offense"

    if re.search(r"\bblocked by\b", prefix):
        if re.search(
            r"\b(?:punt|field goal|kickoff|extra point|PAT)\b",
            description, re.I,
        ):
            return "kick_blocker", "defense"
        return "blocker", "unknown"
    if _has_pbp_action_term("interception", prefix):
        return "interceptor", "defense"
    if _has_pbp_action_term("sack", prefix):
        return "sack_player", "defense"
    if "assisted by" in prefix:
        return "assisted_tackler", "defense"
    if _has_pbp_action_term("pass_defense", prefix):
        return "pass_defender", "defense"
    if _has_pbp_action_term("tackle", prefix):
        return "tackler", "defense"
    if "field goal" in suffix or "extra point" in suffix:
        return "kicker", "special_teams"
    if (
        re.search(r"\b(?:kickoff|kicks off|kicked off)\s+by\s*$", prefix)
        or re.search(r"\b(?:kickoff|kicks off|kicked off)\b", suffix)
    ):
        return "kickoff_kicker", "special_teams"
    if (
        re.search(r"\bpunt(?:er)?\s+by\s*$", prefix)
        or re.search(r"\b(?:punt|punts|punting|punter)\b", suffix)
    ):
        return "punter", "special_teams"
    if "long snapper" in prefix:
        return "long_snapper", "special_teams"
    if "holder" in prefix:
        return "holder", "special_teams"
    if "lateral" in prefix and "to" in suffix:
        return "lateral_passer", "offense"
    if (
        "caught by" in prefix
        or "reception by" in prefix
        or re.search(
            r"\b(?:complete(?:d)?\s+(?:(?:short|deep)\s+)?"
            r"(?:left|middle|right)\s+to|complete(?:d)?\s+to|"
            r"pass\s+to|intended\s+for|targeted\s+to)\s*$",
            prefix,
        )
    ):
        return "receiver", "offense"
    if "pass" in suffix and not re.search(r"\b(?:incomplete|complete)\b", suffix):
        return "passer", "offense"
    if re.search(r"\bsacked?\b", suffix):
        return "passer", "offense"
    if re.search(r"\b(?:rush|rushed|run|ran|scramble)\b", suffix):
        return "ball_carrier", "offense"
    if "return" in prefix or "return" in suffix:
        if re.search(r"\b(?:punt|punts|punted|punter)\b", description, re.I):
            return "punt_returner", "special_teams"
        if re.search(r"\b(?:kickoff|kicks off|kicked off)\b", description, re.I):
            return "kick_returner", "special_teams"
        return "returner", "special_teams"
    if re.search(r"\b(?:pass|incomplete|complete)\b", suffix):
        return "passer", "offense"
    return None, "unknown"


def _analyze_pbp_sentence(
    description: str,
    team_labels: Iterable[str] | None = None,
    participants: list[Mapping[str, Any]] | None = None,
    actions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Capture sentence structure and transition evidence without guessing stats.

    The source row remains one play. This layer records who appears to initiate
    it, the ordered participant actions, terminal field position/defenders, and
    whether the wording indicates a dead ball or possible possession transition.
    """
    text = str(description or "")
    actions = actions if actions is not None else _extract_action_sequence(
        text, team_labels=team_labels, participants=participants
    )
    player_actions = [
        item for item in actions
        if item.get("jersey_number") is not None
        or item.get("source_player_name")
    ]
    primary = next(
        (
            item for item in player_actions
            if item.get("participant_role") in {
                "ball_carrier", "passer", "receiver", "returner",
                "defensive_returner", "kickoff_kicker", "kick_returner",
                "punt_returner", "punter", "kicker",
            }
        ),
        player_actions[0] if player_actions else None,
    )

    spots = list(re.finditer(
        r"\b(?:at|to)\s+(?:the\s+)?([A-Z]{2,5}\s*\d{1,2})\b",
        text,
        re.I,
    ))
    # Preserve connective language that separates actions. A separator is
    # evidence about sequence/possession/dead-ball structure, not proof that a
    # source row should be split into multiple plays.
    separator_patterns = (
        ("fumble", r"\bfumbled? by\b|\bloses? the ball\b|\blost the ball\b"),
        ("forced_fumble", r"\bforced(?: fumble)? by\b|\bforces? (?:the )?fumble\b"),
        ("recovery", r"\brecovered by\b|\brecovery by\b"),
        ("interception", r"\bintercepted by\b|\bpicked off by\b"),
        ("lateral_transfer", r"\blateral to\b"),
        ("sequential_action", r"\bthen\b|\bafter which\b"),
        ("possession_change", r"\bturnover on downs\b"),
        ("kick_transition", r"\b(?:punt(?:s|ed)?|kickoff|kicks off|kicked off)\b"),
        ("nullified_play", r"\bno play\b"),
        ("dead_ball", r"\bend of play\b|\bplay ends?\b|\bwhistle(?:d)?\b"),
        ("scoring_terminal", r"\btouchdown\b|\bfield goal is good\b"),
    )
    separators = []
    for separator_type, pattern in separator_patterns:
        for match in re.finditer(pattern, text, re.I):
            separators.append({
                "type": separator_type,
                "text": _clean(match.group(0)),
                "source_offset": match.start(),
            })
    separators.sort(key=lambda item: (item["source_offset"], item["type"]))

    terminal_spot = (
        re.sub(r"\s+", "", spots[-1].group(1).upper())
        if spots else None
    )

    transition_evidence = []
    transition_patterns = (
        ("interception", r"\b(?:intercepted by|picked off by|interception by)\b", "explicit"),
        ("turnover_on_downs", r"\bturnover on downs\b", "explicit"),
        ("fumble_recovery", r"\b(?:fumble by|fumbled by|fumble recovered by|recovered by)\b", "requires_team_comparison"),
        ("punt", r"\b(?:punt|punts|punted)\b", "next_drive_expected"),
        ("kickoff", r"\b(?:kickoff|kicks off|kicked off)\b", "next_drive_expected"),
    )
    for reason, pattern, confidence in transition_patterns:
        for match in re.finditer(pattern, text, re.I):
            transition_evidence.append({
                "reason": reason,
                "evidence": _clean(match.group(0)),
                "source_offset": match.start(),
                "confidence": confidence,
            })
    transition_evidence.sort(key=lambda item: item["source_offset"])

    stopper_patterns = (
        ("no_play", r"\bno play\b"),
        ("incomplete_pass", r"\bpass incomplete|\bincomplete pass\b"),
        ("touchdown", r"\btouchdown\b"),
        ("out_of_bounds", r"\bout of bounds|\bstepped out\b"),
        ("tackle", r"\btackled by|\bbrought down by|\btaken down by\b"),
        ("downed", r"\bdowned at\b"),
        ("end_of_play", r"\bend of play\b|\bplay ends?\b"),
        ("whistle", r"\bwhistle(?:d)?\b"),
    )
    stoppers = []
    for stopper_type, pattern in stopper_patterns:
        for match in re.finditer(pattern, text, re.I):
            stoppers.append({
                "type": stopper_type,
                "evidence": _clean(match.group(0)),
                "source_offset": match.start(),
            })
    stoppers.sort(key=lambda item: item["source_offset"])

    terminal_defender_roles = {"tackler", "assisted_tackler"}
    terminal_indices = [
        index for index, item in enumerate(player_actions)
        if item.get("participant_role") in terminal_defender_roles
    ]
    if terminal_indices:
        # Prefer the final tackle group over earlier action defenders such as
        # a sack participant when a play continues into a fumble/return.
        last_terminal_index = terminal_indices[-1]
        first_terminal_index = last_terminal_index
        while (
            first_terminal_index > 0
            and player_actions[first_terminal_index - 1].get("participant_role")
            in terminal_defender_roles
        ):
            first_terminal_index -= 1
        terminal_group = player_actions[first_terminal_index:last_terminal_index + 1]
    else:
        sack_indices = [
            index for index, item in enumerate(player_actions)
            if item.get("participant_role") == "sack_player"
        ]
        terminal_group = (
            [player_actions[sack_indices[-1]]]
            if sack_indices else []
        )
    terminal_defenders = [
        {
            "jersey_number": item.get("jersey_number"),
            "source_player_name": item.get("source_player_name"),
            "role": item.get("participant_role"),
        }
        for item in terminal_group
    ]
    possession_change = (
        "explicit"
        if any(item["confidence"] == "explicit" for item in transition_evidence)
        else "requires_team_comparison"
        if any(item["confidence"] == "requires_team_comparison" for item in transition_evidence)
        else "next_drive_expected"
        if any(item["confidence"] == "next_drive_expected" for item in transition_evidence)
        else "none_detected"
    )
    return {
        "primary_subject": (
            {
                "jersey_number": primary.get("jersey_number"),
                "source_player_name": primary.get("source_player_name"),
                "role": primary.get("participant_role"),
                "side_of_ball": primary.get("side_of_ball"),
            }
            if primary else None
        ),
        "ordered_action_count": len(actions),
        "terminal_field_position": terminal_spot,
        "terminal_defenders": terminal_defenders,
        "separators": separators,
        "play_stoppers": stoppers,
        "possession_transition": possession_change,
        "possession_transition_evidence": transition_evidence,
        "interpretation_status": (
            "needs_team_context"
            if possession_change == "requires_team_comparison"
            else "source_evidence_only"
        ),
    }


def _name_matches(source_name: str, participant: Mapping[str, Any]) -> bool:
    source = re.sub(r"[^a-z]", "", _clean(source_name).casefold())
    full = re.sub(r"[^a-z]", "", _clean(participant.get("full_name")).casefold())
    if source and source == full:
        return True

    # Preferred names and globally verified aliases are explicit identity
    # evidence. Provider-scoped or pending aliases are not loaded into this
    # participant context by _load_game_participants.
    aliases = participant.get("aliases") or []
    if isinstance(aliases, (str, Mapping)):
        aliases = [aliases]
    alias_values = [
        participant.get("preferred_name"),
        participant.get("display_name"),
        *aliases,
    ]
    for alias in alias_values:
        if isinstance(alias, Mapping):
            alias = alias.get("name") or alias.get("alias") or alias.get("value")
        alias_key = re.sub(r"[^a-z]", "", _clean(alias).casefold())
        if source and alias_key and source == alias_key:
            return True

    # Support provider notation "Last,First" and shortened first-name
    # fragments only when the surname matches and the fragment is distinctive.
    if "," in _clean(source_name):
        source_last, source_first = (
            part.strip().casefold()
            for part in _clean(source_name).split(",", 1)
        )
        player_first = _clean(participant.get("first_name")).casefold()
        player_last = _clean(participant.get("last_name")).casefold()
        if not player_first or not player_last:
            player_parts = _clean(participant.get("full_name")).split()
            if len(player_parts) >= 2:
                player_first = player_first or player_parts[0].casefold()
                player_last = player_last or player_parts[-1].casefold()
        source_last_key = re.sub(r"[^a-z]", "", source_last)
        player_last_key = re.sub(r"[^a-z]", "", player_last)
        source_first_key = re.sub(r"[^a-z]", "", source_first)
        player_first_key = re.sub(r"[^a-z]", "", player_first)
        if (
            source_last_key == player_last_key
            and source_first_key
            and (
                source_first_key == player_first_key
                or (
                    len(source_first_key) >= 3
                    and player_first_key.startswith(source_first_key)
                )
            )
        ):
            return True

    initial_surname = re.fullmatch(
        r"([a-z])\.?\s*([a-z'-]+)",
        _clean(source_name).casefold(),
    )
    if initial_surname:
        initial, surname = initial_surname.groups()
        first = re.sub(r"[^a-z]", "", _clean(participant.get("first_name")).casefold())
        last = re.sub(r"[^a-z]", "", _clean(participant.get("last_name")).casefold())
        return bool(first and last and first[0] == initial and last == surname)

    source_parts = _tokens(source_name)
    player_parts = _tokens(participant.get("full_name"))
    if len(source_parts) >= 2 and source_parts.issubset(player_parts):
        return True
    source_ordered = re.findall(r"[a-z0-9]+", _clean(source_name).casefold())
    player_ordered = re.findall(
        r"[a-z0-9]+", _clean(participant.get("full_name")).casefold()
    )
    if len(source_ordered) >= 3 and len(player_ordered) >= 2:
        source_first = source_ordered[0]
        player_first = player_ordered[0]
        first_matches = (
            source_first == player_first
            or (len(source_first) == 1 and player_first.startswith(source_first))
        )
        middle_initials_only = all(
            len(part) == 1 for part in source_ordered[1:-1]
        )
        return bool(
            first_matches
            and middle_initials_only
            and source_ordered[-1] == player_ordered[-1]
        )
    return False


def _source_names_compatible(first_name: str, second_name: str) -> bool:
    """Compare provider full names and initial-plus-surname variants safely."""
    first_parts = _clean(first_name).split()
    second_parts = _clean(second_name).split()

    def identity_record(value):
        parts = _clean(value).split()
        if len(parts) >= 2:
            return {
                "full_name": value,
                "first_name": parts[0].replace(".", ""),
                "last_name": parts[-1],
            }
        return {"full_name": value, "first_name": None, "last_name": None}

    return (
        _name_matches(first_name, identity_record(second_name))
        or _name_matches(second_name, identity_record(first_name))
        or (
            len(first_parts) >= 2
            and len(second_parts) >= 2
            and first_parts[-1].casefold() == second_parts[-1].casefold()
            and first_parts[0][:1].casefold() == second_parts[0][:1].casefold()
        )
    )


def _load_game_participants(cur, organization_id: int, game_id: int):
    cur.execute(
        """
        SELECT
            gp.id AS participation_id,
            gp.player_id,
            gp.team_id,
            gp.jersey_number_snapshot,
            p.full_name,
            p.first_name,
            p.middle_name,
            p.last_name,
            p.suffix,
            p.preferred_name,
            t.name AS team_name
        FROM game_player_participation gp
        JOIN players p
          ON p.id = gp.player_id
         AND p.organization_id = gp.organization_id
        JOIN teams t
          ON t.id = gp.team_id
         AND t.organization_id = gp.organization_id
        WHERE gp.organization_id = %s
          AND gp.game_id = %s
        ORDER BY gp.team_id, gp.jersey_number_snapshot, p.full_name
        """,
        (organization_id, game_id),
    )
    columns = [column.name for column in cur.description]
    participants = [dict(zip(columns, row)) for row in cur.fetchall()]
    cur.execute(
        """
        SELECT
            p.id, p.full_name, p.first_name, p.middle_name,
            p.last_name, p.suffix, p.preferred_name
        FROM players p
        JOIN games g
          ON g.organization_id = p.organization_id
         AND g.id = %s
        WHERE p.organization_id = %s
          AND p.archived_at IS NULL
          AND NOT EXISTS (
              SELECT 1
              FROM game_player_participation gp
              WHERE gp.organization_id = p.organization_id
                AND gp.game_id = g.id
                AND gp.player_id = p.id
          )
          AND g.season IS NOT NULL
          AND NOT EXISTS (
              SELECT 1
              FROM roster_memberships rm
              JOIN team_rosters tr
                ON tr.id = rm.roster_id
               AND tr.organization_id = rm.organization_id
              WHERE rm.organization_id = p.organization_id
                AND rm.player_id = p.id
                AND rm.archived_at IS NULL
                AND tr.season = g.season
                AND tr.team_id IS DISTINCT FROM g.home_team_id
                AND tr.team_id IS DISTINCT FROM g.away_team_id
          )
        ORDER BY p.id
        """,
        (game_id, organization_id),
    )
    for (
        player_id, full_name, first_name, middle_name,
        last_name, suffix, preferred_name,
    ) in cur.fetchall():
        participants.append({
            "participation_id": None,
            "player_id": player_id,
            "team_id": None,
            "jersey_number_snapshot": None,
            "full_name": full_name,
            "first_name": first_name,
            "middle_name": middle_name,
            "last_name": last_name,
            "suffix": suffix,
            "preferred_name": preferred_name,
            "team_name": None,
            "identity_only": True,
        })
    # Only organization-wide verified aliases are safe to use without a
    # provider/data-source selector. Pending and provider-scoped aliases must
    # never silently become global identity matches.
    cur.execute(
        """
        SELECT player_id, alias_value
        FROM player_identity_aliases
        WHERE organization_id = %s
          AND alias_type = 'name'
          AND verification_status = 'verified'
          AND data_source_id IS NULL
        ORDER BY player_id, alias_value
        """,
        (organization_id,),
    )
    aliases_by_player = {}
    for player_id, alias_value in cur.fetchall():
        aliases_by_player.setdefault(player_id, []).append(alias_value)
    for participant in participants:
        participant["aliases"] = aliases_by_player.get(
            participant.get("player_id"), []
        )
    return participants


def _load_game_team_context(cur, organization_id: int, game_id: int):
    cur.execute(
        """
        SELECT t.id, t.name, COALESCE(t.abbreviation, ''),
               g.home_team_id, g.away_team_id
        FROM games g
        JOIN teams t
          ON t.organization_id = g.organization_id
         AND t.id IN (g.home_team_id, g.away_team_id)
        WHERE g.organization_id = %s AND g.id = %s
        ORDER BY CASE WHEN t.id = g.home_team_id THEN 0 ELSE 1 END
        """,
        (organization_id, game_id),
    )
    teams = []
    for team_id, name, abbreviation, home_team_id, away_team_id in cur.fetchall():
        cur.execute(
            """
            SELECT alias
            FROM team_aliases
            WHERE organization_id = %s
              AND team_id = %s
            ORDER BY alias
            """,
            (organization_id, team_id),
        )
        aliases = [row[0] for row in cur.fetchall()]
        teams.append({
            "id": team_id,
            "name": name,
            "abbreviation": abbreviation,
            "aliases": aliases,
            "game_role": (
                "home" if team_id == home_team_id
                else "away" if team_id == away_team_id
                else None
            ),
        })
    return teams


def _opponent_team_id(team_id: int | None, teams: list[Mapping[str, Any]]):
    if team_id is None:
        return None
    other_ids = [item["id"] for item in teams if item["id"] != team_id]
    return other_ids[0] if len(other_ids) == 1 else None


def _detect_source_team_prefix(description: str, teams: list[Mapping[str, Any]]):
    """Recognize a team explicitly labeling the start of a source play row."""
    text = str(description or "")
    for team in teams:
        values = [team.get("name"), team.get("abbreviation"), *(team.get("aliases") or [])]
        for value in values:
            alias = _clean(value)
            if not alias:
                continue
            pattern = (
                r"^\s*" + re.escape(alias)
                + r"\s*(?::|\||—|-)?\s+"
                + r"(?=(?:[1-4](?:st|nd|rd|th)\b|Q[1-4]\b|#\d{1,2}\b|"
                  r"\d{1,2}:[0-5]\d\b))"
            )
            if re.search(pattern, text, re.I):
                return team
    return None


def _infer_event_possession_team(
    cur,
    organization_id: int,
    game_id: int,
    event: NormalizedPbpEvent,
    candidates: list[dict[str, Any]],
    teams: list[Mapping[str, Any]],
):
    team_ids = [item["id"] for item in teams]
    explicit_name = event.possession_team_name
    if not explicit_name:
        prefixed_team = _detect_source_team_prefix(event.description, teams)
        explicit_name = prefixed_team["name"] if prefixed_team else None
    if explicit_name:
        resolution = resolve_team(
            cur, organization_id, explicit_name, allowed_team_ids=team_ids
        )
        if resolution["status"] == "matched":
            return resolution["team_id"], "source_explicit"
        if resolution["status"] == "ambiguous":
            return None, "ambiguous_source_team"

    # A matched offensive player establishes possession; a matched defender
    # establishes the opposite team's possession. Conflicting evidence stays
    # unassigned rather than guessing from home/away or field position.
    evidence = set()
    for candidate in candidates:
        team_id = candidate.get("team_id")
        if team_id not in team_ids or candidate.get("match_status") not in {
            "matched", "confirmed"
        }:
            continue
        side = candidate.get("side_of_ball")
        if side == "offense":
            evidence.add(team_id)
        elif side == "defense":
            opponent = _opponent_team_id(team_id, teams)
            if opponent is not None:
                evidence.add(opponent)

    if len(evidence) == 1:
        return next(iter(evidence)), "roster_inferred"
    if len(evidence) > 1:
        return None, "conflicting_roster_evidence"
    return None, "unassigned"


def _ensure_import_player_membership(
    cur,
    organization_id: int,
    game_id: int,
    source_name: str,
    jersey: str | None,
    team_id: int,
    candidate_player_id: int | None = None,
    reviewer_user_id: int | None = None,
):
    """Create/reuse a player and attach it to the detected team-season and game."""
    cur.execute(
        """
        SELECT season, home_team_id, away_team_id
        FROM games
        WHERE id = %s AND organization_id = %s
        """,
        (game_id, organization_id),
    )
    game = cur.fetchone()
    if game is None:
        return {"status": "unmatched", "reason": "Game was not found."}
    season, home_id, away_id = game
    if team_id not in {home_id, away_id}:
        return {"status": "ambiguous", "reason": "Detected team is not a participant in this game."}
    if season is None:
        return {"status": "unmatched", "reason": "Game season is required for roster membership."}

    source_name = _clean(source_name)
    if not source_name and candidate_player_id is not None:
        cur.execute(
            """
            SELECT full_name
            FROM players
            WHERE id = %s AND organization_id = %s
              AND archived_at IS NULL
            """,
            (candidate_player_id, organization_id),
        )
        existing_player = cur.fetchone()
        source_name = _clean(existing_player[0]) if existing_player else ""
    if not source_name:
        return {"status": "unmatched", "reason": "Source player name is missing."}

    if jersey:
        cur.execute(
            """
            SELECT rm.player_id, p.full_name, p.first_name, p.last_name
            FROM team_rosters tr
            JOIN roster_memberships rm
              ON rm.organization_id = tr.organization_id
             AND rm.roster_id = tr.id
            JOIN players p
              ON p.organization_id = rm.organization_id
             AND p.id = rm.player_id
            WHERE tr.organization_id = %s
              AND tr.team_id = %s
              AND tr.season = %s
              AND tr.status = 'active'
              AND rm.archived_at IS NULL
              AND p.archived_at IS NULL
              AND REGEXP_REPLACE(COALESCE(rm.jersey_number, ''), '^0+', '') =
                  REGEXP_REPLACE(%s, '^0+', '')
            ORDER BY rm.id
            """,
            (organization_id, team_id, season, jersey),
        )
        jersey_owners = cur.fetchall()
        if len(jersey_owners) > 1:
            return {
                "status": "ambiguous",
                "reason": f"Jersey #{jersey} is assigned to multiple players on this team-season roster.",
            }
        if jersey_owners:
            jersey_owner = {
                "player_id": jersey_owners[0][0],
                "full_name": jersey_owners[0][1],
                "first_name": jersey_owners[0][2],
                "last_name": jersey_owners[0][3],
            }
            if candidate_player_id is None and _name_matches(source_name, jersey_owner):
                candidate_player_id = jersey_owner["player_id"]
            elif candidate_player_id != jersey_owner["player_id"]:
                return {
                    "status": "ambiguous",
                    "reason": (
                        f"Jersey #{jersey} already belongs to {jersey_owner['full_name']} "
                        "on this team-season roster."
                    ),
                }

    if candidate_player_id is not None:
        cur.execute(
            """
            SELECT id, full_name
            FROM players
            WHERE id = %s AND organization_id = %s AND archived_at IS NULL
            """,
            (candidate_player_id, organization_id),
        )
        player_row = cur.fetchone()
        resolved = (
            {"status": "matched", "player_id": player_row[0]}
            if player_row else {"status": "missing_name", "player_id": None}
        )
    else:
        compact = re.fullmatch(
            r"([A-Za-z])\.?\s*([A-Za-z][A-Za-z'-]*)",
            source_name,
        )
        if compact:
            first_name, last_name = compact.group(1), compact.group(2)
        else:
            parts = source_name.split()
            first_name = parts[0] if parts else None
            last_name = " ".join(parts[1:]) if len(parts) > 1 else None
        resolved = resolve_player(
            cur,
            organization_id,
            source_name,
            first_name=first_name,
            last_name=last_name,
            create_if_missing=True,
            create_aliases=False,
        )

    if resolved["status"] in {"ambiguous", "archived_review", "external_id_conflict"}:
        return {"status": "ambiguous", "reason": resolved.get("reason")}
    player_id = resolved.get("player_id")
    if player_id is None:
        return {"status": "unmatched", "reason": resolved.get("reason")}

    cur.execute(
        """
        SELECT DISTINCT tr.team_id
        FROM team_rosters tr
        JOIN roster_memberships rm
          ON rm.organization_id = tr.organization_id
         AND rm.roster_id = tr.id
        WHERE tr.organization_id = %s
          AND tr.season = %s
          AND rm.player_id = %s
          AND rm.archived_at IS NULL
          AND tr.team_id <> %s
        LIMIT 2
        """,
        (organization_id, season, player_id, team_id),
    )
    if cur.fetchall():
        return {
            "status": "ambiguous",
            "reason": "This existing player is rostered to a different team in the same season.",
        }

    created_new = resolved["status"] == "created"
    if not created_new:
        cur.execute(
            "SELECT full_name FROM players WHERE id = %s AND organization_id = %s",
            (player_id, organization_id),
        )
        canonical_row = cur.fetchone()
        if canonical_row and _clean(canonical_row[0]).casefold() != source_name.casefold():
            record_player_alias(
                cur,
                organization_id,
                player_id,
                source_name,
                alias_type="name",
                verification_status="pending",
                notes="Abbreviated or provider-formatted name observed in a play-by-play import; verify before treating as a trusted alias.",
            )
    if created_new:
        cur.execute(
            """
            UPDATE players
            SET needs_identity_review = TRUE,
                identity_review_notes = %s
            WHERE id = %s AND organization_id = %s
            """,
            (
                "Created from play-by-play participant evidence. Verify full name, "
                "team, jersey number, and identity before relying on the statistics.",
                player_id, organization_id,
            ),
        )

    cur.execute(
        """
        SELECT id
        FROM team_rosters
        WHERE organization_id = %s AND team_id = %s
          AND season = %s AND status = 'active'
        ORDER BY id DESC LIMIT 1
        """,
        (organization_id, team_id, season),
    )
    roster = cur.fetchone()
    if roster is None:
        cur.execute(
            """
            INSERT INTO team_rosters (organization_id, team_id, season, status)
            VALUES (%s, %s, %s, 'active')
            RETURNING id
            """,
            (organization_id, team_id, season),
        )
        roster_id = cur.fetchone()[0]
    else:
        roster_id = roster[0]

    cur.execute(
        """
        SELECT id
        FROM roster_memberships
        WHERE organization_id = %s AND roster_id = %s
          AND player_id = %s AND archived_at IS NULL
        ORDER BY id DESC LIMIT 1
        """,
        (organization_id, roster_id, player_id),
    )
    membership = cur.fetchone()
    if membership is None:
        cur.execute(
            """
            INSERT INTO roster_memberships (
                organization_id, roster_id, player_id, jersey_number
            )
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (organization_id, roster_id, player_id, jersey),
        )
        membership_id = cur.fetchone()[0]
    else:
        membership_id = membership[0]
        cur.execute(
            """
            UPDATE roster_memberships
            SET jersey_number = COALESCE(NULLIF(jersey_number, ''), %s)
            WHERE id = %s AND organization_id = %s
            """,
            (jersey, membership_id, organization_id),
        )

    cur.execute(
        """
        SELECT id, team_id
        FROM game_player_participation
        WHERE organization_id = %s AND game_id = %s AND player_id = %s
        FOR UPDATE
        """,
        (organization_id, game_id, player_id),
    )
    participation = cur.fetchone()
    if participation and participation[1] != team_id:
        return {
            "status": "ambiguous",
            "reason": "This player is already assigned to the opposing team in this game.",
        }
    if participation:
        participation_id = participation[0]
    else:
        cur.execute(
            """
            INSERT INTO game_player_participation (
                organization_id, game_id, team_id, player_id,
                roster_membership_id, participation_status, is_starter,
                jersey_number_snapshot, notes
            )
            VALUES (%s, %s, %s, %s, %s, 'unknown', FALSE, %s, %s)
            RETURNING id
            """,
            (
                organization_id, game_id, team_id, player_id,
                membership_id, jersey,
                "Detected from play-by-play source; identity should be verified."
                if created_new else "Added from play-by-play source evidence.",
            ),
        )
        participation_id = cur.fetchone()[0]

    return {
        "status": "created" if created_new else "matched",
        "player_id": player_id,
        "team_id": team_id,
        "roster_membership_id": membership_id,
        "participation_id": participation_id,
        "created_new_identity": created_new,
    }

def _collect_player_mentions(
    description: str,
    participants: list[Mapping[str, Any]],
    team_labels: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Collect jersey-tagged and roster-supported name references in source order."""
    text = str(description or "")
    team_keys = {
        re.sub(r"[^a-z0-9]", "", str(label or "").casefold())
        for label in (team_labels or [])
        if re.sub(r"[^a-z0-9]", "", str(label or "").casefold())
    }
    mentions: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []

    def add(start, end, jersey, source_name, mention_kind):
        overlapping = [
            item for item in mentions
            if start < item["end"] and end > item["start"]
        ]
        if overlapping:
            can_upgrade_surname = (
                mention_kind == "roster_name"
                and all(
                    item["mention_kind"] == "roster_name"
                    and item["end"] - item["start"] < end - start
                    for item in overlapping
                )
            )
            if not can_upgrade_surname:
                return
            for item in overlapping:
                mentions.remove(item)
                occupied.remove((item["start"], item["end"]))
        key = (start, end)
        if any((item["start"], item["end"]) == key for item in mentions):
            return
        mentions.append({
            "start": start,
            "end": end,
            "jersey": jersey,
            "source_name": _clean(source_name),
            "mention_kind": mention_kind,
        })
        occupied.append(key)

    # Provider-standard jersey + name references.
    for match in _PLAYER_MENTION.finditer(text):
        add(
            match.start(), match.end(),
            match.group("jersey"), match.group("name"), "jersey_and_name",
        )

    # A jersey-only reference is useful only when later team context can
    # disambiguate it against the game rosters.
    for match in re.finditer(r"#(?P<jersey>\d{1,2})", text):
        add(match.start(), match.end(), match.group("jersey"), "", "jersey_only")

    # Build name variants from actual organization/game identities. A surname
    # alone is considered only when it is unique among the available players.
    player_ids_by_surname: dict[str, set[Any]] = {}
    for participant in participants:
        last = _clean(participant.get("last_name"))
        if not last:
            full_parts = _clean(participant.get("full_name")).split()
            last = full_parts[-1] if len(full_parts) > 1 else ""
        if last:
            player_ids_by_surname.setdefault(last.casefold(), set()).add(
                participant.get("player_id")
            )

    variants: set[str] = set()
    for participant in participants:
        full_name = _clean(participant.get("full_name"))
        first = _clean(participant.get("first_name"))
        last = _clean(participant.get("last_name"))
        middle = _clean(participant.get("middle_name"))
        if not first or not last:
            parts = full_name.split()
            if len(parts) >= 2:
                first = first or parts[0]
                last = last or parts[-1]
        if full_name:
            variants.add(full_name)
        aliases = participant.get("aliases") or []
        if isinstance(aliases, (str, Mapping)):
            aliases = [aliases]
        for alias in (
            participant.get("preferred_name"),
            participant.get("display_name"),
            *aliases,
        ):
            if isinstance(alias, Mapping):
                alias = alias.get("name") or alias.get("alias") or alias.get("value")
            if _clean(alias):
                variants.add(_clean(alias))
        if first and last:
            variants.add(f"{first} {last}")
            variants.add(f"{first[0]}. {last}")
            variants.add(f"{first[0]}.{last}")
            # Some conference/provider feeds reverse player names:
            # "Last,First" or "Last, First".
            variants.add(f"{last},{first}")
            variants.add(f"{last}, {first}")
        if first and middle and last:
            variants.add(f"{first} {middle} {last}")
            variants.add(f"{first} {middle[:1]}. {last}")
        if last and len(player_ids_by_surname.get(last.casefold(), set())) == 1:
            variants.add(last)

    for variant in sorted(variants, key=len, reverse=True):
        words = re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", variant)
        if not words:
            continue
        pattern = (
            r"(?<![A-Za-z])"
            + r"(?:\s+|\.\s*)".join(re.escape(word) for word in words)
            + r"(?![A-Za-z])"
        )
        for match in re.finditer(pattern, text, re.I):
            add(match.start(), match.end(), None, match.group(0), "roster_name")

    # Reversed comma-name feeds sometimes abbreviate the first name.
    # Match these only against one unique roster identity; otherwise preserve
    # the source text for review rather than guessing.
    reversed_name_pattern = re.compile(
        r"(?<![A-Za-z])(?P<name>[A-Z][A-Za-z'’-]+,\s*[A-Z][A-Za-z'’-]+)(?![A-Za-z])"
    )
    for match in reversed_name_pattern.finditer(text):
        matches = [
            participant for participant in participants
            if _name_matches(match.group("name"), participant)
        ]
        if len(matches) == 1:
            add(
                match.start(), match.end(), None,
                match.group("name"), "roster_name",
            )

    # Initial + surname is sufficiently structured to stage even when the
    # player is not yet in the roster. Such a new identity remains review-flagged.
    initial_pattern = re.compile(
        r"(?<![A-Za-z])(?P<name>(?:[A-Z]\.\s*|[A-Z]\s+)[A-Z][A-Za-z'’-]+)(?![A-Za-z])"
    )
    for match in initial_pattern.finditer(text):
        add(match.start(), match.end(), None, match.group("name"), "initial_name")

    # Full names not yet known to the organization can be recognized when
    # they occur in a clear player-action context ("by Thomas Carter",
    # "to Thomas Carter", or "Thomas Carter rushes").
    full_name_pattern = re.compile(
        r"(?<![A-Za-z])(?P<name>[A-Z][A-Za-z'’-]+"
        r"(?:\s+[A-Z]\.?)?\s+[A-Z][A-Za-z'’-]+)(?![A-Za-z])"
    )
    action_words = (
        r"rush|rushed|runs?|ran|passes?|passed|throws?|threw|"
        r"catches|caught|receives?|received|returns?|returned|"
        r"fumbles?|fumbled|recovers?|recovered|tackles?|tackled|"
        r"forces?|forced|intercepts?|intercepted|punts?|kicks?"
    )
    for match in full_name_pattern.finditer(text):
        matched_key = re.sub(
            r"[^a-z0-9]", "", match.group("name").casefold()
        )
        if any(
            matched_key == team_key
            or (len(matched_key) >= 6 and matched_key in team_key)
            for team_key in team_keys
        ):
            continue
        prefix = text[max(0, match.start() - 24):match.start()]
        suffix = text[match.end():match.end() + 48]
        if (
            re.search(r"\b(?:by|to|from)\s*$", prefix, re.I)
            or re.match(rf"\s+(?:{action_words})\b", suffix, re.I)
        ):
            add(match.start(), match.end(), None, match.group("name"), "full_name")

    return sorted(mentions, key=lambda item: (item["start"], item["end"]))


def _participant_candidates(
    description: str,
    participants: list[Mapping[str, Any]],
    team_labels: Iterable[str] | None = None,
):
    text = str(description or "")
    candidates = []
    seen = set()
    mentions = _collect_player_mentions(
        text, participants, team_labels=team_labels
    )
    shared_actions = _extract_action_sequence(
        text, participants=participants, team_labels=team_labels
    )
    actions_by_mention_start = {}
    for action in shared_actions:
        mention_start = action.get("source_mention_start")
        if mention_start is not None:
            actions_by_mention_start.setdefault(mention_start, []).append(action)

    for mention_index, mention in enumerate(mentions):
        jersey = mention["jersey"]
        source_name = mention["source_name"]
        start = mention["start"]
        end = mention["end"]
        next_start = (
            mentions[mention_index + 1]["start"]
            if mention_index + 1 < len(mentions)
            else len(text)
        )
        mention_actions = actions_by_mention_start.get(start, [])
        if mention_actions:
            roles = list(dict.fromkeys(
                (action.get("participant_role"), action.get("side_of_ball") or "unknown")
                for action in mention_actions
                if action.get("participant_role")
            ))
            role, side = roles[0] if roles else (None, "unknown")
        else:
            role, side = _infer_participant_role(
                text, start, end, next_start, participants=participants
            )
            roles = [(role, side)] if role else []
        # Preserve mentions without a reliable action role as reviewable identity
        # evidence. This does not create an action or statistical credit.
        unresolved_role = not roles
        if unresolved_role:
            role, side = "unresolved_reference", "unknown"
            roles = [(role, side)]
        segment = text[end:next_start]
        prefix_text = text[max(0, start - 100):start]
        prefix = prefix_text.casefold()
        team_reference = None
        recovery_team_match = re.search(
            r"\brecovered\s+by\s+(.+?)\s*$",
            prefix_text,
            re.I,
        )
        if recovery_team_match:
            candidate_team_label = _clean(recovery_team_match.group(1)).strip(" ,;:-")
            candidate_team_label = re.sub(
                r"(?<=[A-Za-z])\d{1,2}$", "", candidate_team_label
            )
            if (
                candidate_team_label
                and not re.match(r"^#?\d", candidate_team_label)
                and not re.search(r"#\d", candidate_team_label)
            ):
                team_reference = candidate_team_label
        if role == "defensive_returner" and (
            "intercepted by" in prefix or "interception by" in prefix
        ):
            roles.append(("interceptor", "defense"))
        if role == "defensive_returner" and "recovered by" in prefix:
            roles.append(("fumble_recovery", "unknown"))
        if role in {"defensive_returner", "returner"} and re.search(
            r"\blateral\s+to\b", segment, re.I
        ):
            roles.append(("lateral_passer", side))

        yard_match = re.search(
            r"\b(?:return(?:ed)?\s+)?for\s+(-?\d+)\s+yards?\b|"
            r"\breturn(?:ed)?\s+(-?\d+)\s+yards?\b",
            segment,
            re.I,
        )
        participant_yards = (
            yard_match.group(1) or yard_match.group(2)
            if yard_match else None
        )

        jersey_key = str(jersey or "").lstrip("0")
        jersey_matches = [
            item for item in participants
            if jersey is not None
            and _clean(item.get("jersey_number_snapshot")).lstrip("0") == jersey_key
        ]
        name_matches = [
            item for item in participants
            if source_name and (
                _name_matches(source_name, item)
                or (
                    len(re.findall(r"[A-Za-z]+", source_name)) == 1
                    and _clean(item.get("last_name")).casefold() == source_name.casefold()
                )
            )
        ]
        exact_matches = [
            item for item in jersey_matches
            if source_name and _name_matches(source_name, item)
        ]

        selected = None
        possible_matches: list[Mapping[str, Any]] = []
        status = "unmatched"
        confidence = 0.0
        notes = (
            "Source player reference retained, but the provider notation does not "
            "establish a reliable action role or statistical attribution."
            if unresolved_role else None
        )

        if unresolved_role:
            status = "unmatched"
            confidence = 0.0
        elif not source_name and jersey_matches:
            status = "ambiguous"
            confidence = 0.35
            possible_matches = jersey_matches
            notes = "Jersey-only reference requires team context; jersey number is not a global identity."
        elif len(exact_matches) == 1:
            selected = exact_matches[0]
            status = "matched"
            confidence = 1.0
        elif len(exact_matches) > 1:
            status = "ambiguous"
            confidence = 0.5
            possible_matches = exact_matches
            notes = "Multiple roster participants share this jersey/name match."
        elif len(jersey_matches) == 1:
            status = "ambiguous"
            confidence = 0.4
            notes = (
                "Jersey number matches but the source name does not; "
                "do not auto-assign this player."
            )
        elif len(name_matches) == 1 and not jersey_matches:
            selected = name_matches[0]
            known_jersey = _clean(selected.get("jersey_number_snapshot")).lstrip("0")
            if jersey_key and known_jersey and known_jersey != jersey_key:
                status = "ambiguous"
                confidence = 0.4
                notes = (
                    "Player name matches, but the source jersey number conflicts "
                    "with this player's game roster number."
                )
            else:
                status = "matched"
                confidence = 0.9 if mention["mention_kind"] != "jersey_and_name" else 0.85
                notes = "Matched by source name; no conflicting roster jersey was found."
        elif len(name_matches) > 1 and not jersey_matches:
            status = "ambiguous"
            confidence = 0.35
            possible_matches = name_matches
            notes = "Multiple players share this source name; use team and game context to disambiguate."
        elif len(jersey_matches) > 1:
            status = "ambiguous"
            confidence = 0.35
            notes = "Multiple game participants share this jersey number."
        else:
            notes = "No matching game participant; manual identity review required."

        possible_payload = [
            {
                "participation_id": item.get("participation_id"),
                "player_id": item.get("player_id"),
                "team_id": item.get("team_id"),
                "team_name": item.get("team_name"),
                "full_name": item.get("full_name"),
                "jersey_number_snapshot": item.get("jersey_number_snapshot"),
            }
            for item in possible_matches
        ]

        for candidate_role, candidate_side in roles:
            role_action = next((
                action for action in mention_actions
                if action.get("participant_role") == candidate_role
            ), {})
            role_inferred_from_parenthetical = _is_parenthetical_tackle_inference(
                text, start, end, candidate_role
            )
            candidate_notes = notes
            role_evidence = (
                role_action.get("role_evidence")
                or "source_action_phrase_or_subject_predicate"
            )
            if role_inferred_from_parenthetical:
                role_evidence = "trailing_parenthetical_defender_group"
                candidate_notes = (
                    (candidate_notes + " " if candidate_notes else "")
                    + "Role inferred from trailing parenthetical defender group; "
                      "verify before statistical credit."
                )
            key = (jersey_key, source_name.casefold(), candidate_role)
            if key in seen:
                continue
            seen.add(key)
            candidates.append({
                "source_jersey_number": jersey,
                "source_player_name": source_name,
                "participant_yards": (
                    None if role_action.get("action_type") == "post_catch_advance"
                    else participant_yards
                ),
                "action_type": role_action.get("action_type"),
                "role_guess": candidate_role,
                "side_of_ball": candidate_side,
                "role_evidence": role_evidence,
                "role_confidence": role_action.get("role_confidence"),
                "action_type": role_action.get("action_type"),
                "ambiguity_group_id": role_action.get("ambiguity_group_id"),
                "match_status": status,
                "confidence": confidence,
                "game_player_participation_id": (
                    selected.get("participation_id") if selected else None
                ),
                "player_id": selected.get("player_id") if selected else None,
                "team_id": selected.get("team_id") if selected else None,
                "team_name": selected.get("team_name") if selected else None,
                "team_reference": team_reference,
                "possible_matches": possible_payload,
                "notes": candidate_notes,
            })
    return candidates


def _resolve_candidate_team_context(
    candidates: list[dict[str, Any]],
    possession_team_id: int | None,
    teams: list[Mapping[str, Any]],
) -> None:
    """Resolve duplicate roster identities only when possession-side evidence is clear."""
    if possession_team_id is None:
        return
    for candidate in candidates:
        if candidate.get("match_status") != "ambiguous":
            continue
        if candidate.get("side_of_ball") not in {"offense", "defense"}:
            continue
        expected_team_id = (
            possession_team_id
            if candidate["side_of_ball"] == "offense"
            else _opponent_team_id(possession_team_id, teams)
        )
        if expected_team_id is None:
            continue
        possible = [
            item for item in candidate.get("possible_matches", [])
            if item.get("team_id") == expected_team_id
            and item.get("participation_id") is not None
        ]
        if len(possible) != 1:
            continue
        selected = possible[0]
        candidate.update({
            "match_status": "matched",
            "confidence": 0.97,
            "game_player_participation_id": selected["participation_id"],
            "player_id": selected["player_id"],
            "team_id": selected["team_id"],
            "team_name": selected["team_name"],
            "notes": (
                "Disambiguated using the player's game team and the supported "
                "possession/side-of-ball context."
            ),
        })



def build_reconciliation_plan(
    events: list[NormalizedPbpEvent],
    existing_plays: list[Mapping[str, Any]],
    team_labels: Iterable[str] | None = None,
    non_play_source_indices: Iterable[int] | None = None,
) -> dict[str, Any]:
    """Align actual play events while preserving source-context rows separately."""
    non_play_indices = {int(index) for index in (non_play_source_indices or [])}
    candidates = [
        (index, event)
        for index, event in enumerate(events)
        if event.event_type in _PLAY_CANDIDATES and index not in non_play_indices
    ]
    n, m = len(candidates), len(existing_plays)
    insert_cost = 2.4
    delete_cost = 2.4
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    back = [[None] * (m + 1) for _ in range(n + 1)]

    for i in range(1, n + 1):
        dp[i][0] = i * insert_cost
        back[i][0] = "insert"
    for j in range(1, m + 1):
        dp[0][j] = j * delete_cost
        back[0][j] = "delete"

    scores: dict[tuple[int, int], float] = {}
    for i in range(1, n + 1):
        event = candidates[i - 1][1]
        for j in range(1, m + 1):
            score = _event_score(event, existing_plays[j - 1])
            scores[(i, j)] = score
            match_cost = 0.0 if score >= 6.0 else 2.2 if score >= 3.0 else 5.2
            options = [
                (dp[i - 1][j - 1] + match_cost, "match"),
                (dp[i - 1][j] + insert_cost, "insert"),
                (dp[i][j - 1] + delete_cost, "delete"),
            ]
            dp[i][j], back[i][j] = min(options, key=lambda item: item[0])

    aligned: list[dict[str, Any]] = []
    missing_existing: list[dict[str, Any]] = []
    i, j = n, m
    while i or j:
        action = back[i][j]
        if action == "match":
            source_index, event = candidates[i - 1]
            existing = dict(existing_plays[j - 1])
            score = scores[(i, j)]
            conflict = "sequence_mismatch" if score < 6.0 else None
            proposed = "update"
            if _is_combined_event(event.description):
                proposed = "split"
                conflict = "combined_play_suspected"
            aligned.append({
                "source_index": source_index,
                "existing_play_id": existing.get("id"),
                "proposed_action": proposed,
                "conflict_type": conflict,
                "match_score": score,
                "before_payload": existing,
                "proposed_payload": _event_payload(event, team_labels=team_labels),
                "decision_status": "pending",
            })
            i -= 1
            j -= 1
        elif action == "insert":
            source_index, event = candidates[i - 1]
            proposed = "split" if _is_combined_event(event.description) else "insert"
            aligned.append({
                "source_index": source_index,
                "existing_play_id": None,
                "proposed_action": proposed,
                "conflict_type": (
                    "combined_play_suspected"
                    if proposed == "split" else "extra_source_play"
                ),
                "match_score": None,
                "before_payload": {},
                "proposed_payload": _event_payload(event, team_labels=team_labels),
                "decision_status": "pending",
            })
            i -= 1
        elif action == "delete":
            existing = dict(existing_plays[j - 1])
            missing_existing.append({
                "existing_play_id": existing.get("id"),
                "proposed_action": "unmatched",
                "conflict_type": "existing_play_missing_from_source",
                "before_payload": existing,
                "proposed_payload": {},
                "decision_status": "pending",
            })
            j -= 1
        else:
            raise RuntimeError("Reconciliation alignment could not be reconstructed.")

    aligned.reverse()

    # Sequence labels and exact-content repeats are audit signals, not grounds
    # for dropping rows. Keep every source event in the alignment and expose
    # possible duplicates/reordering for explicit human review.
    sequence_anomalies = []
    seen_sequences = {}
    previous_numeric_sequence = None
    previous_sequence_index = None
    previous_sequence_quarter = None
    seen_content = {}
    for source_index, event in candidates:
        raw_sequence = _clean(event.source_sequence)
        numeric_sequence = int(raw_sequence) if raw_sequence.isdigit() else None
        if numeric_sequence is not None:
            sequence_scope = (event.quarter, numeric_sequence)
            if sequence_scope in seen_sequences:
                sequence_anomalies.append({
                    "anomaly_type": "duplicate_source_sequence",
                    "source_index": source_index,
                    "related_source_index": seen_sequences[sequence_scope],
                    "source_sequence": raw_sequence,
                    "status": "review_required",
                })
            else:
                seen_sequences[sequence_scope] = source_index
            if event.quarter != previous_sequence_quarter:
                previous_numeric_sequence = None
                previous_sequence_index = None
            if (
                previous_numeric_sequence is not None
                and numeric_sequence < previous_numeric_sequence
            ):
                sequence_anomalies.append({
                    "anomaly_type": "source_sequence_out_of_order",
                    "source_index": source_index,
                    "related_source_index": previous_sequence_index,
                    "source_sequence": raw_sequence,
                    "previous_source_sequence": str(previous_numeric_sequence),
                    "status": "review_required",
                })
            previous_numeric_sequence = numeric_sequence
            previous_sequence_index = source_index
            previous_sequence_quarter = event.quarter

        normalized_description = re.sub(
            r"[^a-z0-9]+", " ", _clean(event.description).casefold()
        ).strip()
        content_key = (
            event.event_type, event.quarter, _clean(event.clock), event.down,
            event.distance, _clean(event.yardline).casefold(), normalized_description,
        )
        if normalized_description and content_key in seen_content:
            sequence_anomalies.append({
                "anomaly_type": "duplicate_source_play_suspected",
                "source_index": source_index,
                "related_source_index": seen_content[content_key],
                "source_sequence": raw_sequence or None,
                "status": "review_required",
            })
        elif normalized_description:
            seen_content[content_key] = source_index

    # Football clocks count down within a quarter. Validate chronology
    # independently of source sequence numbers so providers with missing or
    # non-numeric sequences still expose obvious ordering conflicts.
    previous_quarter_order = None
    previous_clock_seconds = None
    previous_clock_index = None
    for source_index, event in candidates:
        quarter_order = _quarter_order_value(event.quarter)
        clock_seconds = _clock_seconds_remaining(event.clock)
        if quarter_order is None:
            continue
        if (
            previous_quarter_order is not None
            and quarter_order < previous_quarter_order
        ):
            sequence_anomalies.append({
                "anomaly_type": "source_quarter_out_of_order",
                "source_index": source_index,
                "related_source_index": previous_clock_index,
                "quarter": event.quarter,
                "previous_quarter_order": previous_quarter_order,
                "status": "review_required",
            })
        if quarter_order != previous_quarter_order:
            previous_clock_seconds = None
            previous_clock_index = None
        elif (
            clock_seconds is not None
            and previous_clock_seconds is not None
            and clock_seconds > previous_clock_seconds + 1
        ):
            sequence_anomalies.append({
                "anomaly_type": "source_clock_out_of_order",
                "source_index": source_index,
                "related_source_index": previous_clock_index,
                "quarter": event.quarter,
                "clock": event.clock,
                "previous_clock_seconds_remaining": previous_clock_seconds,
                "status": "review_required",
            })
        previous_quarter_order = quarter_order
        if clock_seconds is not None:
            previous_clock_seconds = clock_seconds
            previous_clock_index = source_index

    # Non-play timeline records remain preserved but never become play-log rows.
    timeline = []
    for index, event in enumerate(events):
        if index in non_play_indices:
            continue
        if event.event_type in _TIMELINE_ONLY:
            timeline.append({
                "source_index": index,
                "existing_play_id": None,
                "proposed_action": "ignore",
                "conflict_type": f"timeline_{event.event_type}",
                "match_score": None,
                "before_payload": {},
                "proposed_payload": _event_payload(event, team_labels=team_labels),
                "decision_status": "accepted",
            })
        elif event.event_type == EVENT_UNKNOWN:
            if not any(item["source_index"] == index for item in aligned):
                timeline.append({
                    "source_index": index,
                    "existing_play_id": None,
                    "proposed_action": "insert",
                    "conflict_type": "unclassified_event",
                    "match_score": None,
                    "before_payload": {},
                    "proposed_payload": _event_payload(event, team_labels=team_labels),
                    "decision_status": "pending",
                })

    missing_existing.reverse()
    return {
        "proposals": sorted(aligned + timeline, key=lambda item: item["source_index"]),
        "missing_existing": missing_existing,
        "sequence_anomalies": sequence_anomalies,
    }


def _load_existing_plays(cur, organization_id: int, game_id: int):
    cur.execute(
        """
        SELECT id, series_number, play_number, quarter, game_time, down,
               distance, yardline, rpn, yards_gained, result_reason,
               event_type, possession_team_id
        FROM plays
        WHERE organization_id = %s AND game_id = %s
        ORDER BY
            quarter NULLS LAST,
            series_number NULLS LAST,
            play_number NULLS LAST,
            id
        """,
        (organization_id, game_id),
    )
    columns = [column.name for column in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def decode_source_document(
    content_bytes: bytes,
    content_encoding: str,
    expected_sha256: str | None = None,
) -> bytes:
    """Decode an archived source and verify its content fingerprint."""
    encoding = _clean(content_encoding).casefold()
    if encoding == "zlib":
        content = zlib.decompress(bytes(content_bytes or b""))
    elif encoding in {"identity", "none", ""}:
        content = bytes(content_bytes or b"")
    else:
        raise ValueError(f"Unsupported source archive encoding: {content_encoding}")
    if expected_sha256:
        actual = hashlib.sha256(content).hexdigest()
        if actual != expected_sha256:
            raise ValueError("Archived source fingerprint verification failed.")
    return content


def load_source_document(
    connection_factory,
    organization_id: int,
    source_document_id: int,
) -> dict[str, Any] | None:
    """Load one organization-scoped archived source with integrity checking."""
    with connection_factory() as connection:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT content_sha256, content_encoding, content_bytes,
                       source_metadata, original_size_bytes, compressed_size_bytes,
                       imported_at, expires_at, deleted_at
                FROM source_documents
                WHERE id = %s AND organization_id = %s
                """,
                (source_document_id, organization_id),
            )
            row = cur.fetchone()
    if row is None:
        return None
    (
        digest, encoding, stored_bytes, metadata, original_size,
        compressed_size, imported_at, expires_at, deleted_at,
    ) = row
    if deleted_at is not None:
        content = None
    else:
        content = decode_source_document(stored_bytes, encoding, digest)
    return {
        "id": source_document_id,
        "content": content,
        "content_sha256": digest,
        "content_encoding": encoding,
        "source_metadata": metadata or {},
        "original_size_bytes": original_size,
        "compressed_size_bytes": compressed_size,
        "imported_at": imported_at,
        "expires_at": expires_at,
        "deleted_at": deleted_at,
    }


def set_source_document_intelligence_status(
    connection_factory,
    organization_id: int,
    source_document_id: int,
    status: str,
) -> bool:
    """Record that reusable intelligence has safely preserved source evidence."""
    normalized_status = _clean(status).casefold()
    if normalized_status not in {"pending", "preserved", "not_required"}:
        raise ValueError("Source intelligence status must be pending, preserved, or not_required.")
    with connection_factory() as connection:
        with connection.cursor() as cur:
            cur.execute(
                """
                UPDATE source_documents
                SET intelligence_status = %s
                WHERE id = %s AND organization_id = %s
                  AND deleted_at IS NULL
                """,
                (normalized_status, source_document_id, organization_id),
            )
            return cur.rowcount == 1


def _mark_source_document_preserved_if_batch_reviewed(cur, organization_id, batch_id):
    """Mark archived evidence reusable once every reconciliation is reviewed."""
    cur.execute(
        """
        UPDATE source_documents sd
        SET intelligence_status = 'preserved'
        FROM play_import_batches b
        WHERE b.id = %s
          AND b.organization_id = %s
          AND sd.id = b.source_document_id
          AND sd.organization_id = b.organization_id
          AND sd.deleted_at IS NULL
          AND sd.intelligence_status = 'pending'
          AND NOT EXISTS (
              SELECT 1
              FROM play_import_reconciliations r
              WHERE r.import_batch_id = b.id
                AND r.organization_id = b.organization_id
                AND r.decision_status = 'pending'
          )
          AND NOT EXISTS (
              SELECT 1
              FROM play_import_stat_observations o
              WHERE o.import_batch_id = b.id
                AND o.organization_id = b.organization_id
                AND o.review_status = 'pending'
          )
        """,
        (batch_id, organization_id),
    )
    return cur.rowcount == 1


def preview_legacy_source_document_compaction(
    connection_factory,
    organization_id: int,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return organization-scoped, read-only estimates for eligible legacy imports."""
    safe_limit = max(1, min(int(limit), 500))
    with connection_factory() as connection:
        with connection.cursor() as cur:
            cur.execute(
                """
                WITH eligible_batches AS (
                    SELECT id, source_type, created_at, source_document_id
                    FROM play_import_batches
                    WHERE organization_id = %s
                      AND source_document_id IS NULL
                      AND COALESCE(source_metadata->>'legacy_source_backfilled', 'false') <> 'true'
                      AND COALESCE(source_metadata->>'legacy_source_compaction_skipped', 'false') <> 'true'
                ),
                source_sizes AS (
                    SELECT
                        sr.import_batch_id,
                        COUNT(*) AS record_count,
                        COALESCE(SUM(pg_column_size(sr.raw_payload)), 0) AS raw_bytes,
                        COALESCE(SUM(pg_column_size(sr.normalized_payload)), 0) AS normalized_bytes
                    FROM play_import_source_records sr
                    JOIN eligible_batches eb ON eb.id = sr.import_batch_id
                    GROUP BY sr.import_batch_id
                ),
                reconciliation_sizes AS (
                    SELECT
                        r.import_batch_id,
                        COUNT(*) AS reconciliation_count,
                        COALESCE(SUM(pg_column_size(r.proposed_payload)), 0) AS proposed_bytes
                    FROM play_import_reconciliations r
                    JOIN eligible_batches eb ON eb.id = r.import_batch_id
                    GROUP BY r.import_batch_id
                )
                SELECT
                    b.id,
                    b.source_type,
                    b.created_at,
                    COALESCE(s.record_count, 0),
                    COALESCE(r.reconciliation_count, 0),
                    COALESCE(s.raw_bytes, 0),
                    COALESCE(s.normalized_bytes, 0),
                    COALESCE(r.proposed_bytes, 0),
                    b.source_document_id
                FROM eligible_batches b
                LEFT JOIN source_sizes s ON s.import_batch_id = b.id
                LEFT JOIN reconciliation_sizes r ON r.import_batch_id = b.id
                ORDER BY
                    COALESCE(s.raw_bytes, 0)
                    + COALESCE(s.normalized_bytes, 0)
                    + COALESCE(r.proposed_bytes, 0) DESC,
                    b.id
                LIMIT %s
                """,
                (organization_id, safe_limit),
            )
            rows = cur.fetchall()
    return [
        {
            "batch_id": row[0],
            "source_type": row[1],
            "created_at": row[2],
            "record_count": int(row[3] or 0),
            "reconciliation_count": int(row[4] or 0),
            "raw_payload_bytes": int(row[5] or 0),
            "normalized_payload_bytes": int(row[6] or 0),
            "proposed_payload_bytes": int(row[7] or 0),
            "source_document_id": row[8],
            "estimated_payload_bytes": sum(int(value or 0) for value in row[5:8]),
        }
        for row in rows
    ]


def backfill_legacy_source_documents(
    connection_factory,
    batch_limit: int = 5,
    record_page_size: int = 50,
    progress_callback=None,
    cancel_callback=None,
    organization_id: int | None = None,
    batch_ids: Iterable[int] | None = None,
) -> dict[str, int | bool]:
    """Compact selected legacy PBP batches in bounded transactions.

    When batch_ids is supplied, only those organization-owned eligible batches
    may be processed. The default remains available to existing maintenance callers.

    Legacy source records are scanned in bounded pages to reconstruct every
    distinct document-level representation. Event rows are then rewritten in
    small pages so a large provider webpage is never loaded into memory once
    per play. Originals are archived before event-level copies are removed.
    """
    safe_batch_limit = max(1, min(int(batch_limit), 25))
    safe_page_size = max(1, min(int(record_page_size), 200))
    selected_batch_ids = None
    if batch_ids is not None:
        try:
            selected_batch_ids = sorted({int(value) for value in batch_ids})
        except (TypeError, ValueError) as error:
            raise ValueError("Batch IDs must be positive integers.") from error
        if not selected_batch_ids or any(value <= 0 for value in selected_batch_ids):
            raise ValueError("Select at least one valid positive batch ID.")
        if len(selected_batch_ids) > 25:
            raise ValueError("Select no more than 25 import batches at a time.")
        safe_batch_limit = len(selected_batch_ids)
    totals = {
        "batches_processed": 0,
        "records_compacted": 0,
        "documents_archived": 0,
        "original_bytes": 0,
        "compressed_bytes": 0,
        "batches_skipped_no_source_document": 0,
        "cancelled": False,
    }
    with connection_factory() as connection:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT id, organization_id, source_type
                FROM play_import_batches
                WHERE source_document_id IS NULL
                  AND COALESCE(source_metadata->>'legacy_source_backfilled', 'false') <> 'true'
                  AND COALESCE(source_metadata->>'legacy_source_compaction_skipped', 'false') <> 'true'
                  AND (%s::integer IS NULL OR organization_id = %s)
                  AND (%s::integer[] IS NULL OR id = ANY(%s::integer[]))
                ORDER BY id
                LIMIT %s
                """,
                (
                    organization_id, organization_id,
                    selected_batch_ids, selected_batch_ids,
                    safe_batch_limit,
                ),
            )
            batches = cur.fetchall()
            if selected_batch_ids is not None:
                eligible_ids = {int(row[0]) for row in batches}
                missing_or_ineligible = sorted(set(selected_batch_ids) - eligible_ids)
                if missing_or_ineligible:
                    raise ValueError(
                        "These selected batches are not eligible for compaction "
                        "in the active organization: "
                        + ", ".join(str(value) for value in missing_or_ineligible)
                    )

    for batch_id, organization_id, source_type in batches:
        if callable(progress_callback):
            progress_callback({**totals, "phase": "Starting batch; scanning legacy source evidence"}, batch_id)
        if callable(cancel_callback) and cancel_callback():
            totals["cancelled"] = True
            break
        with connection_factory() as connection:
            with connection.transaction():
                with connection.cursor() as cur:
                    # Reconstruct the document from every legacy record, not
                    # merely the first event. Older extractors did not always
                    # attach page/document evidence to the first parsed play.
                    # Read in bounded pages and retain only unique document-level
                    # values in memory; event-level snippets are not archive data.
                    candidate_records = []
                    archive_context = {}
                    seen_source_content = set()
                    last_source_record_id = 0
                    while True:
                        cur.execute(
                            """
                            SELECT id, raw_payload, normalized_payload
                            FROM play_import_source_records
                            WHERE import_batch_id = %s AND id > %s
                            ORDER BY id
                            LIMIT %s
                            """,
                            (batch_id, last_source_record_id, safe_page_size),
                        )
                        candidate_rows = cur.fetchall()
                        if not candidate_rows:
                            break
                        for candidate_id, raw_payload, normalized_payload in candidate_rows:
                            raw_payload = raw_payload or {}
                            normalized_payload = normalized_payload or {}
                            if isinstance(raw_payload, str):
                                raw_payload = json.loads(raw_payload)
                            if isinstance(normalized_payload, str):
                                normalized_payload = json.loads(normalized_payload)

                            payloads = [raw_payload, normalized_payload]
                            pending_payloads = list(payloads)
                            while pending_payloads:
                                container = pending_payloads.pop()
                                if not isinstance(container, Mapping):
                                    continue
                                nested = container.get("raw_payload")
                                if isinstance(nested, str):
                                    try:
                                        nested = json.loads(nested)
                                    except (TypeError, ValueError):
                                        nested = None
                                if isinstance(nested, Mapping):
                                    payloads.append(nested)
                                    pending_payloads.append(nested)
                                elif isinstance(nested, list):
                                    payloads.extend(
                                        item for item in nested
                                        if isinstance(item, Mapping)
                                    )
                                    pending_payloads.extend(
                                        item for item in nested
                                        if isinstance(item, Mapping)
                                    )

                            for payload in payloads:
                                if not isinstance(payload, Mapping):
                                    continue
                                # Preserve one batch-level copy of structured
                                # extraction indexes/page metadata as well as
                                # the original HTML/text/PDF representations.
                                for context_field in (
                                    "source_sections", "source_pdf_page_sections",
                                    "source_table_inventory",
                                    "source_document_page_count",
                                    "source_pages_with_records",
                                    "source_pages_without_records",
                                ):
                                    context_value = payload.get(context_field)
                                    if (
                                        context_value not in (None, "", [], {})
                                        and context_field not in archive_context
                                    ):
                                        archive_context[context_field] = context_value
                                for field in _SOURCE_DOCUMENT_FIELDS:
                                    value = payload.get(field)
                                    if value is None or value == "":
                                        continue
                                    text_value = (
                                        value.decode("utf-8", errors="replace")
                                        if isinstance(value, bytes) else str(value)
                                    )
                                    identity = hashlib.sha256(
                                        text_value.encode("utf-8", errors="replace")
                                    ).hexdigest()
                                    if identity in seen_source_content:
                                        continue
                                    seen_source_content.add(identity)
                                    # One candidate per distinct document-level
                                    # representation. This preserves multiple
                                    # PDF pages or HTML snapshots stored under
                                    # the same source field across event rows.
                                    candidate_records.append({field: value})
                            last_source_record_id = candidate_id

                    if callable(progress_callback):
                        progress_callback({**totals, "phase": "Reconstructing and validating source-document archive"}, batch_id)
                    if archive_context:
                        candidate_records.append(archive_context)
                    archive_content, archive_hash, archive_metadata = (
                        _prepare_source_document(candidate_records, source_type)
                    )
                    if archive_content is None or archive_hash is None:
                        # No recoverable document-level snapshot was found.
                        # Do not strip a single byte of legacy evidence. Mark
                        # this batch as inspected so compaction can continue
                        # with other imports without repeatedly selecting it.
                        cur.execute(
                            """
                            UPDATE play_import_batches
                            SET source_metadata = COALESCE(source_metadata, '{}'::jsonb)
                                || %s::jsonb
                            WHERE id = %s AND organization_id = %s
                            """,
                            (
                                json.dumps({
                                    "legacy_source_archive_status": "no_document_snapshot_found",
                                    "legacy_source_compaction_skipped": True,
                                }),
                                batch_id, organization_id,
                            ),
                        )
                        totals["batches_processed"] += 1
                        totals["batches_skipped_no_source_document"] = (
                            int(totals.get("batches_skipped_no_source_document", 0)) + 1
                        )
                        continue

                    if callable(progress_callback):
                        progress_callback({**totals, "phase": "Persisting and verifying source-document archive"}, batch_id)
                    source_document_id = None
                    if archive_content is not None and archive_hash is not None:
                        compressed = zlib.compress(archive_content, level=9)
                        cur.execute(
                            """
                            INSERT INTO source_documents (
                                organization_id, source_type, content_sha256,
                                content_encoding, content_bytes, original_size_bytes,
                                compressed_size_bytes, source_metadata
                            )
                            VALUES (%s, %s, %s, 'zlib', %s, %s, %s, %s::jsonb)
                            ON CONFLICT (organization_id, content_sha256)
                            DO UPDATE SET
                                content_encoding = EXCLUDED.content_encoding,
                                content_bytes = EXCLUDED.content_bytes,
                                original_size_bytes = EXCLUDED.original_size_bytes,
                                compressed_size_bytes = EXCLUDED.compressed_size_bytes,
                                last_seen_at = CURRENT_TIMESTAMP,
                                expires_at = GREATEST(
                                    source_documents.expires_at,
                                    CURRENT_TIMESTAMP + INTERVAL '1 year'
                                ),
                                deleted_at = NULL,
                                intelligence_status = 'pending'
                            RETURNING id
                            """,
                            (
                                organization_id, source_type, archive_hash,
                                compressed, len(archive_content), len(compressed),
                                json.dumps({
                                    **archive_metadata,
                                    "capture_method": "legacy_import_backfill",
                                    "legacy_import_batch_id": batch_id,
                                }, ensure_ascii=False),
                            ),
                        )
                        source_document_id = cur.fetchone()[0]
                        # Verify the persisted row (including the ON CONFLICT
                        # reuse path) before deleting any event-level evidence.
                        cur.execute(
                            """
                            SELECT content_encoding, content_bytes,
                                   content_sha256, original_size_bytes,
                                   compressed_size_bytes
                            FROM source_documents
                            WHERE id = %s AND organization_id = %s
                            FOR UPDATE
                            """,
                            (source_document_id, organization_id),
                        )
                        stored_archive = cur.fetchone()
                        if stored_archive is None:
                            raise RuntimeError(
                                "Source archive disappeared before compaction."
                            )
                        _verify_source_document_archive(
                            stored_archive[1],
                            stored_archive[0],
                            stored_archive[2],
                            stored_archive[3],
                            stored_archive[4],
                        )
                        if stored_archive[2] != archive_hash:
                            raise RuntimeError(
                                "Persisted source archive fingerprint differs from "
                                "the source evidence being compacted."
                            )
                        totals["documents_archived"] += 1
                        totals["original_bytes"] += len(archive_content)
                        totals["compressed_bytes"] += len(compressed)

                    if callable(progress_callback):
                        progress_callback({**totals, "phase": "Compacting source records and reconciliation payloads"}, batch_id)
                    last_id = 0
                    while True:
                        cur.execute(
                            """
                            SELECT id, raw_payload, normalized_payload,
                                   source_locator, source_sequence, source_text
                            FROM play_import_source_records
                            WHERE import_batch_id = %s AND id > %s
                            ORDER BY id
                            LIMIT %s
                            """,
                            (batch_id, last_id, safe_page_size),
                        )
                        rows = cur.fetchall()
                        if not rows:
                            break
                        for (
                            record_id, raw_payload, normalized_payload,
                            existing_locator, source_sequence, source_text,
                        ) in rows:
                            raw_payload = raw_payload or {}
                            normalized_payload = normalized_payload or {}
                            if isinstance(raw_payload, str):
                                raw_payload = json.loads(raw_payload)
                            if isinstance(normalized_payload, str):
                                normalized_payload = json.loads(normalized_payload)
                            locator = dict(existing_locator or {})
                            locator.update(_source_locator(raw_payload))
                            if source_sequence is not None:
                                locator.setdefault("source_sequence", source_sequence)
                            compact_raw = _strip_source_document_fields(raw_payload)
                            compact_normalized = _strip_source_document_fields(
                                normalized_payload
                            )
                            cur.execute(
                                """
                                UPDATE play_import_source_records
                                SET raw_payload = %s::jsonb,
                                    normalized_payload = %s::jsonb,
                                    source_document_id = %s,
                                    source_locator = %s::jsonb
                                WHERE id = %s AND import_batch_id = %s
                                """,
                                (
                                    json.dumps(compact_raw, ensure_ascii=False, default=str),
                                    json.dumps(compact_normalized, ensure_ascii=False, default=str),
                                    source_document_id,
                                    json.dumps(locator, ensure_ascii=False, default=str),
                                    record_id, batch_id,
                                ),
                            )
                            last_id = record_id
                            totals["records_compacted"] += 1

                    cur.execute(
                        """
                        SELECT r.id, r.proposed_payload, sr.source_locator
                        FROM play_import_reconciliations r
                        LEFT JOIN play_import_source_records sr
                          ON sr.id = r.source_record_id
                         AND sr.import_batch_id = r.import_batch_id
                        WHERE r.import_batch_id = %s
                          AND r.organization_id = %s
                        """,
                        (batch_id, organization_id),
                    )
                    for reconciliation_id, proposed_payload, source_locator in cur.fetchall():
                        compact_proposal = _strip_source_document_fields(
                            proposed_payload or {}
                        )
                        compact_proposal["source_locator"] = source_locator or {}
                        cur.execute(
                            """
                            UPDATE play_import_reconciliations
                            SET proposed_payload = %s::jsonb
                            WHERE id = %s AND organization_id = %s
                            """,
                            (
                                json.dumps(compact_proposal, ensure_ascii=False, default=str),
                                reconciliation_id, organization_id,
                            ),
                        )

                    cur.execute(
                        """
                        SELECT id, source_payload
                        FROM play_actions
                        WHERE source_record_id IN (
                            SELECT id FROM play_import_source_records
                            WHERE import_batch_id = %s
                        )
                          AND organization_id = %s
                        """,
                        (batch_id, organization_id),
                    )
                    for action_id, source_payload in cur.fetchall():
                        compact_action_payload = _strip_source_document_fields(
                            source_payload or {}
                        )
                        cur.execute(
                            """
                            UPDATE play_actions
                            SET source_payload = %s::jsonb
                            WHERE id = %s AND organization_id = %s
                            """,
                            (
                                json.dumps(
                                    compact_action_payload,
                                    ensure_ascii=False,
                                    default=str,
                                ),
                                action_id, organization_id,
                            ),
                        )
                    if callable(progress_callback):
                        progress_callback({**totals, "phase": "Finalizing batch metadata and preservation status"}, batch_id)
                    cur.execute(
                        """
                        UPDATE play_import_batches
                        SET source_document_id = %s,
                            source_metadata = COALESCE(source_metadata, '{}'::jsonb)
                                || %s::jsonb
                        WHERE id = %s AND organization_id = %s
                        """,
                        (
                            source_document_id,
                            json.dumps({
                                "legacy_source_backfilled": True,
                                "source_document_sha256": archive_hash,
                                "source_document_retention_days": 365 if source_document_id else None,
                            }),
                            batch_id, organization_id,
                        ),
                    )
                    _mark_source_document_preserved_if_batch_reviewed(
                        cur, organization_id, batch_id
                    )
        totals["batches_processed"] += 1
        if callable(progress_callback):
            progress_callback(dict(totals), batch_id)
        if callable(cancel_callback) and cancel_callback():
            totals["cancelled"] = True
            break
    return totals



def reclaim_compacted_source_storage(
    connection_factory,
    organization_id: int | None = None,
    progress_callback=None,
    cancel_callback=None,
) -> dict[str, Any]:
    """Physically reclaim PostgreSQL space after source payload compaction.

    This operation is intentionally separate from logical compaction. VACUUM
    FULL rewrites each affected table, takes an ACCESS EXCLUSIVE lock, and
    needs additional free disk space. It is only started after the selected
    organization's legacy source fields have been removed and a fresh backup
    has already been verified by the maintenance workflow.
    """
    document_fields = list(_SOURCE_DOCUMENT_RECORD_FIELDS)
    totals: dict[str, Any] = {
        "tables_rewritten": [],
        "bytes_before": 0,
        "bytes_after": 0,
        "bytes_reclaimed": 0,
        "preserved_skipped_source_records": 0,
        "preserved_skipped_reconciliations": 0,
        "preserved_skipped_actions": 0,
        "cancelled": False,
    }
    table_names = (
        "play_import_source_records",
        "play_import_reconciliations",
        "play_actions",
    )

    with connection_factory() as connection:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM play_import_batches
                WHERE (%s::integer IS NULL OR organization_id = %s)
                  AND source_document_id IS NULL
                  AND COALESCE(source_metadata->>'legacy_source_backfilled', 'false') <> 'true'
                  AND COALESCE(source_metadata->>'legacy_source_compaction_skipped', 'false') <> 'true'
                """,
                (organization_id, organization_id),
            )
            pending_batches = int(cur.fetchone()[0] or 0)
            if pending_batches:
                raise RuntimeError(
                    f"Storage reclamation was stopped: {pending_batches:,} "
                    "legacy import batch(es) still need source compaction."
                )

            # A batch explicitly marked as skipped because no recoverable
            # document snapshot exists must retain its original evidence. Those
            # rows are safe to carry through VACUUM FULL: PostgreSQL rewrites the
            # tables but keeps the live payloads intact. Any source payload not
            # tied to that exact preservation state still blocks reclamation.
            skipped_batch_predicate = """
                COALESCE(
                    b.id IS NOT NULL
                    AND b.source_document_id IS NULL
                    AND COALESCE(
                        b.source_metadata->>'legacy_source_compaction_skipped',
                        'false'
                    ) = 'true'
                    AND COALESCE(
                        b.source_metadata->>'legacy_source_archive_status',
                        ''
                    ) = 'no_document_snapshot_found',
                    FALSE
                )
            """

            cur.execute(
                f"""
                SELECT
                    COUNT(*) FILTER (
                        WHERE NOT ({skipped_batch_predicate})
                    ),
                    COUNT(*) FILTER (
                        WHERE {skipped_batch_predicate}
                    )
                FROM play_import_source_records sr
                LEFT JOIN play_import_batches b
                  ON b.id = sr.import_batch_id
                 AND b.organization_id = sr.organization_id
                WHERE (%s::integer IS NULL OR sr.organization_id = %s)
                  AND (
                      COALESCE(sr.raw_payload, '{{}}'::jsonb) ?| %s::text[]
                      OR COALESCE(sr.normalized_payload, '{{}}'::jsonb) ?| %s::text[]
                      OR COALESCE(sr.raw_payload, '{{}}'::jsonb) ? 'raw_payload'
                      OR COALESCE(sr.normalized_payload, '{{}}'::jsonb) ? 'raw_payload'
                  )
                """,
                (organization_id, organization_id, document_fields, document_fields),
            )
            source_counts = cur.fetchone() or (0, 0)
            remaining_source_records = int(source_counts[0] or 0)
            totals["preserved_skipped_source_records"] = int(source_counts[1] or 0)

            cur.execute(
                f"""
                SELECT
                    COUNT(*) FILTER (
                        WHERE NOT ({skipped_batch_predicate})
                    ),
                    COUNT(*) FILTER (
                        WHERE {skipped_batch_predicate}
                    )
                FROM play_import_reconciliations r
                LEFT JOIN play_import_batches b
                  ON b.id = r.import_batch_id
                 AND b.organization_id = r.organization_id
                WHERE (%s::integer IS NULL OR r.organization_id = %s)
                  AND (
                      COALESCE(r.proposed_payload, '{{}}'::jsonb) ?| %s::text[]
                      OR COALESCE(r.proposed_payload, '{{}}'::jsonb) ? 'raw_payload'
                  )
                """,
                (organization_id, organization_id, document_fields),
            )
            reconciliation_counts = cur.fetchone() or (0, 0)
            remaining_reconciliations = int(reconciliation_counts[0] or 0)
            totals["preserved_skipped_reconciliations"] = int(
                reconciliation_counts[1] or 0
            )

            cur.execute(
                f"""
                SELECT
                    COUNT(*) FILTER (
                        WHERE NOT ({skipped_batch_predicate})
                    ),
                    COUNT(*) FILTER (
                        WHERE {skipped_batch_predicate}
                    )
                FROM play_actions pa
                LEFT JOIN play_import_source_records sr
                  ON sr.id = pa.source_record_id
                 AND sr.organization_id = pa.organization_id
                LEFT JOIN play_import_batches b
                  ON b.id = sr.import_batch_id
                 AND b.organization_id = sr.organization_id
                WHERE (%s::integer IS NULL OR pa.organization_id = %s)
                  AND (
                      COALESCE(pa.source_payload, '{{}}'::jsonb) ?| %s::text[]
                      OR COALESCE(pa.source_payload, '{{}}'::jsonb) ? 'raw_payload'
                  )
                """,
                (organization_id, organization_id, document_fields),
            )
            action_counts = cur.fetchone() or (0, 0)
            remaining_actions = int(action_counts[0] or 0)
            totals["preserved_skipped_actions"] = int(action_counts[1] or 0)

            if any((
                remaining_source_records,
                remaining_reconciliations,
                remaining_actions,
            )):
                raise RuntimeError(
                    "Storage reclamation was stopped because oversized source "
                    "fields remain in legacy records "
                    f"(source records: {remaining_source_records:,}; "
                    f"reconciliation proposals: {remaining_reconciliations:,}; "
                    f"play actions: {remaining_actions:,}). "
                    "The source archive compaction must finish first."
                )

            cur.execute(
                """
                SELECT c.relname,
                       pg_total_relation_size(c.oid),
                       CASE
                           WHEN c.reltablespace = 0
                           THEN current_setting('data_directory')
                           ELSE pg_tablespace_location(c.reltablespace)
                       END AS storage_path
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname = ANY(%s::text[])
                  AND c.relkind = 'r'
                ORDER BY pg_total_relation_size(c.oid) DESC
                """,
                (list(table_names),),
            )
            relation_rows = cur.fetchall()

    found_tables = {row[0] for row in relation_rows}
    missing_tables = set(table_names) - found_tables
    if missing_tables:
        raise RuntimeError(
            "Storage reclamation could not verify required tables: "
            + ", ".join(sorted(missing_tables))
        )

    # VACUUM FULL rewrites one relation at a time. Require enough free space
    # on each relation's actual tablespace volume for its largest rewrite.
    for table_name, relation_bytes, storage_path in relation_rows:
        disk = shutil.disk_usage(storage_path)
        safety_margin = max(256 * 1024 * 1024, int(relation_bytes * 0.15))
        required_free = int(relation_bytes) + safety_margin
        if disk.free < required_free:
            raise RuntimeError(
                f"Storage reclamation was not started: {table_name} is "
                f"{relation_bytes / (1024 ** 3):.2f} GB and its storage volume "
                f"has only {disk.free / (1024 ** 3):.2f} GB free. "
                f"At least {required_free / (1024 ** 3):.2f} GB free is "
                "required for a safe table rewrite."
            )
        totals["bytes_before"] += int(relation_bytes)

    for table_name, _relation_bytes, _storage_path in relation_rows:
        if callable(cancel_callback) and cancel_callback():
            totals["cancelled"] = True
            break
        if callable(progress_callback):
            progress_callback(
                f"Reclaiming PostgreSQL storage: rewriting {table_name}. "
                "This table is temporarily locked; do not close the application."
            )
        try:
            # VACUUM cannot run inside a transaction block. Use a dedicated,
            # autocommit connection and fixed allow-listed identifiers.
            with connection_factory() as connection:
                connection.autocommit = True
                with connection.cursor() as cur:
                    # Fail rather than wait indefinitely behind another open view.
                    cur.execute("SET lock_timeout = '30s'")
                    cur.execute(f"VACUUM (FULL, ANALYZE) public.{table_name}")
                    cur.execute(
                        "SELECT pg_total_relation_size(%s::regclass)",
                        (f"public.{table_name}",),
                    )
                    after_bytes = int(cur.fetchone()[0] or 0)
            totals["tables_rewritten"].append(table_name)
            totals["bytes_after"] += after_bytes
        except Exception as error:
            totals["error"] = (
                f"Storage reclamation stopped while rewriting {table_name}: {error}"
            )
            break

    if (
        not totals["cancelled"]
        and not totals.get("error")
        and len(totals["tables_rewritten"]) == len(relation_rows)
    ):
        totals["bytes_reclaimed"] = max(
            0, totals["bytes_before"] - totals["bytes_after"]
        )
    return totals



def purge_expired_source_documents(
    connection_factory,
    limit: int = 100,
) -> int:
    """Expire source bytes only after intelligence is preserved and reviews close.

    The archive row and its fingerprint remain as provenance after the bytes are
    removed. Pending intelligence or reconciliation always blocks expiration.
    """
    safe_limit = max(1, min(int(limit), 1000))
    with connection_factory() as connection:
        with connection.transaction():
            with connection.cursor() as cur:
                cur.execute(
                    """
                    WITH eligible AS (
                        SELECT sd.id
                        FROM source_documents sd
                        WHERE sd.deleted_at IS NULL
                          AND sd.expires_at <= CURRENT_TIMESTAMP
                          AND sd.intelligence_status IN ('preserved', 'not_required')
                          AND NOT EXISTS (
                              SELECT 1
                              FROM play_import_batches b
                              JOIN play_import_reconciliations r
                                ON r.import_batch_id = b.id
                              WHERE b.source_document_id = sd.id
                                AND r.decision_status = 'pending'
                          )
                        ORDER BY sd.expires_at, sd.id
                        FOR UPDATE SKIP LOCKED
                        LIMIT %s
                    )
                    UPDATE source_documents sd
                    SET content_bytes = decode('', 'hex'),
                        compressed_size_bytes = 0,
                        deleted_at = CURRENT_TIMESTAMP
                    FROM eligible
                    WHERE sd.id = eligible.id
                    RETURNING sd.id
                    """,
                    (safe_limit,),
                )
                return len(cur.fetchall())



_SOURCE_STAT_HEADER_CODES = {
    "passing": {
        "att": "pass_attempts", "attempts": "pass_attempts",
        "cmp": "pass_completions", "comp": "pass_completions",
        "completions": "pass_completions", "yds": "pass_yards",
        "yards": "pass_yards", "td": "pass_touchdowns",
        "tds": "pass_touchdowns", "int": "interceptions_thrown",
        "ints": "interceptions_thrown", "sacks": "sacks_taken",
        "sack": "sacks_taken", "long": "pass_long",
        "longest": "pass_long", "first downs": "pass_first_downs",
    },
    "rushing": {
        "att": "rush_attempts", "attempts": "rush_attempts",
        "car": "rush_attempts", "carries": "rush_attempts",
        "yds": "rush_yards", "yards": "rush_yards",
        "td": "rush_touchdowns", "tds": "rush_touchdowns",
        "long": "rush_long", "longest": "rush_long",
        "fum": "rush_fumbles", "fumbles": "rush_fumbles",
        "first downs": "rush_first_downs",
        "no": "rush_attempts", "net": "rush_yards",
    },
    "receiving": {
        "rec": "receptions", "receptions": "receptions",
        "no": "receptions", "tar": "targets",
        "yds": "receiving_yards", "yards": "receiving_yards",
        "td": "receiving_touchdowns", "tds": "receiving_touchdowns",
        "long": "receiving_long", "longest": "receiving_long",
        "tgts": "targets", "tgt": "targets", "targets": "targets",
        "first downs": "receiving_first_downs",
    },
    "defense": {
        "solo": "tackles_solo", "sol": "tackles_solo",
        "ast": "tackles_assisted", "assists": "tackles_assisted",
        "tot": "tackles_total", "total": "tackles_total",
        "tackles": "tackles_total", "tfl": "tackles_for_loss",
        "sacks": "sacks", "sack": "sacks",
        "int": "interceptions", "ints": "interceptions",
        "pbu": "passes_defended", "pd": "passes_defended",
        "passes defended": "passes_defended",
        "ff": "forced_fumbles", "forced fumbles": "forced_fumbles",
        "fr": "fumble_recoveries", "fumble recoveries": "fumble_recoveries",
        "qbh": "quarterback_hits", "qb hits": "quarterback_hits",
    },
    "kicking": {
        "fgm": "field_goals_made", "fg made": "field_goals_made",
        "fga": "field_goal_attempts", "fg att": "field_goal_attempts",
        "xpm": "extra_points_made", "pat made": "extra_points_made",
        "xpa": "extra_point_attempts", "pat att": "extra_point_attempts",
        "long": "field_goal_long",
    },
    "punting": {
        "att": "punt_attempts", "punts": "punt_attempts",
        "no": "punt_attempts",
        "yds": "punt_yards", "yards": "punt_yards",
        "net": "punt_net_yards", "net yds": "punt_net_yards",
        "long": "punt_long", "in20": "punts_inside_20",
        "in 20": "punts_inside_20", "tb": "punt_touchbacks",
        "touchbacks": "punt_touchbacks",
    },
    "kick_returns": {
        "ret": "kick_returns", "returns": "kick_returns",
        "yds": "kick_return_yards", "yards": "kick_return_yards",
        "long": "kick_return_long", "td": "kick_return_touchdowns",
        "tds": "kick_return_touchdowns",
    },
    "punt_returns": {
        "ret": "punt_returns", "returns": "punt_returns",
        "yds": "punt_return_yards", "yards": "punt_return_yards",
        "long": "punt_return_long", "td": "punt_return_touchdowns",
        "tds": "punt_return_touchdowns",
    },
}
_TEAM_STAT_HEADER_CODES = {
    "first downs": "team_first_downs",
    "rush first downs": "team_rush_first_downs",
    "rushing first downs": "team_rush_first_downs",
    "pass first downs": "team_pass_first_downs",
    "passing first downs": "team_pass_first_downs",
    "rush yds": "team_rush_yards", "rushing yards": "team_rush_yards",
    "pass yds": "team_pass_yards", "passing yards": "team_pass_yards",
    "total offense": "team_total_yards", "total yards": "team_total_yards",
    "total offense yards": "team_total_yards",
    "net yards rushing": "team_rush_yards",
    "net yards passing": "team_pass_yards",
    "rushing attempts": "team_rush_attempts",
    "total offense plays": "team_plays",
    "time of possession": "time_of_possession_seconds",
    "turnovers": "turnovers", "takeaways": "takeaways",
    "sacks": "sacks_team", "team sacks": "sacks_team",
    "tfl": "tackles_for_loss_team", "tackles for loss": "tackles_for_loss_team",
    "penalties": "penalties_team", "penalty yards": "penalty_yards_team",
    "punts": "punts_team", "gross punt yards": "gross_punt_yards_team",
    "net punt yards": "net_punt_yards_team",
    "kick return yards": "kickoff_return_yards_team",
    "punt return yards": "punt_return_yards_team",
    "blocked kicks": "blocked_kicks",
    "third down attempts": "third_down_attempts",
    "third down conversions": "third_down_conversions",
    "thirddown conversions": "third_down_conversions",
    "fourth down attempts": "fourth_down_attempts",
    "fourth down conversions": "fourth_down_conversions",
    "fourthdown conversions": "fourth_down_conversions",
}

_TEAM_STAT_GROUP_HEADER_CODES = {
    "first downs": {
        "total": "team_first_downs",
        "rushing": "team_rush_first_downs",
        "passing": "team_pass_first_downs",
    },
    "rushing": {
        "total net": "team_rush_yards",
        "attempts": "team_rush_attempts",
    },
    "passing": {
        "total net": "team_pass_yards",
    },
    "total offense": {
        "yards": "team_total_yards",
        "plays": "team_plays",
        "avg play": "team_yards_per_play",
    },
    "miscellaneous": {
        "poss time": "time_of_possession_seconds",
        "time of possession": "time_of_possession_seconds",
    },
}


def _team_stat_group_from_heading(label):
    key = _header_key(label)
    return {
        "first downs": "first downs",
        "rushing": "rushing",
        "passing": "passing",
        "total offense": "total offense",
        "punting": "punting",
        "kickoffs": "kickoffs",
        "returns": "returns",
        "miscellaneous": "miscellaneous",
        "penalties": "penalties",
        "time of possession": "time of possession",
        "kicking": "kicking",
        "turnovers": "turnovers",
    }.get(key)


def _team_stat_label_column(headers, rows, team_columns):
    """Find the statistic-label column in two-team transposed box-score tables.

    PrestoSports StatView can place the statistic label between the two team
    columns (Team A | Statistic | Team B), while other providers put it first.
    Only choose a column when its row values contain recognizable stat labels.
    """
    team_indices = {item[0] for item in team_columns}
    recognized_labels = set(_TEAM_STAT_HEADER_CODES) | {
        "net yards rushing", "net yards passing", "rushing attempts",
        "third down efficiency", "fourth down efficiency",
        "third down conversions", "fourth down conversions",
    }
    recognized_labels.update(
        key for (scope, group, key) in _COMPOUND_SOURCE_STAT_COMPONENTS
        if scope == "team" and group is None
    )
    candidates = []
    for index, _header in enumerate(headers):
        if index in team_indices:
            continue
        score = 0
        for row_item in rows:
            values = list(row_item.get("values") or [])
            if index < len(values) and _header_key(values[index]) in recognized_labels:
                score += 1
        if score:
            candidates.append((score, index))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    return candidates[0][1]


def _source_stat_numeric_value(value):
    """Parse only an unambiguous scalar; dash/blank remains unknown, not zero."""
    text = _clean(value)
    if not text or text.casefold() in {"-", "—", "–", "n/a", "na", "none", "null"}:
        return None
    time_match = re.fullmatch(r"(\d{1,3}):([0-5]\d)", text)
    if time_match:
        return float(int(time_match.group(1)) * 60 + int(time_match.group(2)))
    text = text.replace(",", "").replace("%", "").strip()
    text = re.sub(r"(?i)\s*(?:yards?|yds?)$", "", text).strip()
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _source_stat_header_code(stat_group, header, stat_scope):
    key = _header_key(header)
    if stat_scope == "team":
        group_key = _header_key(stat_group or "")
        return (
            _TEAM_STAT_GROUP_HEADER_CODES.get(group_key, {}).get(key)
            or _TEAM_STAT_HEADER_CODES.get(key)
        )
    return _SOURCE_STAT_HEADER_CODES.get(stat_group or "", {}).get(key)


_COMPOUND_SOURCE_STAT_COMPONENTS = {
    ("player", "passing", "cai"): (
        ("pass_completions", "Completions"),
        ("pass_attempts", "Attempts"),
        ("interceptions_thrown", "Interceptions"),
    ),
    ("player", "passing", "completionsattemptsint"): (
        ("pass_completions", "Completions"),
        ("pass_attempts", "Attempts"),
        ("interceptions_thrown", "Interceptions"),
    ),
    ("player", "defense", "sacksyds"): (
        ("sacks", "Sacks"),
        ("sack_yards", "Sack Yards"),
    ),
    ("player", "defense", "tflyds"): (
        ("tackles_for_loss", "Tackles for Loss"),
        ("tfl_yards", "TFL Yards"),
    ),
    ("player", "defense", "fryds"): (
        ("fumble_recoveries", "Fumble Recoveries"),
        ("fumble_return_yards", "Fumble Return Yards"),
    ),
    ("player", "defense", "intyds"): (
        ("interceptions", "Interceptions"),
        ("interception_return_yards", "Interception Return Yards"),
    ),
    ("team", "penalties", "total yds"): (
        ("penalties_team", "Penalties"),
        ("penalty_yards_team", "Penalty Yards"),
    ),
    ("team", "penalties", "total yards"): (
        ("penalties_team", "Penalties"),
        ("penalty_yards_team", "Penalty Yards"),
    ),
    ("team", "kickoffs", "total yds"): (
        ("kickoffs_team", "Kickoffs"),
        ("kickoff_yards_team", "Kickoff Yards"),
    ),
    ("team", "kickoffs", "total yards"): (
        ("kickoffs_team", "Kickoffs"),
        ("kickoff_yards_team", "Kickoff Yards"),
    ),
    ("team", None, "punt total yds tds"): (
        ("punt_returns_team", "Punt Returns"),
        ("punt_return_yards_team", "Punt Return Yards"),
        ("punt_return_touchdowns_team", "Punt Return Touchdowns"),
    ),
    ("team", None, "kickoff total yds tds"): (
        ("kickoff_returns_team", "Kickoff Returns"),
        ("kickoff_return_yards_team", "Kickoff Return Yards"),
        ("kickoff_return_touchdowns_team", "Kickoff Return Touchdowns"),
    ),
    ("team", None, "int total yds tds"): (
        ("interceptions_team", "Interceptions"),
        ("interception_return_yards_team", "Interception Return Yards"),
        ("interception_return_touchdowns_team", "Interception Return Touchdowns"),
    ),
    ("team", None, "fumble total yds tds"): (
        ("fumble_returns_team", "Fumble Returns"),
        ("fumble_return_yards_team", "Fumble Return Yards"),
        ("fumble_return_touchdowns_team", "Fumble Return Touchdowns"),
    ),
    ("team", None, "compattint"): (
        ("team_pass_completions", "Completions"),
        ("team_pass_attempts", "Attempts"),
        ("team_interceptions_thrown", "Interceptions"),
    ),
    # SIDEARM game books (including Linfield and Harding) use punctuation-
    # separated abbreviations that normalize to "comp att int".
    ("team", None, "comp att int"): (
        ("team_pass_completions", "Completions"),
        ("team_pass_attempts", "Attempts"),
        ("team_interceptions_thrown", "Interceptions"),
    ),
    ("team", None, "att comp int"): (
        ("team_pass_attempts", "Attempts"),
        ("team_pass_completions", "Completions"),
        ("team_interceptions_thrown", "Interceptions"),
    ),
    ("player", "passing", "comp att int"): (
        ("pass_completions", "Completions"),
        ("pass_attempts", "Attempts"),
        ("interceptions_thrown", "Interceptions"),
    ),
    ("player", "passing", "att comp int"): (
        ("pass_attempts", "Attempts"),
        ("pass_completions", "Completions"),
        ("interceptions_thrown", "Interceptions"),
    ),
    ("team", None, "attcompint"): (
        ("team_pass_attempts", "Attempts"),
        ("team_pass_completions", "Completions"),
        ("team_interceptions_thrown", "Interceptions"),
    ),
    ("team", None, "fumbles lost"): (
        ("team_fumbles", "Fumbles"),
        ("team_fumbles_lost", "Fumbles Lost"),
    ),
    ("team", None, "penalties yds"): (
        ("penalties_team", "Penalties"),
        ("penalty_yards_team", "Penalty Yards"),
    ),
    ("team", None, "punts yds"): (
        ("punts_team", "Punts"),
        ("gross_punt_yards_team", "Punt Yards"),
    ),
    ("team", None, "kickoffs yds"): (
        ("kickoffs_team", "Kickoffs"),
        ("kickoff_yards_team", "Kickoff Yards"),
    ),
    ("team", None, "3rd down conv"): (
        ("third_down_conversions", "Third Down Conversions"),
        ("third_down_attempts", "Third Down Attempts"),
    ),
    ("team", None, "3rd down conversions"): (
        ("third_down_conversions", "Third Down Conversions"),
        ("third_down_attempts", "Third Down Attempts"),
    ),
    ("team", None, "3rddown conversions"): (
        ("third_down_conversions", "Third Down Conversions"),
        ("third_down_attempts", "Third Down Attempts"),
    ),
    ("team", None, "4th down conversions"): (
        ("fourth_down_conversions", "Fourth Down Conversions"),
        ("fourth_down_attempts", "Fourth Down Attempts"),
    ),
    ("team", None, "4th down conv"): (
        ("fourth_down_conversions", "Fourth Down Conversions"),
        ("fourth_down_attempts", "Fourth Down Attempts"),
    ),
    ("team", None, "sacks total yds"): (
        ("sacks_team", "Team Sacks"),
        ("sack_yards_team", "Team Sack Yards"),
    ),
    ("team", None, "sacksyards lost"): (
        ("sacks_team", "Team Sacks"),
        ("sack_yards_team", "Team Sack Yards"),
    ),
    ("team", None, "redzone scores chances"): (
        ("red_zone_scores", "Red Zone Scores"),
        ("red_zone_attempts", "Red Zone Chances"),
    ),
    ("team", None, "red zone scores chances"): (
        ("red_zone_scores", "Red Zone Scores"),
        ("red_zone_attempts", "Red Zone Chances"),
    ),
    ("team", None, "pat total made"): (
        ("extra_point_attempts_team", "Extra Point Attempts"),
        ("extra_points_made_team", "Extra Points Made"),
    ),
    ("team", None, "2pt conversion total made"): (
        ("two_point_attempts_team", "Two-Point Attempts"),
        ("two_point_conversions_team", "Two-Point Conversions"),
    ),
    ("team", None, "field goals total made"): (
        ("field_goal_attempts_team", "Field Goal Attempts"),
        ("field_goals_made_team", "Field Goals Made"),
    ),
    ("team", None, "completionsattemptsint"): (
        ("team_pass_completions", "Completions"),
        ("team_pass_attempts", "Attempts"),
        ("team_interceptions_thrown", "Interceptions"),
    ),
    ("team", None, "fumbles numberlost"): (
        ("team_fumbles", "Fumbles"),
        ("team_fumbles_lost", "Fumbles Lost"),
    ),
    ("team", None, "penalties number yards"): (
        ("penalties_team", "Penalties"),
        ("penalty_yards_team", "Penalty Yards"),
    ),
    ("team", None, "penalties numberyards"): (
        ("penalties_team", "Penalties"),
        ("penalty_yards_team", "Penalty Yards"),
    ),
    ("team", None, "puntsyards"): (
        ("punts_team", "Punts"),
        ("gross_punt_yards_team", "Punt Yards"),
    ),
    ("team", None, "kickoffyards"): (
        ("kickoffs_team", "Kickoffs"),
        ("kickoff_yards_team", "Kickoff Yards"),
    ),
    ("team", None, "punt returns numberyardstd"): (
        ("punt_returns_team", "Punt Returns"),
        ("punt_return_yards_team", "Punt Return Yards"),
        ("punt_return_touchdowns_team", "Punt Return Touchdowns"),
    ),
    ("team", None, "kickoff returns numberydstd"): (
        ("kickoff_returns_team", "Kickoff Returns"),
        ("kickoff_return_yards_team", "Kickoff Return Yards"),
        ("kickoff_return_touchdowns_team", "Kickoff Return Touchdowns"),
    ),
    ("team", None, "interceptions numberydstd"): (
        ("interceptions_team", "Interceptions"),
        ("interception_return_yards_team", "Interception Return Yards"),
        ("interception_return_touchdowns_team", "Interception Return Touchdowns"),
    ),
    ("team", None, "fumble returns numberydstd"): (
        ("fumble_returns_team", "Fumble Returns"),
        ("fumble_return_yards_team", "Fumble Return Yards"),
        ("fumble_return_touchdowns_team", "Fumble Return Touchdowns"),
    ),
    ("team", None, "third down efficiency"): (
        ("third_down_conversions", "Third Down Conversions"),
        ("third_down_attempts", "Third Down Attempts"),
    ),
    ("team", None, "third down conversions"): (
        ("third_down_conversions", "Third Down Conversions"),
        ("third_down_attempts", "Third Down Attempts"),
    ),
    ("team", None, "thirddown conversions"): (
        ("third_down_conversions", "Third Down Conversions"),
        ("third_down_attempts", "Third Down Attempts"),
    ),
    ("team", None, "fourth down efficiency"): (
        ("fourth_down_conversions", "Fourth Down Conversions"),
        ("fourth_down_attempts", "Fourth Down Attempts"),
    ),
    ("team", None, "fourthdown conversions"): (
        ("fourth_down_conversions", "Fourth Down Conversions"),
        ("fourth_down_attempts", "Fourth Down Attempts"),
    ),
    ("team", None, "redzone scores chances"): (
        ("red_zone_scores", "Red Zone Scores"),
        ("red_zone_attempts", "Red Zone Chances"),
    ),
    ("team", None, "redzone scoreschances"): (
        ("red_zone_scores", "Red Zone Scores"),
        ("red_zone_attempts", "Red Zone Chances"),
    ),
    ("team", None, "sacks by numberyards"): (
        ("sacks_team", "Team Sacks"),
        ("sack_yards_team", "Team Sack Yards"),
    ),
    ("team", None, "pat kicks"): (
        ("extra_points_made_team", "Extra Points Made"),
        ("extra_point_attempts_team", "Extra Point Attempts"),
    ),
    ("team", None, "2pts conversions"): (
        ("two_point_conversions_team", "Two-Point Conversions"),
        ("two_point_attempts_team", "Two-Point Attempts"),
    ),
    ("team", None, "field goals"): (
        ("field_goals_made_team", "Field Goals Made"),
        ("field_goal_attempts_team", "Field Goal Attempts"),
    ),
    ("team", None, "rushesyards net"): (
        ("team_rush_attempts", "Rushing Attempts"),
        ("team_rush_yards", "Net Rushing Yards"),
    ),
    ("team", None, "total offense playsyards"): (
        ("team_plays", "Offensive Plays"),
        ("team_total_yards", "Total Offense Yards"),
    ),
}


def _source_stat_components(stat_group, stat_scope, header, raw_value, intelligence_mappings=None):
    """Expand a provider's compound stat cell only when its header defines it.

    Each returned component retains the original raw cell and gets its own
    canonical stat code/value. Unknown or malformed compounds remain reviewable
    rather than being guessed into a scalar.
    """
    label = _clean(header)
    key = _header_key(label)
    group = _clean(stat_group).casefold() if stat_group else None
    raw = _clean(raw_value)
    spec = _COMPOUND_SOURCE_STAT_COMPONENTS.get((stat_scope, group, key))
    if spec is None and stat_scope == "team":
        spec = _COMPOUND_SOURCE_STAT_COMPONENTS.get(("team", None, key))
    if spec is not None:
        missing = raw.casefold() in {"", "-", "—", "–", "n/a", "na", "none", "null"}
        if missing:
            parts = [None] * len(spec)
        else:
            number = r"\d+(?:\.\d+)?"
            primary_value = re.sub(
                r"\s*\(\s*[+-]?\d+(?:\.\d+)?\s*%\s*\)\s*$",
                "",
                raw,
            )
            pattern = rf"\s*{number}(?:\s*(?:-|–|/|of)\s*{number}){{{len(spec) - 1}}}\s*%?\s*"
            if not re.fullmatch(pattern, primary_value, re.I):
                return [
                    (stat_code, None, f"{label} — {component_label}")
                    for stat_code, component_label in spec
                ]
            parts = [
                float(value)
                for value in re.findall(number, primary_value)
            ]
        return [
            (stat_code, value, f"{label} — {component_label}")
            for (stat_code, component_label), value in zip(spec, parts)
        ]

    if key == "time of possession" and stat_scope == "team":
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
        if match:
            return [(
                "time_of_possession_seconds",
                float(int(match.group(1)) * 60 + int(match.group(2))),
                label,
            )]
        return [("time_of_possession_seconds", None, label)]

    stat_code = _source_stat_header_code(group, label, stat_scope)
    if not stat_code:
        mappings = intelligence_mappings or {}
        mapping_key = f"{stat_scope}|{group or ''}|{key}"
        stat_code = mappings.get(mapping_key)
        if not stat_code and stat_scope == "team":
            stat_code = mappings.get(f"team||{key}")
        if (
            stat_code not in STAT_BY_CODE
            or STAT_BY_CODE[stat_code].scope != stat_scope
        ):
            stat_code = None
    return [
        (
            stat_code,
            _source_stat_numeric_value(raw),
            label,
        )
    ]


def _source_section_team_label(section, row, headers):
    keys = {_header_key(header): index for index, header in enumerate(headers)}
    for key in ("team", "team name", "school"):
        if key in keys and keys[key] < len(row):
            value = _clean(row[keys[key]])
            if value:
                return value
    context = " ".join((
        _clean(section.get("source_table_heading")),
        _clean(section.get("source_table_caption")),
    ))
    return context or None


def _source_section_player_identity(section, row, headers, participants, team_id):
    keys = {_header_key(header): index for index, header in enumerate(headers)}
    player_index = next(
        (keys[key] for key in ("player", "player name", "name", "athlete")
         if key in keys),
        None,
    )
    if player_index is None or player_index >= len(row):
        return None, None, None, "unresolved"
    player_name = _clean(row[player_index])
    # PDF game books commonly punctuate aggregate rows as "Totals:".
    # Normalize terminal punctuation before identity matching so a summary
    # can never become an auto-created player.
    summary_identity = re.sub(r"[\s:;,.]+$", "", player_name).casefold()
    if not summary_identity or summary_identity in {
        "team", "teams", "total", "totals", "team total", "team totals",
        "opponent", "opponents",
    }:
        return player_name or None, None, None, "not_applicable"
    jersey_index = next(
        (
            index for index, header in enumerate(headers)
            if _header_key(header) in {"jersey", "jersey number", "player number"}
            or _clean(header) == "#"
        ),
        None,
    )
    jersey = (
        _clean(row[jersey_index]).lstrip("#").strip()
        if jersey_index is not None and jersey_index < len(row) else None
    )
    if not jersey:
        match = re.match(r"^#?(\d{1,2})\s+(.+)$", player_name)
        if match:
            jersey, player_name = match.group(1), match.group(2).strip()
    matches = [
        item for item in participants
        if _name_matches(player_name, item)
        and (
            team_id is None or item.get("team_id") in {None, team_id}
        )
        and (
            not jersey
            or str(item.get("jersey_number_snapshot") or "").lstrip("0")
               == str(jersey).lstrip("0")
        )
    ]
    identities = {
        (item.get("participation_id"), item.get("player_id"), item.get("team_id"))
        for item in matches
    }
    if len(identities) == 1:
        participation_id, player_id, resolved_team_id = next(iter(identities))
        return player_name, jersey or None, {
            "participation_id": participation_id,
            "player_id": player_id,
            "team_id": resolved_team_id,
        }, "matched" if participation_id is not None else "unmatched"
    return player_name, jersey or None, None, "ambiguous" if matches else "unmatched"


def _persist_source_sections(
    cur, organization_id, game_id, batch_id, source_document_id, records,
):
    """Persist structured source tables without treating them as play events."""
    sections = records[0].get("source_sections") if records else None
    if not isinstance(sections, list):
        return {}
    section_ids = {}
    for section_index, section in enumerate(sections):
        rows = section.get("rows") or []
        source_table_index = section.get("source_table_index")
        cur.execute(
            """
            INSERT INTO play_import_source_sections (
                organization_id, game_id, import_batch_id, source_document_id,
                section_index, section_type, stat_group, source_table_index,
                source_page, title, headers, rows, source_metadata,
                source_locator, extraction_status, interpretation_status
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s)
            ON CONFLICT (import_batch_id, section_index) DO UPDATE SET
                section_type = EXCLUDED.section_type,
                stat_group = EXCLUDED.stat_group,
                source_table_index = EXCLUDED.source_table_index,
                source_page = EXCLUDED.source_page,
                title = EXCLUDED.title,
                headers = EXCLUDED.headers,
                rows = EXCLUDED.rows,
                source_metadata = EXCLUDED.source_metadata,
                source_locator = EXCLUDED.source_locator,
                extraction_status = EXCLUDED.extraction_status,
                interpretation_status = EXCLUDED.interpretation_status,
                updated_at = CURRENT_TIMESTAMP
            RETURNING id
            """,
            (
                organization_id, game_id, batch_id, source_document_id,
                section_index, _clean(section.get("section_type")) or "unknown",
                section.get("stat_group"), source_table_index,
                section.get("source_page"),
                _clean(section.get("source_table_heading"))
                or _clean(section.get("source_table_caption")) or None,
                json.dumps(section.get("headers") or [], ensure_ascii=False),
                json.dumps(rows, ensure_ascii=False),
                json.dumps({
                    key: value for key, value in section.items()
                    if key not in {"headers", "rows"}
                }, ensure_ascii=False),
                json.dumps(
                    section.get("source_locator") or {
                        "source_table_index": source_table_index,
                        "source_page": section.get("source_page"),
                    },
                    ensure_ascii=False,
                ),
                _clean(section.get("extraction_status")) or "raw_section_extracted",
                _clean(section.get("interpretation_status")) or "unreconciled",
            ),
        )
        section_ids[section_index] = cur.fetchone()[0]
    return section_ids


def _persist_source_stat_observations(
    cur, connection, organization_id, game_id, batch_id,
    source_document_id, records, participants, game_teams,
    source_section_ids=None, intelligence_mappings=None,
):
    """Persist typed box-score cells separately from chronological play events."""
    sections = records[0].get("source_sections") if records else None
    if not isinstance(sections, list) or not sections:
        return 0
    seed_global_stat_catalog(connection)
    team_ids = [team["id"] for team in game_teams]
    inserted = 0

    def resolve_source_team(label):
        label = _clean(label)
        if not label:
            return None, "unresolved"
        resolution = resolve_team(
            cur, organization_id, label, allowed_team_ids=team_ids
        )
        if resolution.get("status") == "matched":
            return resolution.get("team_id"), "matched"
        return None, "ambiguous" if resolution.get("status") == "ambiguous" else "unmatched"

    def persist_observation(
        *, section_id, section, section_type, group, stat_scope,
        row_index, row_payload, team_label, team_id, player_name, jersey,
        player_match, identity_status, source_stat_label, stat_code,
        raw_value, numeric_value, column_index, component_index, notes=None,
    ):
        nonlocal inserted
        definition_id = None
        if stat_code:
            cur.execute(
                """
                SELECT id FROM stat_definitions
                WHERE stat_code = %s
                  AND (organization_id = %s OR organization_id IS NULL)
                  AND scope = %s AND is_active = TRUE
                ORDER BY CASE WHEN organization_id = %s THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (stat_code, organization_id, stat_scope, organization_id),
            )
            found = cur.fetchone()
            definition_id = found[0] if found else None
        mapping_status = (
            "mapped" if stat_code and definition_id else
            "unsupported" if stat_code else "unmapped"
        )
        if notes is None and numeric_value is None:
            notes = (
                "Compound source value did not match its expected structure; "
                "original value retained for review."
                if stat_code is None and source_stat_label != _clean(source_stat_label)
                else "Value is not a single numeric scalar; retained for review."
            )
        match = player_match or {}
        cur.execute(
            """
            INSERT INTO play_import_stat_observations (
                organization_id, game_id, import_batch_id,
                source_document_id, source_section_id,
                source_section_type, stat_group, stat_scope,
                source_table_index, source_row_index, source_column_index,
                source_team_label, team_id, source_player_name,
                source_jersey_number, player_id,
                game_player_participation_id, source_stat_label,
                stat_code, stat_definition_id, raw_value, numeric_value,
                identity_status, mapping_status, source_row_payload,
                source_locator, notes
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s::jsonb, %s::jsonb, %s)
            ON CONFLICT DO NOTHING
            """,
            (
                organization_id, game_id, batch_id, source_document_id,
                section_id, section_type, group, stat_scope,
                section.get("source_table_index"), row_index, column_index,
                team_label, team_id, player_name, jersey,
                match.get("player_id"), match.get("participation_id"),
                source_stat_label, stat_code, definition_id, raw_value,
                numeric_value, identity_status, mapping_status,
                json.dumps(row_payload, ensure_ascii=False),
                json.dumps({
                    "source_table_index": section.get("source_table_index"),
                    "source_row_index": row_index,
                    "source_column_index": column_index,
                    "source_component_index": component_index,
                }),
                notes,
            ),
        )
        inserted += max(cur.rowcount, 0)

    for section_index, section in enumerate(sections):
        section_id = (source_section_ids or {}).get(section_index)
        section_type = _clean(section.get("section_type"))
        if section_type not in {"team_statistics", "player_statistics"}:
            continue
        headers = list(section.get("headers") or [])
        rows = section.get("rows") or []
        stat_scope = "team" if section_type == "team_statistics" else "player"
        group = _clean(section.get("stat_group")) or None
        keys = [_header_key(header) for header in headers]
        identity_headers = {
            "team", "team name", "school", "player", "player name",
            "name", "athlete", "#", "jersey", "jersey number",
            "player number", "pos", "position", "class", "year",
        }
        team_columns = []
        if stat_scope == "team":
            for index, header in enumerate(headers):
                team_id, _team_status = resolve_source_team(header)
                if team_id is not None:
                    team_columns.append((index, _clean(header), team_id))
        team_stat_label_column = (
            _team_stat_label_column(headers, rows, team_columns)
            if stat_scope == "team" and team_columns else None
        )
        transposed = team_stat_label_column is not None
        transposed_group = group

        for row_item in rows:
            row_index = int(row_item.get("source_row_index") or 0)
            values = list(row_item.get("values") or [])
            if not values:
                continue
            row_payload = {
                "section_type": section_type,
                "stat_group": group,
                "headers": headers,
                "values": values,
                "source_table_index": section.get("source_table_index"),
                "source_row_index": row_index,
            }

            if transposed:
                row_stat_label = (
                    _clean(values[team_stat_label_column])
                    if team_stat_label_column is not None
                    and team_stat_label_column < len(values) else ""
                )
                if row_stat_label and not any(
                    _clean(values[column_index])
                    for column_index, _team_label, _team_id in team_columns
                    if column_index < len(values)
                ):
                    heading_group = _team_stat_group_from_heading(row_stat_label)
                    if heading_group:
                        transposed_group = heading_group
                        continue
                row_payload["stat_group"] = transposed_group
                for column_index, team_label, team_id in team_columns:
                    if column_index >= len(values):
                        continue
                    raw_value = _clean(values[column_index])
                    if not raw_value:
                        continue
                    components = _source_stat_components(
                        transposed_group, "team", row_stat_label, raw_value,
                        intelligence_mappings=intelligence_mappings,
                    )
                    for component_index, (stat_code, numeric_value, component_label) in enumerate(components):
                        persist_observation(
                            section_id=section_id, section=section,
                            section_type=section_type, group=transposed_group,
                            stat_scope="team", row_index=row_index,
                            row_payload=row_payload, team_label=team_label,
                            team_id=team_id, player_name=None, jersey=None,
                            player_match=None, identity_status="matched",
                            source_stat_label=component_label,
                            stat_code=stat_code, raw_value=raw_value,
                            numeric_value=numeric_value,
                            column_index=column_index,
                            component_index=component_index,
                        )
                continue

            team_label = _source_section_team_label(section, values, headers)
            if team_label and resolve_source_team(team_label)[0] is None:
                section_context = " ".join((
                    _clean(section.get("source_table_heading")),
                    _clean(section.get("source_table_caption")),
                ))
                for candidate_team in game_teams:
                    aliases = [
                        candidate_team.get("name"),
                        candidate_team.get("abbreviation"),
                        *(candidate_team.get("aliases") or []),
                    ]
                    matched_alias = next((
                        _clean(alias) for alias in aliases
                        if _clean(alias)
                        and re.search(
                            r"(?<![A-Za-z0-9])" + re.escape(_clean(alias))
                            + r"(?![A-Za-z0-9])",
                            section_context, re.I,
                        )
                    ), None)
                    if matched_alias:
                        team_label = matched_alias
                        break
            team_id, _team_status = resolve_source_team(team_label)
            player_name = jersey = None
            player_match = None
            identity_status = "not_applicable"
            if stat_scope == "player":
                player_name, jersey, player_match, identity_status = (
                    _source_section_player_identity(
                        section, values, headers, participants, team_id
                    )
                )
                if player_match and team_id is None:
                    team_id = player_match.get("team_id")
                if (
                    player_match is None and team_id is not None
                    and player_name
                    and identity_status in {"unmatched", "ambiguous"}
                ):
                    ensured = _ensure_import_player_membership(
                        cur, organization_id, game_id, player_name,
                        jersey, team_id,
                    )
                    if ensured.get("status") in {"created", "matched"}:
                        player_match = {
                            "player_id": ensured["player_id"],
                            "participation_id": ensured["participation_id"],
                            "team_id": ensured["team_id"],
                        }
                        identity_status = "matched"

            for column_index, (header, raw_value) in enumerate(zip(headers, values)):
                label = _clean(header)
                if (
                    not label or label == "#"
                    or _header_key(label) in identity_headers
                ):
                    continue
                raw_value = _clean(raw_value)
                if not raw_value:
                    continue
                components = _source_stat_components(
                    group, stat_scope, label, raw_value,
                    intelligence_mappings=intelligence_mappings,
                )
                for component_index, (stat_code, numeric_value, component_label) in enumerate(components):
                    persist_observation(
                        section_id=section_id, section=section,
                        section_type=section_type, group=group,
                        stat_scope=stat_scope, row_index=row_index,
                        row_payload=row_payload, team_label=team_label,
                        team_id=team_id, player_name=player_name,
                        jersey=jersey, player_match=player_match,
                        identity_status=identity_status,
                        source_stat_label=component_label,
                        stat_code=stat_code, raw_value=raw_value,
                        numeric_value=numeric_value,
                        column_index=column_index,
                        component_index=component_index,
                    )
    return inserted



def _append_batch_review_event(
    cur,
    organization_id: int,
    batch_id: int,
    item_type: str,
    item_id: int,
    action: str,
    reviewer_user_id: int | None,
    before_payload: Mapping[str, Any] | None = None,
    after_payload: Mapping[str, Any] | None = None,
):
    """Append a review event to the existing import-batch metadata archive."""
    cur.execute(
        """
        UPDATE play_import_batches
        SET source_metadata = jsonb_set(
            COALESCE(source_metadata, '{}'::jsonb),
            '{review_history}',
            (
                CASE
                    WHEN jsonb_typeof(COALESCE(source_metadata->'review_history', '[]'::jsonb)) = 'array'
                    THEN COALESCE(source_metadata->'review_history', '[]'::jsonb)
                    ELSE '[]'::jsonb
                END
                || jsonb_build_array(jsonb_build_object(
                    'item_type', %s::text,
                    'item_id', %s::bigint,
                    'action', %s::text,
                    'reviewer_user_id', %s::integer,
                    'reviewed_at', CURRENT_TIMESTAMP,
                    'before_payload', %s::jsonb,
                    'after_payload', %s::jsonb
                ))
            ),
            TRUE
        )
        WHERE id = %s AND organization_id = %s
        """,
        (
            item_type, item_id, action, reviewer_user_id,
            json.dumps(before_payload or {}, default=str),
            json.dumps(after_payload or {}, default=str),
            batch_id, organization_id,
        ),
    )
    if cur.rowcount != 1:
        raise ValueError("The import batch could not retain review history.")


def map_source_stat_observations(
    connection_factory, organization_id, batch_id, source_stat_label,
    stat_scope, stat_group, stat_code, header_signature,
    source_table_index=None, reviewer_user_id=None,
):
    """Apply a reviewed canonical mapping to matching pending observations in one import.

    This deliberately does not accept or credit the observations. The coach must
    still use the separate source-stat acceptance workflow after the mapping and
    player/team identity have been verified.
    """
    from football_stat_catalog import validate_stat_value

    stat = STAT_BY_CODE.get(_clean(stat_code))
    if stat is None:
        raise ValueError("Choose a statistic from the canonical football stat catalog.")
    scope = _clean(stat_scope).casefold()
    group = _clean(stat_group).casefold()
    label = _clean(source_stat_label)
    header_signature = _clean(header_signature)
    if not label:
        raise ValueError("A source statistic label is required.")
    if not header_signature:
        raise ValueError("The source table header signature is required for a safe mapping.")
    if source_table_index is None:
        raise ValueError(
            "The source table could not be uniquely identified; a reviewed mapping "
            "cannot be applied across potentially different tables."
        )
    try:
        source_table_index = int(source_table_index)
    except (TypeError, ValueError) as error:
        raise ValueError("The source table identity is invalid.") from error
    if source_table_index < 0:
        raise ValueError("The source table identity is invalid.")
    if stat.scope != scope:
        raise ValueError(
            f"{stat.label} is a {stat.scope}-scope statistic, not a {scope}-scope statistic."
        )
    if stat.derived:
        raise ValueError(
            f"{stat.label} is calculated from other statistics and cannot be imported as a direct credit."
        )

    if not stat_matches_scope_group(stat, scope, group):
        raise ValueError(
            f"{stat.label} does not match the {scope}-scope {group or 'unspecified'} "
            "source-stat group or is not a direct statistic."
        )

    with connection_factory() as connection:
        with connection.transaction():
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT id
                    FROM stat_definitions
                    WHERE stat_code = %s
                      AND (organization_id = %s OR organization_id IS NULL)
                      AND scope = %s AND is_active = TRUE
                    ORDER BY CASE WHEN organization_id = %s THEN 0 ELSE 1 END
                    LIMIT 1
                    """,
                    (stat.code, organization_id, scope, organization_id),
                )
                definition = cur.fetchone()
                if definition is None:
                    raise ValueError(
                        "The selected statistic is not available in the active stat catalog."
                    )
                definition_id = definition[0]
                table_index_filter = (
                    "AND source_table_index = %s"
                    if source_table_index is not None else ""
                )
                select_params = [organization_id, batch_id, scope, group, label]
                if source_table_index is not None:
                    select_params.append(source_table_index)
                select_params.append(header_signature)
                cur.execute(
                    f"""
                    SELECT id, numeric_value, stat_code, stat_definition_id,
                           mapping_status, review_status
                    FROM play_import_stat_observations o
                    WHERE organization_id = %s
                      AND import_batch_id = %s
                      AND stat_scope = %s
                      AND COALESCE(LOWER(stat_group), '') = %s
                      AND LOWER(BTRIM(source_stat_label)) = LOWER(BTRIM(%s))
                      {table_index_filter}
                      AND EXISTS (
                          SELECT 1
                          FROM play_import_source_sections s
                          WHERE s.id = o.source_section_id
                            AND COALESCE((
                                SELECT string_agg(
                                    lower(regexp_replace(btrim(h.value), '\\s+', ' ', 'g')),
                                    '|' ORDER BY h.ordinality
                                )
                                FROM jsonb_array_elements_text(s.headers)
                                     WITH ORDINALITY AS h(value, ordinality)
                            ), '') = %s
                      )
                    ORDER BY id
                    FOR UPDATE
                    """,
                    tuple(select_params),
                )
                observations = cur.fetchall()
                if not observations:
                    raise ValueError(
                        "No matching source-stat observations were found in this import."
                    )

                for observation_id, numeric_value, existing_code, existing_definition, mapping_status, review_status in observations:
                    if review_status != "pending":
                        raise ValueError(
                            "A matching source-stat observation has already been reviewed; "
                            "its mapping cannot be changed."
                        )
                    if numeric_value is None:
                        raise ValueError(
                            f"Observation #{observation_id} has no numeric value and cannot be mapped as a scalar statistic."
                        )
                    try:
                        validate_stat_value(stat.code, float(numeric_value))
                    except (KeyError, TypeError, ValueError) as error:
                        raise ValueError(
                            f"Observation #{observation_id} has a value that is invalid for "
                            f"{stat.label}: {error}"
                        ) from error
                    if existing_code and existing_code != stat.code:
                        raise ValueError(
                            f"Observation #{observation_id} already has a conflicting mapping "
                            f"({existing_code})."
                        )
                    if existing_definition and existing_definition != definition_id:
                        raise ValueError(
                            f"Observation #{observation_id} is linked to a different stat definition."
                        )

                note = (
                    f"Reviewed source-label mapping: {label} -> {stat.code} "
                    f"(scope={scope}, group={group or 'unspecified'})."
                )
                update_params = [
                    stat.code, definition_id, reviewer_user_id,
                    "%" + note + "%", note,
                    organization_id, batch_id, scope, group, label,
                ]
                if source_table_index is not None:
                    update_params.append(source_table_index)
                update_params.append(header_signature)
                cur.execute(
                    f"""
                    UPDATE play_import_stat_observations o
                    SET stat_code = %s,
                        stat_definition_id = %s,
                        mapping_status = 'mapped',
                        reviewer_user_id = COALESCE(%s, reviewer_user_id),
                        notes = CASE
                            WHEN COALESCE(notes, '') LIKE %s THEN notes
                            ELSE CONCAT_WS(' | ', NULLIF(notes, ''), %s::text)
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE organization_id = %s
                      AND import_batch_id = %s
                      AND stat_scope = %s
                      AND COALESCE(LOWER(stat_group), '') = %s
                      AND LOWER(BTRIM(source_stat_label)) = LOWER(BTRIM(%s))
                      {table_index_filter}
                      AND EXISTS (
                          SELECT 1
                          FROM play_import_source_sections s
                          WHERE s.id = o.source_section_id
                            AND COALESCE((
                                SELECT string_agg(
                                    lower(regexp_replace(btrim(h.value), '\\s+', ' ', 'g')),
                                    '|' ORDER BY h.ordinality
                                )
                                FROM jsonb_array_elements_text(s.headers)
                                     WITH ORDINALITY AS h(value, ordinality)
                            ), '') = %s
                      )
                      AND review_status = 'pending'
                    """,
                    tuple(update_params),
                )
                mapped_count = cur.rowcount
                _append_batch_review_event(
                    cur, organization_id, batch_id,
                    "source_stat_mapping", observations[0][0], "mapping_applied",
                    reviewer_user_id,
                    {
                        "source_stat_label": label,
                        "stat_scope": scope,
                        "stat_group": group,
                        "header_signature": header_signature,
                        "source_table_index": source_table_index,
                        "previous_mapping_statuses": [row[4] for row in observations],
                        "previous_stat_codes": [row[2] for row in observations],
                    },
                    {
                        "stat_code": stat.code,
                        "stat_definition_id": definition_id,
                        "mapped_observation_ids": [row[0] for row in observations],
                        "mapped_count": mapped_count,
                    },
                )
                return {
                    "mapped_count": mapped_count,
                    "stat_code": stat.code,
                    "stat_label": stat.label,
                    "observation_ids": [row[0] for row in observations],
                }


def apply_source_stat_observation_decision(
    connection_factory, organization_id, observation_id, decision,
    reviewer_user_id=None,
):
    """Accept/reject one source-reported stat without replacing other origins."""
    decision = _clean(decision).casefold()
    if decision not in {"accepted", "rejected"}:
        raise ValueError("Source-stat decision must be accepted or rejected.")
    with connection_factory() as connection:
        with connection.transaction():
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        game_id, stat_scope, team_id, game_player_participation_id,
                        stat_definition_id, numeric_value, source_record_id,
                        review_status, source_stat_label, raw_value,
                        source_document_id, source_table_index,
                        source_row_index, source_column_index
                    FROM play_import_stat_observations
                    WHERE id = %s AND organization_id = %s
                    FOR UPDATE
                    """,
                    (observation_id, organization_id),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValueError("Source-stat observation was not found.")
                (
                    game_id, scope, team_id, participation_id, definition_id,
                    value, source_record_id, status, label, raw_value,
                    source_document_id, source_table_index,
                    source_row_index, source_column_index,
                ) = row
                if status != "pending":
                    raise ValueError("This source-stat observation has already been reviewed.")
                if decision == "accepted":
                    if value is None or definition_id is None:
                        raise ValueError(
                            "This source value has no supported numeric mapping and cannot be credited."
                        )
                    if scope == "player" and participation_id is None:
                        raise ValueError(
                            "Resolve the player to this game's roster before accepting this statistic."
                        )
                    if scope == "team" and team_id is None:
                        raise ValueError(
                            "Resolve the team before accepting this statistic."
                        )
                    origin = "official_box_score"
                    if scope == "player":
                        cur.execute(
                            """
                            INSERT INTO player_stat_credits (
                                organization_id, game_id,
                                game_player_participation_id, play_id,
                                stat_definition_id, stat_value, data_origin,
                                record_status, created_by_user_id,
                                source_record_id, source_document_id,
                                source_table_index, source_row_index,
                                source_column_index, notes
                            )
                            VALUES (%s, %s, %s, NULL, %s, %s, %s,
                                    'accepted', %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (
                                organization_id, game_id, source_document_id,
                                source_table_index, source_row_index,
                                source_column_index, stat_definition_id, data_origin
                            )
                            WHERE source_document_id IS NOT NULL
                              AND record_status = 'accepted'
                            DO UPDATE SET
                                stat_value = EXCLUDED.stat_value,
                                game_player_participation_id = EXCLUDED.game_player_participation_id,
                                source_record_id = EXCLUDED.source_record_id,
                                notes = EXCLUDED.notes,
                                updated_at = CURRENT_TIMESTAMP
                            RETURNING id
                            """,
                            (
                                organization_id, game_id, participation_id,
                                definition_id, value, origin, reviewer_user_id,
                                source_record_id, source_document_id,
                                int(source_table_index) if source_table_index is not None else -1,
                                int(source_row_index) if source_row_index is not None else -1,
                                int(source_column_index) if source_column_index is not None else -1,
                                f"Accepted source-reported box-score value: {label}={raw_value}.",
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            INSERT INTO team_game_stat_records (
                                organization_id, game_id, team_id,
                                stat_definition_id, stat_value, data_origin,
                                record_status, created_by_user_id,
                                source_record_id, source_document_id,
                                source_table_index, source_row_index,
                                source_column_index, notes
                            )
                            VALUES (%s, %s, %s, %s, %s, %s,
                                    'accepted', %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (
                                organization_id, game_id, source_document_id,
                                source_table_index, source_row_index,
                                source_column_index, stat_definition_id, data_origin
                            )
                            WHERE source_document_id IS NOT NULL
                              AND record_status = 'accepted'
                            DO UPDATE SET
                                stat_value = EXCLUDED.stat_value,
                                team_id = EXCLUDED.team_id,
                                source_record_id = EXCLUDED.source_record_id,
                                notes = EXCLUDED.notes,
                                updated_at = CURRENT_TIMESTAMP
                            RETURNING id
                            """,
                            (
                                organization_id, game_id, team_id,
                                definition_id, value, origin, reviewer_user_id,
                                source_record_id, source_document_id,
                                int(source_table_index) if source_table_index is not None else -1,
                                int(source_row_index) if source_row_index is not None else -1,
                                int(source_column_index) if source_column_index is not None else -1,
                                f"Accepted source-reported box-score value: {label}={raw_value}.",
                            ),
                        )
                    stat_record_id = cur.fetchone()[0]
                else:
                    stat_record_id = None
                cur.execute(
                    """
                    UPDATE play_import_stat_observations
                    SET review_status = %s,
                        accepted_stat_record_id = %s,
                        reviewer_user_id = %s,
                        reviewed_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s AND organization_id = %s
                    """,
                    (
                        decision, stat_record_id, reviewer_user_id,
                        observation_id, organization_id,
                    ),
                )
                cur.execute(
                    """
                    SELECT import_batch_id
                    FROM play_import_stat_observations
                    WHERE id = %s AND organization_id = %s
                    """,
                    (observation_id, organization_id),
                )
                batch_id = cur.fetchone()[0]
                _append_batch_review_event(
                    cur, organization_id, batch_id,
                    "source_stat_observation", observation_id, decision,
                    reviewer_user_id,
                    {
                        "stat_scope": scope, "team_id": team_id,
                        "game_player_participation_id": participation_id,
                        "stat_definition_id": definition_id,
                        "numeric_value": value, "source_stat_label": label,
                        "raw_value": raw_value, "review_status_before": status,
                    },
                    {"accepted_stat_record_id": stat_record_id, "review_status": decision},
                )
                cur.execute(
                    """
                    UPDATE play_import_batches b
                    SET import_status = CASE
                        WHEN EXISTS (
                            SELECT 1 FROM play_import_reconciliations r
                            WHERE r.import_batch_id = b.id
                              AND r.organization_id = b.organization_id
                              AND r.decision_status = 'pending'
                        ) OR EXISTS (
                            SELECT 1 FROM play_import_stat_observations o
                            WHERE o.import_batch_id = b.id
                              AND o.organization_id = b.organization_id
                              AND o.review_status = 'pending'
                        ) THEN 'reconciliation_required'
                        ELSE 'accepted'
                    END,
                    completed_at = CASE
                        WHEN NOT EXISTS (
                            SELECT 1 FROM play_import_reconciliations r
                            WHERE r.import_batch_id = b.id
                              AND r.organization_id = b.organization_id
                              AND r.decision_status = 'pending'
                        ) AND NOT EXISTS (
                            SELECT 1 FROM play_import_stat_observations o
                            WHERE o.import_batch_id = b.id
                              AND o.organization_id = b.organization_id
                              AND o.review_status = 'pending'
                        ) THEN CURRENT_TIMESTAMP
                        ELSE NULL
                    END
                    WHERE b.id = %s AND b.organization_id = %s
                    """,
                    (batch_id, organization_id),
                )
                _mark_source_document_preserved_if_batch_reviewed(
                    cur, organization_id, batch_id
                )
                return stat_record_id



def resolve_source_stat_observation_identity(
    connection_factory, organization_id, observation_id, team_id,
    reviewer_user_id=None,
):
    """Resolve a source-stat row to one game team and, where applicable, player."""
    with connection_factory() as connection:
        with connection.transaction():
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT import_batch_id, game_id, stat_scope, source_player_name,
                           source_jersey_number, review_status
                    FROM play_import_stat_observations
                    WHERE id = %s AND organization_id = %s
                    FOR UPDATE
                    """,
                    (observation_id, organization_id),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValueError("Source-stat observation was not found.")
                batch_id, game_id, scope, player_name, jersey, review_status = row
                if review_status != "pending":
                    raise ValueError("Only pending source-stat observations can be resolved.")
                cur.execute(
                    """
                    SELECT home_team_id, away_team_id
                    FROM games
                    WHERE id = %s AND organization_id = %s
                    """,
                    (game_id, organization_id),
                )
                game = cur.fetchone()
                if game is None or team_id not in set(game):
                    raise ValueError("Selected team is not assigned to this game.")
                player_match = None
                if scope == "player":
                    ensured = _ensure_import_player_membership(
                        cur, organization_id, game_id,
                        player_name, jersey, team_id,
                        reviewer_user_id=reviewer_user_id,
                    )
                    if ensured.get("status") not in {"created", "matched"}:
                        raise ValueError(
                            ensured.get("reason")
                            or "The player could not be resolved to this team."
                        )
                    player_match = ensured
                cur.execute(
                    """
                    UPDATE play_import_stat_observations
                    SET team_id = %s,
                        player_id = %s,
                        game_player_participation_id = %s,
                        identity_status = 'matched',
                        reviewer_user_id = %s,
                        notes = COALESCE(notes, '') || %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s AND organization_id = %s
                    """,
                    (
                        team_id,
                        player_match.get("player_id") if player_match else None,
                        player_match.get("participation_id") if player_match else None,
                        reviewer_user_id,
                        (
                            " Identity resolved by reviewer; newly created player identities "
                            "remain flagged for identity verification."
                            if player_match and player_match.get("created_new_identity")
                            else " Team identity resolved by reviewer."
                        ),
                        observation_id, organization_id,
                    ),
                )
                _append_batch_review_event(
                    cur, organization_id, batch_id,
                    "source_stat_observation", observation_id, "identity_resolved",
                    reviewer_user_id,
                    {
                        "source_player_name": player_name,
                        "source_jersey_number": jersey,
                        "review_status": review_status,
                    },
                    {
                        "team_id": team_id,
                        "player_id": player_match.get("player_id") if player_match else None,
                        "game_player_participation_id": (
                            player_match.get("participation_id") if player_match else None
                        ),
                        "identity_status": "matched",
                    },
                )
                return {
                    "status": "resolved",
                    "team_id": team_id,
                    "player_id": player_match.get("player_id") if player_match else None,
                    "participation_id": player_match.get("participation_id") if player_match else None,
                    "created_new_identity": bool(
                        player_match and player_match.get("created_new_identity")
                    ),
                }


def normalize_import_event_records(records: list[Mapping[str, Any]]) -> list[NormalizedPbpEvent]:
    """Normalize every source record while preserving one-to-one source indexes.

    Source-page/statistics context receives an UNKNOWN envelope so source
    records, normalized events, participant candidates, and reconciliation
    indexes remain aligned. Callers must pass the original non-play record
    indexes to build_reconciliation_plan; those records are never proposed as
    canonical play-log rows.
    """
    return [
        normalize_event(record, source_order=source_order)
        for source_order, record in enumerate(records, start=1)
    ]

def _source_document_review_item_key(item_type, item):
    if item_type == "player_identity":
        evidence = sorted(str(value) for value in item.get("evidence_refs") or [])
        fallback = json.dumps({
            "roles": sorted(str(value) for value in item.get("roles") or []),
            "candidates": sorted(str(value) for value in item.get("candidate_player_ids") or []),
        }, sort_keys=True)
        return "player:" + json.dumps([
            str(item.get("source_name") or "").strip().casefold(),
            evidence or [fallback],
        ], ensure_ascii=False, separators=(",", ":"))
    return "team:" + json.dumps([
        str(item.get("attribution_type") or ""),
        str(item.get("evidence_ref") or ""),
        str(item.get("source_label") or ""),
        str(item.get("source_value") or ""),
    ], ensure_ascii=False, separators=(",", ":"))


def _source_document_review_item_snapshot(item_type, item):
    if item_type == "player_identity":
        source_evidence = item.get("source_evidence") or []
        evidence_fingerprint = item.get("source_evidence_fingerprint") or hashlib.sha256(
            json.dumps(
                source_evidence, sort_keys=True, ensure_ascii=False, default=str
            ).encode("utf-8", errors="replace")
        ).hexdigest()
        return {
            "source_name": item.get("source_name"),
            "evidence_refs": sorted(str(value) for value in item.get("evidence_refs") or []),
            "candidate_player_ids": sorted(
                str(value) for value in item.get("candidate_player_ids") or []
            ),
            "name_match_candidate_player_ids": sorted(
                str(value) for value in item.get("name_match_candidate_player_ids") or []
            ),
            "roles": sorted(str(value) for value in item.get("roles") or []),
            "jersey_numbers": sorted(str(value) for value in item.get("jersey_numbers") or []),
            "source_evidence_fingerprint": evidence_fingerprint,
        }
    return {
        "attribution_type": item.get("attribution_type"),
        "source_label": item.get("source_label"),
        "source_value": item.get("source_value"),
        "source_excerpt": item.get("source_excerpt"),
        "evidence_ref": item.get("evidence_ref"),
        "candidate_team_ids": sorted(
            str(value) for value in item.get("candidate_team_ids") or []
        ),
        "candidate_teams": sorted(
            str(value) for value in item.get("candidate_teams") or []
        ),
    }


def _apply_source_document_review_history(
    reconstructed_document, supplied_document, participants=None, teams=None
):
    """Carry standalone source-review decisions into the staged batch document.

    Decisions are replayed only when the rebuilt source evidence has the same
    stable key and evidence snapshot. Stale decisions remain in history but do
    not alter newly reconstructed identities or team assignments.
    """
    supplied_document = supplied_document if isinstance(supplied_document, dict) else {}
    raw_history = supplied_document.get("review_history")
    history = [entry for entry in raw_history if isinstance(entry, dict)] if isinstance(
        raw_history, list
    ) else []
    collections = {
        "player_identity": reconstructed_document.get("player_identities") or [],
        "team_attribution": reconstructed_document.get("team_attributions") or [],
    }
    indexed = {}
    for item_type, items in collections.items():
        for item in items:
            indexed[(item_type, _source_document_review_item_key(item_type, item))] = item
    latest = {}
    for entry in history:
        item_type = entry.get("item_type")
        if item_type not in collections:
            continue
        key = (item_type, entry.get("item_key"))
        if key in indexed:
            latest[key] = entry
    applied = 0
    participant_ids = {
        str(person.get("player_id", person.get("id")))
        for person in (participants or [])
        if person.get("player_id", person.get("id")) is not None
    }
    team_ids = {
        str(team.get("id")) for team in (teams or [])
        if team.get("id") is not None
    }
    for key, entry in latest.items():
        item_type = key[0]
        item = indexed[key]
        if entry.get("source_snapshot") != _source_document_review_item_snapshot(item_type, item):
            continue
        action = entry.get("action")
        after_payload = entry.get("after_payload")
        if not isinstance(after_payload, dict):
            continue
        if item_type == "player_identity":
            allowed_fields = {
                "selected_player_id", "resolved_player_name",
                "identity_resolution_status", "identity_review_status",
                "review_status",
            }
            if action in {"accepted", "corrected"}:
                selected_id = after_payload.get("selected_player_id")
                if selected_id is None or str(selected_id) not in participant_ids:
                    continue
                candidate_ids = {
                    str(value) for value in (
                        item.get("candidate_player_ids")
                        or item.get("name_match_candidate_player_ids") or []
                    )
                }
                if action == "accepted" and str(selected_id) not in candidate_ids:
                    continue
            elif action in {"rejected", "ignored"}:
                if after_payload.get("selected_player_id") is not None:
                    continue
            else:
                continue
        else:
            allowed_fields = {
                "selected_team_id", "selected_team_name",
                "team_assignment_status", "review_status",
            }
            if action in {"accepted", "corrected"}:
                selected_id = after_payload.get("selected_team_id")
                if selected_id is None or str(selected_id) not in team_ids:
                    continue
                candidate_ids = {
                    str(value) for value in item.get("candidate_team_ids") or []
                }
                if action == "accepted" and str(selected_id) not in candidate_ids:
                    continue
            elif action in {"rejected", "ignored"}:
                if after_payload.get("selected_team_id") is not None:
                    continue
            else:
                continue
        filtered_payload = {
            field: value for field, value in after_payload.items()
            if field in allowed_fields
        }
        if not filtered_payload:
            continue
        item.update(filtered_payload)
        applied += 1
    reconstructed_document["review_history"] = history
    coverage = reconstructed_document.setdefault("coverage", {})
    identities = collections["player_identity"]
    attributions = collections["team_attribution"]
    coverage["identity_review_statuses"] = {
        status: sum(
            1 for item in identities
            if item.get("identity_review_status", "not_reviewed") == status
        )
        for status in ("not_reviewed", "accepted", "rejected", "ignored", "corrected")
    }
    from game_source_reconstruction import validate_game_identity_team_attributions
    coverage["game_identity_validation"] = validate_game_identity_team_attributions(
        reconstructed_document.get("teams") or [], attributions
    )
    coverage["team_attribution_coverage_statuses"] = {
        "source_reported": len(attributions),
        "candidate": sum(
            1 for item in attributions
            if item.get("team_assignment_status") == "candidate"
        ),
        "resolved": sum(
            1 for item in attributions
            if item.get("team_assignment_status") == "resolved"
            and item.get("selected_team_id") is not None
            and item.get("review_status") in {"accepted", "corrected", "confirmed"}
        ),
        "unresolved": sum(
            1 for item in attributions
            if item.get("team_assignment_status") == "unresolved"
        ),
        "rejected": sum(
            1 for item in attributions
            if item.get("team_assignment_status") == "rejected"
        ),
        "ignored": sum(
            1 for item in attributions
            if item.get("team_assignment_status") == "ignored"
        ),
        "semantics": (
            "A source team match is a candidate, not a resolved assignment. "
            "Accepted or corrected assignments are resolved only after an explicit human decision."
        ),
    }
    return applied


def create_import_batch(
    connection_factory,
    organization_id: int,
    game_id: int,
    source_type: str,
    records: list[Mapping[str, Any]],
    source_reference: str | None = None,
    source_url: str | None = None,
    source_file_name: str | None = None,
    created_by_user_id: int | None = None,
    source_document_content: bytes | str | None = None,
    source_intelligence_metadata: Mapping[str, Any] | None = None,
) -> int:
    """Persist raw source records and a reviewable reconciliation plan."""
    if not records:
        raise ValueError("No play-by-play records were parsed.")
    events = normalize_import_event_records(records)
    archive_content, archive_hash, archive_metadata = _prepare_source_document(
        records, source_type, supplied_content=source_document_content
    )
    compressed_archive = (
        zlib.compress(archive_content, level=9) if archive_content is not None else None
    )

    with connection_factory() as connection:
        with connection.cursor() as cur:
            source_document_id = None
            if archive_content is not None and archive_hash is not None:
                cur.execute(
                    """
                    INSERT INTO source_documents (
                        organization_id, source_type, content_sha256,
                        content_encoding, content_bytes, original_size_bytes,
                        compressed_size_bytes, source_metadata
                    )
                    VALUES (%s, %s, %s, 'zlib', %s, %s, %s, %s::jsonb)
                    ON CONFLICT (organization_id, content_sha256)
                    DO UPDATE SET
                        content_bytes = EXCLUDED.content_bytes,
                        original_size_bytes = EXCLUDED.original_size_bytes,
                        compressed_size_bytes = EXCLUDED.compressed_size_bytes,
                        last_seen_at = CURRENT_TIMESTAMP,
                        expires_at = GREATEST(
                            source_documents.expires_at,
                            CURRENT_TIMESTAMP + INTERVAL '1 year'
                        ),
                        deleted_at = NULL,
                        intelligence_status = 'pending'
                    RETURNING id
                    """,
                    (
                        organization_id, source_type, archive_hash,
                        compressed_archive, len(archive_content),
                        len(compressed_archive),
                        json.dumps(archive_metadata, ensure_ascii=False),
                    ),
                )
                source_document_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO play_import_batches (
                    organization_id, game_id, source_type, source_reference,
                    source_url, source_file_name, import_status, source_metadata,
                    created_by_user_id, source_document_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'parsed', %s::jsonb, %s, %s)
                RETURNING id
                """,
                (
                    organization_id, game_id, source_type, source_reference,
                    source_url, source_file_name,
                    json.dumps({
                        "record_count": len(records),
                        "source_document_sha256": archive_hash,
                        "source_intelligence": dict(source_intelligence_metadata or {}),
                    }),
                    created_by_user_id, source_document_id,
                ),
            )
            batch_id = cur.fetchone()[0]
            sync_game_roster_participants(cur, organization_id, game_id)
            existing = _load_existing_plays(cur, organization_id, game_id)
            participants = _load_game_participants(cur, organization_id, game_id)
            game_teams = _load_game_team_context(cur, organization_id, game_id)
            team_ids = [team["id"] for team in game_teams]
            game_team_labels = [
                label
                for team in game_teams
                for label in (
                    team.get("name"),
                    team.get("abbreviation"),
                    *(team.get("aliases") or []),
                )
                if _clean(label)
            ]
            # Build the same evidence-linked reconstruction used by the
            # standalone workbench inside the actual staged import path.
            from game_source_reconstruction import (
                apply_source_intelligence_coverage,
                build_game_source_document,
            )
            game_source_document = build_game_source_document(
                records, events, teams=game_teams,
                participants=participants, source_kind=source_type,
            )
            intelligence_metadata = dict(source_intelligence_metadata or {})
            apply_source_intelligence_coverage(
                game_source_document,
                {
                    "fields": intelligence_metadata.get("fields") or intelligence_metadata,
                    "stats": (
                        intelligence_metadata.get("stats")
                        or intelligence_metadata.get("stat_intelligence")
                        or {}
                    ),
                },
            )
            supplied_game_source_document = intelligence_metadata.get(
                "game_source_document"
            )
            _apply_source_document_review_history(
                game_source_document, supplied_game_source_document,
                participants=participants, teams=game_teams,
            )
            compact_game_source_document = {
                "schema_version": game_source_document.get("schema_version"),
                "source_kind": game_source_document.get("source_kind"),
                "teams": game_source_document.get("teams") or [],
                "team_attributions": game_source_document.get("team_attributions") or [],
                "player_identities": game_source_document.get("player_identities") or [],
                "review_history": game_source_document.get("review_history") or [],
                "drive_context": game_source_document.get("drive_context") or [],
                "coverage": game_source_document.get("coverage") or {},
                "fact_count": len(game_source_document.get("facts") or []),
                "section_count": len(game_source_document.get("sections") or []),
                "table_inventory_count": len(game_source_document.get("table_inventory") or []),
            }
            source_documents = []
            for record in records:
                for field in (
                    "source_document_text", "document_text",
                    "source_text", "page_title", "title",
                    "possession_team_name", "team_name", "team",
                    "offensive_team", "offense_team",
                ):
                    value = _clean(record.get(field))
                    if value and value not in source_documents:
                        source_documents.append(value)
            if not source_documents:
                source_documents = [
                    event.description for event in events if event.description
                ]
            source_document_text = "\n".join(source_documents)
            detected_team_ids = detect_team_mentions(source_document_text, game_teams)
            detected_teams = [
                team for team in game_teams if team["id"] in detected_team_ids
            ]
            if not game_teams:
                team_detection_status = "game_teams_not_assigned"
            elif len(detected_teams) == len(game_teams):
                team_detection_status = "all_game_teams_detected"
            elif detected_teams:
                team_detection_status = "some_game_teams_detected"
            else:
                team_detection_status = "no_team_aliases_found_in_source"
            cur.execute(
                """
                UPDATE play_import_batches
                SET source_metadata = %s::jsonb
                WHERE id = %s AND organization_id = %s
                """,
                (
                    json.dumps({
                        "record_count": len(records),
                        "source_document_id": source_document_id,
                        "source_document_sha256": archive_hash,
                        "source_document_retention_days": 365 if source_document_id else None,
                        "source_intelligence": dict(source_intelligence_metadata or {}),
                        "game_source_document": compact_game_source_document,
                        "team_detection_status": team_detection_status,
                        "detected_team_ids": detected_team_ids,
                        "detected_team_names": [
                            team["name"] for team in detected_teams
                        ],
                        "game_team_ids": [team["id"] for team in game_teams],
                        "extraction_warnings": sorted({
                            _clean(record.get("extraction_warning"))
                            for record in records
                            if _clean(record.get("extraction_warning"))
                        }),
                        "source_extraction_modes": sorted({
                            _clean(record.get("source_extraction_mode"))
                            for record in records
                            if _clean(record.get("source_extraction_mode"))
                        }),
                        "extraction_coverage": next(
                            (
                                dict(record.get("source_coverage"))
                                for record in records
                                if isinstance(record.get("source_coverage"), Mapping)
                            ),
                            {
                                "record_count": len(records),
                                "coverage_complete": False,
                                "reason": "Source adapter did not provide a coverage report.",
                            },
                        ),
                    }),
                    batch_id, organization_id,
                ),
            )

            participant_cache = {}
            event_payloads = {}
            unresolved_team_references = set()
            for index, event in enumerate(events):
                candidates = (
                    []
                    if event.event_type == EVENT_UNKNOWN
                    else _participant_candidates(
                        event.description,
                        participants,
                        team_labels=game_team_labels,
                    )
                )
                for candidate in candidates:
                    team_reference = candidate.get("team_reference")
                    if not team_reference:
                        continue
                    team_resolution = resolve_team(
                        cur,
                        organization_id,
                        team_reference,
                        allowed_team_ids=team_ids,
                    )
                    if team_resolution["status"] == "matched":
                        referenced_team_id = team_resolution["team_id"]
                        if (
                            candidate.get("team_id") is not None
                            and candidate["team_id"] != referenced_team_id
                        ):
                            unresolved_team_references.add(team_reference)
                            candidate["match_status"] = "ambiguous"
                            candidate["notes"] = (
                                "The source's explicit recovery-team label conflicts "
                                "with the matched player's roster team."
                            )
                        else:
                            candidate["team_id"] = referenced_team_id
                            candidate["team_name"] = next(
                                (
                                    team["name"] for team in game_teams
                                    if team["id"] == referenced_team_id
                                ),
                                None,
                            )
                    elif team_resolution["status"] == "ambiguous":
                        unresolved_team_references.add(team_reference)
                        candidate["match_status"] = "ambiguous"
                        candidate["notes"] = (
                            "The recovery-team label matches multiple teams in this game."
                        )
                    else:
                        unresolved_team_references.add(team_reference)
                        candidate["notes"] = (
                            f"Source identifies the recovery team as '{team_reference}', "
                            "but that label is not mapped to a team in this game."
                        )

                possession_team_id, possession_confidence = _infer_event_possession_team(
                    cur, organization_id, game_id, event, candidates, game_teams
                )
                _resolve_candidate_team_context(
                    candidates, possession_team_id, game_teams
                )
                source_possession_label = _clean(
                    getattr(event, "possession_team_name", None)
                )
                if source_possession_label and possession_team_id is None:
                    unresolved_team_references.add(source_possession_label)
                possession_team = next(
                    (team for team in game_teams if team["id"] == possession_team_id),
                    None,
                )
                for candidate in candidates:
                    if candidate.get("team_id") is None:
                        if candidate.get("side_of_ball") == "offense":
                            candidate["team_id"] = possession_team_id
                        elif candidate.get("side_of_ball") == "defense":
                            candidate["team_id"] = _opponent_team_id(
                                possession_team_id, game_teams
                            )

                    role_guess = candidate.get("role_guess")
                    related = None
                    if role_guess in {
                        "defensive_returner", "fumble_recovery", "lateral_passer"
                    }:
                        related_roles = (
                            {"fumble_recovery", "defensive_returner", "lateral_passer"}
                            - {role_guess}
                        )
                        related = next(
                            (
                                item for item in candidates
                                if item.get("source_jersey_number") == candidate.get("source_jersey_number")
                                and _source_names_compatible(
                                    item.get("source_player_name", ""),
                                    candidate.get("source_player_name", ""),
                                )
                                and item.get("role_guess") in related_roles
                                and item.get("team_id") is not None
                            ),
                            None,
                        )
                    elif role_guess == "lateral_receiver":
                        related = next(
                            (
                                item for item in candidates
                                if item.get("role_guess") == "lateral_passer"
                                and item.get("team_id") is not None
                            ),
                            None,
                        )

                    if candidate.get("team_id") is None and related:
                        candidate["team_id"] = related["team_id"]
                        candidate["team_name"] = related.get("team_name")

                    if (
                        candidate.get("team_id") is not None
                        and possession_team_id is not None
                        and role_guess in {
                            "fumble_recovery", "defensive_returner",
                            "lateral_passer", "lateral_receiver",
                        }
                    ):
                        candidate["side_of_ball"] = (
                            "offense"
                            if candidate["team_id"] == possession_team_id
                            else "defense"
                        )

                    expected_team_id = (
                        possession_team_id
                        if candidate.get("side_of_ball") == "offense"
                        else _opponent_team_id(possession_team_id, game_teams)
                        if candidate.get("side_of_ball") == "defense"
                        else None
                    )
                    if (
                        possession_team_id is not None
                        and candidate.get("team_id") is not None
                        and expected_team_id is not None
                        and candidate["team_id"] != expected_team_id
                        and candidate.get("match_status") in {"matched", "confirmed"}
                    ):
                        candidate["match_status"] = "ambiguous"
                        candidate["notes"] = (
                            "The matched roster team conflicts with the source's "
                            "possession team and inferred side of the ball."
                        )
                    elif possession_confidence == "conflicting_roster_evidence":
                        candidate["match_status"] = "ambiguous"
                        candidate["notes"] = (
                            "Players in this event imply conflicting possession teams; "
                            "review the team assignments before applying statistics."
                        )
                    assigned = next(
                        (team for team in game_teams if team["id"] == candidate.get("team_id")),
                        None,
                    )
                    candidate["team_name"] = assigned["name"] if assigned else candidate.get("team_name")
                    candidate["team_assignment_status"] = (
                        "needs_review"
                        if candidate.get("match_status") == "ambiguous" or not assigned
                        else "detected"
                    )

                participant_cache[index] = candidates
                event_payload = _event_payload(
                    event, team_labels=game_team_labels,
                    participants=participants,
                )
                event_payload["source_locator"] = _source_locator(records[index])
                if not event.possession_team_name:
                    prefixed_team = _detect_source_team_prefix(
                        event.description, game_teams
                    )
                    if prefixed_team is not None:
                        event_payload["possession_team_name"] = prefixed_team["name"]
                if possession_team is not None:
                    event_payload["possession_team_name"] = possession_team["name"]
                    event_payload["possession_team_id"] = possession_team["id"]
                    event_payload["possession_confidence"] = possession_confidence
                else:
                    event_payload["possession_confidence"] = possession_confidence
                event_payloads[index] = event_payload

            non_play_source_indices = [
                index for index, record in enumerate(records)
                if record.get("record_kind") in {
                    "source_page_context", "source_stat_row", "source_section_context",
                }
            ]
            plan = build_reconciliation_plan(
                events, existing, team_labels=game_team_labels,
                non_play_source_indices=non_play_source_indices,
            )
            for proposal in plan["proposals"]:
                proposal["proposed_payload"] = dict(
                    event_payloads[proposal["source_index"]]
                )

            # Existing batch JSON metadata is the durable audit location for
            # source-order anomalies; no schema migration is required.
            cur.execute(
                """
                UPDATE play_import_batches
                SET source_metadata = COALESCE(source_metadata, '{}'::jsonb)
                    || %s::jsonb
                WHERE id = %s AND organization_id = %s
                """,
                (
                    json.dumps({
                        "sequence_anomalies": plan.get("sequence_anomalies") or [],
                        "sequence_anomaly_count": len(plan.get("sequence_anomalies") or []),
                    }, ensure_ascii=False),
                    batch_id, organization_id,
                ),
            )

            source_ids: dict[int, int] = {}
            auto_player_cache = {}
            for index, (record, event) in enumerate(zip(records, events)):
                raw_payload = _strip_source_document_fields(record)
                locator = _source_locator(record)
                normalized = event_payloads[index]
                cur.execute(
                    """
                    INSERT INTO play_import_source_records (
                        organization_id, import_batch_id, source_sequence,
                        source_record_key, source_text, raw_payload,
                        normalized_event_type, normalized_payload,
                        source_fingerprint, record_status,
                        source_document_id, source_locator
                    )
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb,
                            %s, %s, %s, %s::jsonb)
                    RETURNING id
                    """,
                    (
                        organization_id, batch_id, index + 1,
                        event.source_event_id or event.source_sequence,
                        event.description or json.dumps(raw_payload, ensure_ascii=False),
                        json.dumps(raw_payload, ensure_ascii=False),
                        event.event_type,
                        json.dumps(normalized, ensure_ascii=False),
                        event.fingerprint,
                        "ignored" if (
                            event.event_type in _TIMELINE_ONLY
                            or record.get("record_kind") in {
                                "source_page_context", "source_stat_row",
                                "source_section_context",
                            }
                        ) else "pending",
                        source_document_id,
                        json.dumps(locator, ensure_ascii=False),
                    ),
                )
                source_ids[index] = cur.fetchone()[0]
                for candidate in participant_cache.get(index, []):
                    cur.execute(
                        """
                        INSERT INTO play_import_participant_candidates (
                            organization_id, game_id, source_record_id,
                            source_jersey_number, source_player_name, participant_yards,
                            action_type, role_guess, side_of_ball, match_status, confidence,
                            game_player_participation_id, player_id, team_id, notes
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            organization_id, game_id, source_ids[index],
                            candidate["source_jersey_number"],
                            candidate["source_player_name"],
                            candidate["participant_yards"],
                            candidate.get("action_type"),
                            candidate["role_guess"], candidate["side_of_ball"],
                            candidate["match_status"], candidate["confidence"],
                            candidate["game_player_participation_id"],
                            candidate["player_id"], candidate["team_id"],
                            candidate["notes"],
                        ),
                    )
                    candidate_id = cur.fetchone()[0]
                    candidate["candidate_id"] = candidate_id

                    can_auto_resolve = (
                        candidate.get("team_id") is not None
                        and candidate.get("role_guess")
                        and candidate.get("match_status") in {"unmatched", "matched"}
                        and (
                            bool(_stat_values_for_participant(
                                {
                                    **event_payloads[index],
                                    "participant_action_type": candidate.get("action_type"),
                                },
                                candidate["role_guess"],
                            ))
                            or candidate["role_guess"] == "lateral_passer"
                        )
                    )
                    cache_key = (
                        re.sub(r"[^a-z0-9]", "", candidate["source_player_name"].casefold()),
                        str(candidate.get("source_jersey_number") or "").lstrip("0"),
                        candidate["team_id"],
                    )
                    resolved_player = auto_player_cache.get(cache_key)
                    if can_auto_resolve and resolved_player is None:
                        source_jersey_key = str(
                            candidate.get("source_jersey_number") or ""
                        ).lstrip("0")
                        for cached_player in auto_player_cache.values():
                            if (
                                cached_player.get("_team_id") == candidate["team_id"]
                                and cached_player.get("_jersey_key") == source_jersey_key
                                and _source_names_compatible(
                                    candidate["source_player_name"],
                                    cached_player.get("_source_name", ""),
                                )
                            ):
                                resolved_player = cached_player
                                break
                    if can_auto_resolve and resolved_player is None:
                        if (
                            candidate.get("match_status") == "matched"
                            and candidate.get("game_player_participation_id") is not None
                        ):
                            cur.execute(
                                """
                                SELECT full_name
                                FROM players
                                WHERE id = %s AND organization_id = %s
                                """,
                                (candidate["player_id"], organization_id),
                            )
                            canonical_player = cur.fetchone()
                            if (
                                canonical_player
                                and _clean(canonical_player[0]).casefold()
                                != candidate["source_player_name"].casefold()
                            ):
                                record_player_alias(
                                    cur,
                                    organization_id,
                                    candidate["player_id"],
                                    candidate["source_player_name"],
                                    alias_type="name",
                                    verification_status="pending",
                                    notes="PBP source spelling matched by roster name and jersey evidence; verify as a player alias.",
                                )
                            resolved_player = {
                                "status": "matched",
                                "player_id": candidate["player_id"],
                                "team_id": candidate["team_id"],
                                "participation_id": candidate["game_player_participation_id"],
                                "created_new_identity": False,
                            }
                        else:
                            resolved_player = _ensure_import_player_membership(
                                cur,
                                organization_id,
                                game_id,
                                candidate["source_player_name"],
                                candidate.get("source_jersey_number"),
                                candidate["team_id"],
                                candidate_player_id=candidate.get("player_id"),
                                reviewer_user_id=created_by_user_id,
                            )
                        if resolved_player.get("status") in {"created", "matched"}:
                            resolved_player["_source_name"] = candidate["source_player_name"]
                            resolved_player["_jersey_key"] = str(
                                candidate.get("source_jersey_number") or ""
                            ).lstrip("0")
                            resolved_player["_team_id"] = candidate["team_id"]
                            auto_player_cache[cache_key] = resolved_player

                    if can_auto_resolve:
                        if resolved_player and resolved_player.get("status") in {"created", "matched"}:
                            candidate.update({
                                "match_status": "confirmed",
                                "player_id": resolved_player["player_id"],
                                "team_id": resolved_player["team_id"],
                                "game_player_participation_id": resolved_player["participation_id"],
                                "confidence": 0.98 if not resolved_player.get("created_new_identity") else 0.9,
                                "notes": (
                                    (
                                        "Automatically matched existing player and confirmed team-season "
                                        "membership from source evidence."
                                        if not resolved_player.get("created_new_identity")
                                        else "Automatically created and roster-added from a credited PBP "
                                        "participant; identity flagged for verification."
                                    )
                                    + (
                                        " Role inferred from trailing parenthetical defender group; "
                                        "verify before statistical credit."
                                        if candidate.get("role_evidence")
                                        == "trailing_parenthetical_defender_group"
                                        else ""
                                    )
                                ),
                            })
                        elif resolved_player:
                            candidate["match_status"] = (
                                "ambiguous"
                                if resolved_player.get("status") == "ambiguous"
                                else "unmatched"
                            )
                            candidate["notes"] = resolved_player.get("reason")
                        if candidate.get("match_status") == "ambiguous":
                            candidate["team_assignment_status"] = "needs_review"
                        cur.execute(
                            """
                            UPDATE play_import_participant_candidates
                            SET match_status = %s,
                                confidence = %s,
                                game_player_participation_id = %s,
                                player_id = %s,
                                team_id = %s,
                                notes = %s
                            WHERE id = %s AND organization_id = %s
                            """,
                            (
                                candidate["match_status"], candidate["confidence"],
                                candidate.get("game_player_participation_id"),
                                candidate.get("player_id"), candidate.get("team_id"),
                                candidate.get("notes"), candidate_id, organization_id,
                            ),
                        )

            source_section_ids = _persist_source_sections(
                cur, organization_id, game_id, batch_id,
                source_document_id, records,
            )
            stat_intelligence = (
                (source_intelligence_metadata or {}).get("stat_intelligence") or {}
            )
            intelligence_stat_mappings = {}
            for mapping in stat_intelligence.get("recognized_mappings") or []:
                stat_code = mapping.get("canonical_stat_code")
                stat_scope = mapping.get("stat_scope")
                stat_group = str(mapping.get("stat_group") or "").strip().casefold()
                source_label = _clean(mapping.get("source_label"))
                confidence = float(mapping.get("confidence") or 0.0)
                if (
                    confidence >= 0.95
                    and stat_code in STAT_BY_CODE
                    and STAT_BY_CODE[stat_code].scope == stat_scope
                    and source_label
                ):
                    intelligence_stat_mappings[
                        f"{stat_scope}|{stat_group}|{_header_key(source_label)}"
                    ] = stat_code
            source_stat_observation_count = _persist_source_stat_observations(
                cur, connection, organization_id, game_id, batch_id,
                source_document_id, records, participants, game_teams,
                source_section_ids=source_section_ids,
                intelligence_mappings=intelligence_stat_mappings,
            )
            if source_stat_observation_count:
                cur.execute(
                    """
                    UPDATE play_import_batches
                    SET source_metadata = COALESCE(source_metadata, '{}'::jsonb)
                        || %s::jsonb
                    WHERE id = %s AND organization_id = %s
                    """,
                    (
                        json.dumps({
                            "source_stat_observation_count": source_stat_observation_count,
                            "source_stat_review_status": "pending",
                        }),
                        batch_id, organization_id,
                    ),
                )

            for proposal in plan["proposals"]:
                proposal["proposed_payload"]["participant_candidates"] = (
                    participant_cache.get(proposal["source_index"], [])
                )

            pending_count = source_stat_observation_count
            for proposal in plan["proposals"]:
                source_id = source_ids[proposal["source_index"]]
                if proposal["decision_status"] == "pending":
                    pending_count += 1
                cur.execute(
                    """
                    INSERT INTO play_import_reconciliations (
                        organization_id, import_batch_id, source_record_id,
                        existing_play_id, proposed_action, conflict_type,
                        decision_status, before_payload, proposed_payload, notes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
                    """,
                    (
                        organization_id, batch_id, source_id,
                        proposal["existing_play_id"],
                        proposal["proposed_action"], proposal["conflict_type"],
                        proposal["decision_status"],
                        json.dumps(proposal["before_payload"], default=str),
                        json.dumps(proposal["proposed_payload"], default=str),
                        (
                            f"Sequence alignment score: {proposal['match_score']}"
                            if proposal["match_score"] is not None else None
                        ),
                    ),
                )

            for missing in plan["missing_existing"]:
                pending_count += 1
                cur.execute(
                    """
                    INSERT INTO play_import_reconciliations (
                        organization_id, import_batch_id, source_record_id,
                        existing_play_id, proposed_action, conflict_type,
                        decision_status, before_payload, proposed_payload
                    )
                    VALUES (%s, %s, NULL, %s, 'unmatched', %s, 'pending',
                            %s::jsonb, '{}'::jsonb)
                    """,
                    (
                        organization_id, batch_id, missing["existing_play_id"],
                        missing["conflict_type"],
                        json.dumps(missing["before_payload"], default=str),
                    ),
                )

            if unresolved_team_references:
                cur.execute(
                    """
                    UPDATE play_import_batches
                    SET source_metadata = COALESCE(source_metadata, '{}'::jsonb)
                        || %s::jsonb
                    WHERE id = %s AND organization_id = %s
                    """,
                    (
                        json.dumps({
                            "unresolved_team_references": sorted(
                                unresolved_team_references,
                                key=str.casefold,
                            )
                        }),
                        batch_id,
                        organization_id,
                    ),
                )

            cur.execute(
                """
                UPDATE play_import_batches
                SET import_status = %s,
                    completed_at = CASE
                        WHEN %s = 0 THEN CURRENT_TIMESTAMP
                        ELSE NULL
                    END
                WHERE id = %s AND organization_id = %s
                """,
                (
                    "reconciliation_required" if pending_count else "accepted",
                    pending_count, batch_id, organization_id,
                ),
            )
            if pending_count == 0:
                _mark_source_document_preserved_if_batch_reviewed(
                    cur, organization_id, batch_id
                )
        return batch_id


def stage_reviewed_pbp_preview(
    connection_factory,
    organization_id: int,
    game_id: int,
    preview_payload: Mapping[str, Any],
    created_by_user_id: int | None = None,
) -> int:
    """Explicitly stage a reviewed workbench preview through normal reconciliation.

    The workbench itself remains database-free. The host application calls this
    only after the user requests import, passing the reviewed source records
    rather than re-fetching or re-parsing the source.
    """
    if not isinstance(preview_payload, Mapping):
        raise TypeError("The reviewed PBP preview payload must be a mapping.")
    if preview_payload.get("mode") != "preview_only":
        raise ValueError("Only a preview-only workbench payload can be staged.")
    if preview_payload.get("database_writes") is not False:
        raise ValueError("The preview payload has an invalid write-safety state.")

    source_type = str(preview_payload.get("source_type") or "").strip().casefold()
    if source_type not in {"website", "clipboard", "pdf"}:
        raise ValueError("The preview payload has an unsupported source type.")

    records = preview_payload.get("reviewed_source_records")
    if not isinstance(records, list) or not records:
        raise ValueError("The preview contains no source records to stage.")
    expected_count = preview_payload.get("source_record_count")
    if expected_count is not None and expected_count != len(records):
        raise ValueError("The reviewed source record count does not match the preview.")

    return create_import_batch(
        connection_factory,
        organization_id,
        game_id,
        source_type,
        records,
        source_reference=preview_payload.get("source_reference"),
        source_url=preview_payload.get("source_url"),
        source_file_name=preview_payload.get("source_file_name"),
        created_by_user_id=created_by_user_id,
        source_document_content=preview_payload.get("source_document_content"),
        source_intelligence_metadata=preview_payload.get("source_intelligence_metadata"),
    )


def create_missing_player_from_candidate(
    connection_factory,
    organization_id: int,
    participant_candidate_id: int,
    team_id: int,
    reviewer_user_id: int | None = None,
):
    """Create or roster-add an unresolved PBP player, flagging new identities."""
    with connection_factory() as connection:
        with connection.transaction():
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        c.game_id, c.source_player_name, c.source_jersey_number,
                        c.match_status, g.season, g.home_team_id, g.away_team_id
                    FROM play_import_participant_candidates c
                    JOIN games g
                      ON g.id = c.game_id
                     AND g.organization_id = c.organization_id
                    WHERE c.id = %s AND c.organization_id = %s
                    FOR UPDATE OF c
                    """,
                    (participant_candidate_id, organization_id),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValueError("The unresolved player candidate was not found.")
                game_id, source_name, jersey, match_status, season, home_id, away_id = row
                if match_status != "unmatched":
                    raise ValueError(
                        "Only a clearly unmatched player can be auto-created. "
                        "Ambiguous jersey/name matches must be resolved against the "
                        "existing roster first."
                    )
                if team_id not in {home_id, away_id}:
                    raise ValueError(
                        "Assign the player to one of the two teams in this game."
                    )

                cur.execute(
                    """
                    SELECT name
                    FROM teams
                    WHERE id = %s AND organization_id = %s
                    """,
                    (team_id, organization_id),
                )
                team = cur.fetchone()
                if team is None:
                    raise ValueError("The selected team does not belong to this organization.")

                source_name = _clean(source_name)
                if not source_name:
                    raise ValueError("The source did not provide a usable player name.")
                compact = re.fullmatch(
                    r"([A-Za-z])\.?\s*([A-Za-z][A-Za-z'-]*)",
                    source_name,
                )
                if compact:
                    first_name, last_name = compact.group(1), compact.group(2)
                else:
                    parts = source_name.split()
                    first_name = parts[0] if parts else None
                    last_name = " ".join(parts[1:]) if len(parts) > 1 else None

                resolved = resolve_player(
                    cur,
                    organization_id,
                    source_name,
                    first_name=first_name,
                    last_name=last_name,
                    create_if_missing=True,
                    create_aliases=False,
                )
                if resolved["status"] == "ambiguous":
                    reason = resolved.get("reason") or (
                        "This source name may match an existing player identity."
                    )
                    cur.execute(
                        """
                        UPDATE play_import_participant_candidates
                        SET match_status = 'ambiguous',
                            confidence = 0.35,
                            notes = %s
                        WHERE id = %s AND organization_id = %s
                        """,
                        (
                            reason,
                            participant_candidate_id,
                            organization_id,
                        ),
                    )
                    return {
                        "status": "ambiguous",
                        "reason": reason,
                        "candidate_id": participant_candidate_id,
                    }
                player_id = resolved.get("player_id")
                if player_id is None:
                    raise ValueError("The player identity could not be resolved.")

                is_new_player = resolved["status"] == "created"
                if is_new_player:
                    cur.execute(
                        """
                        UPDATE players
                        SET needs_identity_review = TRUE,
                            identity_review_notes = %s
                        WHERE id = %s AND organization_id = %s
                        """,
                        (
                            "Created from a play-by-play import. Verify the full name, "
                            "team, jersey number, and identity before relying on statistics.",
                            player_id,
                            organization_id,
                        ),
                    )

                if season is None:
                    raise ValueError(
                        "Set the game's season before adding a newly identified player to a roster."
                    )
                cur.execute(
                    """
                    SELECT id
                    FROM team_rosters
                    WHERE organization_id = %s
                      AND team_id = %s
                      AND season = %s
                      AND status = 'active'
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (organization_id, team_id, season),
                )
                roster = cur.fetchone()
                if roster is None:
                    cur.execute(
                        """
                        INSERT INTO team_rosters (
                            organization_id, team_id, season, status
                        )
                        VALUES (%s, %s, %s, 'active')
                        RETURNING id
                        """,
                        (organization_id, team_id, season),
                    )
                    roster_id = cur.fetchone()[0]
                else:
                    roster_id = roster[0]

                if jersey:
                    cur.execute(
                        """
                        SELECT player_id
                        FROM roster_memberships
                        WHERE organization_id = %s
                          AND roster_id = %s
                          AND jersey_number = %s
                          AND archived_at IS NULL
                          AND player_id <> %s
                        LIMIT 1
                        """,
                        (organization_id, roster_id, jersey, player_id),
                    )
                    jersey_conflict = cur.fetchone()
                    if jersey_conflict:
                        raise ValueError(
                            f"Jersey #{jersey} is already assigned to player "
                            f"#{jersey_conflict[0]} on this seasonal roster."
                        )

                cur.execute(
                    """
                    SELECT id
                    FROM roster_memberships
                    WHERE organization_id = %s
                      AND roster_id = %s
                      AND player_id = %s
                      AND archived_at IS NULL
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (organization_id, roster_id, player_id),
                )
                membership = cur.fetchone()
                if membership is None:
                    cur.execute(
                        """
                        INSERT INTO roster_memberships (
                            organization_id, roster_id, player_id,
                            jersey_number, height_inches, weight_lbs,
                            classification, major, hometown, high_school,
                            previous_school
                        )
                        VALUES (%s, %s, %s, %s, NULL, NULL, NULL, NULL, NULL, NULL, NULL)
                        RETURNING id
                        """,
                        (organization_id, roster_id, player_id, jersey),
                    )
                    membership_id = cur.fetchone()[0]
                else:
                    membership_id = membership[0]

                cur.execute(
                    """
                    SELECT id, team_id
                    FROM game_player_participation
                    WHERE organization_id = %s
                      AND game_id = %s
                      AND player_id = %s
                    FOR UPDATE
                    """,
                    (organization_id, game_id, player_id),
                )
                existing_participation = cur.fetchone()
                if existing_participation:
                    if existing_participation[1] != team_id:
                        raise ValueError(
                            "This player is already assigned to the other team in this game."
                        )
                    participation_id = existing_participation[0]
                else:
                    cur.execute(
                        """
                        INSERT INTO game_player_participation (
                            organization_id, game_id, team_id, player_id,
                            roster_membership_id, participation_status,
                            is_starter, jersey_number_snapshot, notes
                        )
                        VALUES (%s, %s, %s, %s, %s, 'unknown', FALSE, %s, %s)
                        RETURNING id
                        """,
                        (
                            organization_id, game_id, team_id, player_id,
                            membership_id, jersey,
                            "Added from PBP import; verify identity and game participation.",
                        ),
                    )
                    participation_id = cur.fetchone()[0]

                resolution_note = (
                    "New player identity created and flagged for verification."
                    if is_new_player
                    else "Existing player identity added to the selected seasonal roster."
                )
                cur.execute(
                    """
                    UPDATE play_import_participant_candidates
                    SET match_status = 'confirmed',
                        confidence = 1.0,
                        game_player_participation_id = %s,
                        player_id = %s,
                        team_id = %s,
                        reviewer_user_id = %s,
                        reviewed_at = CURRENT_TIMESTAMP,
                        notes = %s
                    WHERE id = %s AND organization_id = %s
                    """,
                    (
                        participation_id, player_id, team_id, reviewer_user_id,
                        resolution_note, participant_candidate_id, organization_id,
                    ),
                )
                cur.execute(
                    """
                    UPDATE play_action_participants
                    SET game_player_participation_id = %s,
                        player_id = %s,
                        team_id = %s,
                        match_status = 'confirmed',
                        confidence = 1.0,
                        notes = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE organization_id = %s
                      AND participant_candidate_id = %s
                    """,
                    (
                        participation_id, player_id, team_id, resolution_note,
                        organization_id, participant_candidate_id,
                    ),
                )
                _refresh_action_possession_transitions_for_candidate(
                    cur, organization_id, participant_candidate_id
                )
                return {
                    "player_id": player_id,
                    "participation_id": participation_id,
                    "roster_membership_id": membership_id,
                    "team_name": team[0],
                    "created_new_identity": is_new_player,
                    "needs_identity_review": is_new_player,
                }



def resolve_existing_player_candidate(
    connection_factory,
    organization_id: int,
    participant_candidate_id: int,
    player_id: int,
    team_id: int,
    reviewer_user_id: int | None = None,
):
    """Manually bind an ambiguous source mention to an existing player identity."""
    with connection_factory() as connection:
        with connection.transaction():
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        game_id, source_record_id, source_player_name,
                        source_jersey_number, match_status, notes
                    FROM play_import_participant_candidates
                    WHERE id = %s AND organization_id = %s
                    FOR UPDATE
                    """,
                    (participant_candidate_id, organization_id),
                )
                candidate = cur.fetchone()
                if candidate is None:
                    raise ValueError("The player candidate was not found.")
                game_id, source_record_id, source_name, jersey, match_status, previous_notes = candidate
                if match_status not in {"ambiguous", "unmatched"}:
                    raise ValueError(
                        "Only unresolved or ambiguous player candidates can be manually bound."
                    )

                result = _ensure_import_player_membership(
                    cur,
                    organization_id,
                    game_id,
                    source_name,
                    jersey,
                    team_id,
                    candidate_player_id=player_id,
                    reviewer_user_id=reviewer_user_id,
                )
                if result.get("status") not in {"created", "matched"}:
                    raise ValueError(
                        result.get("reason")
                        or "The selected player could not be associated with this game team."
                    )

                note = (
                    "Manually resolved to an existing player identity by the reviewer."
                )
                if previous_notes:
                    note += f" Previous automated review: {previous_notes}"
                cur.execute(
                    """
                    UPDATE play_import_participant_candidates
                    SET match_status = 'confirmed',
                        confidence = 1.0,
                        game_player_participation_id = %s,
                        player_id = %s,
                        team_id = %s,
                        reviewer_user_id = %s,
                        reviewed_at = CURRENT_TIMESTAMP,
                        notes = %s
                    WHERE id = %s AND organization_id = %s
                    """,
                    (
                        result["participation_id"],
                        result["player_id"],
                        result["team_id"],
                        reviewer_user_id,
                        note,
                        participant_candidate_id,
                        organization_id,
                    ),
                )
                cur.execute(
                    """
                    UPDATE play_action_participants
                    SET game_player_participation_id = %s,
                        player_id = %s,
                        team_id = %s,
                        match_status = 'confirmed',
                        confidence = 1.0,
                        notes = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE organization_id = %s
                      AND participant_candidate_id = %s
                    """,
                    (
                        result["participation_id"], result["player_id"],
                        result["team_id"], note, organization_id,
                        participant_candidate_id,
                    ),
                )
                _refresh_action_possession_transitions_for_candidate(
                    cur, organization_id, participant_candidate_id
                )
                if source_record_id is not None:
                    cur.execute(
                        """
                        SELECT import_batch_id
                        FROM play_import_source_records
                        WHERE id = %s AND organization_id = %s
                        """,
                        (source_record_id, organization_id),
                    )
                    batch_row = cur.fetchone()
                    if batch_row:
                        _append_batch_review_event(
                            cur, organization_id, batch_row[0],
                            "player_identity_candidate", participant_candidate_id,
                            "identity_resolved",
                            reviewer_user_id,
                            {
                                "source_name": source_name,
                                "source_jersey_number": jersey,
                                "previous_match_status": match_status,
                            },
                            {
                                "player_id": result["player_id"],
                                "team_id": result["team_id"],
                                "game_player_participation_id": result["participation_id"],
                                "match_status": "confirmed",
                            },
                        )
                cur.execute(
                    """
                    SELECT name
                    FROM teams
                    WHERE id = %s AND organization_id = %s
                    """,
                    (result["team_id"], organization_id),
                )
                team_row = cur.fetchone()
                return {
                    **result,
                    "team_name": team_row[0] if team_row else None,
                    "manually_resolved": True,
                }



def correct_participant_candidate_role(
    connection_factory,
    organization_id: int,
    participant_candidate_id: int,
    new_role: str,
    reviewer_user_id: int | None = None,
):
    """Correct an imported participant's action role before the play is accepted.

    This updates only the import candidate and its linked imported action
    participant. It never edits coach-owned play_participants or stat credits.
    """
    role_code = normalize_participation_role(new_role, allow_custom=False)
    side = role_side_of_ball(role_code)
    with connection_factory() as connection:
        with connection.transaction():
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT source_record_id, role_guess, side_of_ball,
                           match_status, notes
                    FROM play_import_participant_candidates
                    WHERE id = %s AND organization_id = %s
                    FOR UPDATE
                    """,
                    (participant_candidate_id, organization_id),
                )
                candidate = cur.fetchone()
                if candidate is None:
                    raise ValueError("The participant candidate was not found.")
                source_record_id, previous_role, previous_side, match_status, previous_notes = candidate
                if match_status == "rejected":
                    raise ValueError("A rejected participant candidate cannot be corrected.")
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM play_import_reconciliations
                    WHERE organization_id = %s
                      AND source_record_id = %s
                      AND decision_status <> 'pending'
                    """,
                    (organization_id, source_record_id),
                )
                if cur.fetchone()[0]:
                    raise ValueError(
                        "Participant roles must be corrected before accepting or rejecting the play."
                    )
                if previous_role == role_code and previous_side == side:
                    return {
                        "changed": False,
                        "previous_role": previous_role,
                        "role": role_code,
                        "side_of_ball": side,
                    }
                note = (
                    f"Reviewer corrected participant role from "
                    f"{previous_role or 'unclassified'} to {role_code}."
                )
                if previous_notes:
                    note = f"{previous_notes} {note}"
                cur.execute(
                    """
                    UPDATE play_import_participant_candidates
                    SET role_guess = %s,
                        side_of_ball = %s,
                        reviewer_user_id = %s,
                        reviewed_at = CURRENT_TIMESTAMP,
                        notes = %s
                    WHERE id = %s AND organization_id = %s
                    """,
                    (
                        role_code, side, reviewer_user_id, note,
                        participant_candidate_id, organization_id,
                    ),
                )
                cur.execute(
                    """
                    UPDATE play_action_participants
                    SET participant_role = %s,
                        side_of_ball = %s,
                        notes = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE organization_id = %s
                      AND participant_candidate_id = %s
                    """,
                    (
                        role_code, side, note, organization_id,
                        participant_candidate_id,
                    ),
                )
                _refresh_action_possession_transitions_for_candidate(
                    cur, organization_id, participant_candidate_id
                )
                if source_record_id is not None:
                    cur.execute(
                        """
                        SELECT import_batch_id
                        FROM play_import_source_records
                        WHERE id = %s AND organization_id = %s
                        """,
                        (source_record_id, organization_id),
                    )
                    batch_row = cur.fetchone()
                    if batch_row:
                        _append_batch_review_event(
                            cur, organization_id, batch_row[0],
                            "participant_role", participant_candidate_id,
                            "role_corrected", reviewer_user_id,
                            {
                                "role": previous_role,
                                "side_of_ball": previous_side,
                            },
                            {"role": role_code, "side_of_ball": side},
                        )
                return {
                    "changed": True,
                    "previous_role": previous_role,
                    "previous_side_of_ball": previous_side,
                    "role": role_code,
                    "side_of_ball": side,
                }


def _event_to_play_values(event: Mapping[str, Any], game_name: str):
    event_type = _clean(event.get("event_type")) or EVENT_UNKNOWN
    description = _clean(event.get("description"))
    play_type = _clean(event.get("play_type")).casefold()
    if event_type == EVENT_SCRIMMAGE:
        if play_type in {"p", "pass", "passing", "pass_play"}:
            play_type = "pass"
        elif play_type in {"r", "run", "rush", "rushing", "run_play"}:
            play_type = "run"
        else:
            play_type = _infer_play_type_from_description(description)
        rpn = "P" if play_type == "pass" else "R" if play_type == "run" else None
    elif event_type == EVENT_NO_PLAY:
        rpn = "N"
    else:
        rpn = None
    return {
        "game_name": game_name,
        "quarter": event.get("quarter"),
        "game_time": event.get("clock"),
        "down": event.get("down"),
        "distance": event.get("distance"),
        "rpn": rpn,
        "yards_gained": event.get("yards_gained"),
        "result_reason": event.get("result") or description,
        "event_type": event_type,
    }




def _stat_values_for_participant(
    event: Mapping[str, Any],
    role: str,
    side_of_ball: str | None = None,
):
    """Return only conservative player stat credits supported by the source text."""
    description = _clean(event.get("description")).casefold()
    result = _clean(event.get("result")).casefold()
    event_type = _clean(event.get("event_type")).casefold()
    play_type = _clean(event.get("play_type")).casefold()
    yards = event.get("yards_gained")
    # A post-catch advance is a distinct action, not a rushing attempt.
    # Whole-play passing yards are not YAC and must not become rush yards.
    if (
        role == "ball_carrier"
        and event.get("participant_action_type") == "post_catch_advance"
    ):
        return {}
    complete = bool(
        re.search(r"\b(?:complete|completed|caught|reception|touchdown)\b", description)
        or result in {"complete", "completion", "touchdown"}
    )
    touchdown = "touchdown" in description or "touchdown" in result
    intercepted = "intercept" in description or "intercept" in result
    fumbled = "fumble" in description

    values = {}
    if role == "ball_carrier" and (
        play_type == "run" or re.search(r"\b(?:rush|rushed|run|ran|scramble|kneel)\b", description)
    ):
        values["rush_attempts"] = 1
        if yards is not None:
            values["rush_yards"] = int(yards)
        if touchdown:
            values["rush_touchdowns"] = 1
        if fumbled:
            values["rush_fumbles"] = 1
    elif role == "passer" and (
        play_type == "pass" or re.search(r"\b(?:pass|incomplete|intercept)\b", description)
    ):
        values["pass_attempts"] = 1
        if complete and not intercepted:
            values["pass_completions"] = 1
            if yards is not None:
                values["pass_yards"] = int(yards)
            if touchdown:
                values["pass_touchdowns"] = 1
        if intercepted:
            values["interceptions_thrown"] = 1
    elif role == "target":
        # An incomplete pass still records an intended target, but not a catch.
        values["targets"] = 1
    elif role == "receiver":
        values["targets"] = 1
        if complete and not intercepted:
            values["receptions"] = 1
            if yards is not None:
                values["receiving_yards"] = int(yards)
            if touchdown:
                values["receiving_touchdowns"] = 1
    elif role == "tackler":
        values["tackles_solo"] = 1
    elif role == "sack_player":
        values["sacks"] = 1
        if yards is not None:
            values["sack_yards"] = abs(int(yards))
    elif role == "pass_defender":
        values["passes_defended"] = 1
    elif role == "assisted_tackler":
        values["tackles_assisted"] = 1
    elif role == "forced_fumble":
        values["forced_fumbles"] = 1
    elif role == "fumble_recovery":
        values["fumble_recoveries"] = 1
    elif role == "interceptor":
        values["interceptions"] = 1
    elif role == "kicker" and event_type == EVENT_FIELD_GOAL:
        values["field_goal_attempts"] = 1
        if "blocked" in description:
            values["field_goals_blocked"] = 1
        elif re.search(r"\b(?:no good|not good|miss(?:ed|es)?|wide|short)\b", description):
            values["field_goals_missed"] = 1
        elif re.search(r"\b(?:good|made|successful)\b", description):
            values["field_goals_made"] = 1
    elif role == "kicker" and event_type == EVENT_TRY:
        values["extra_point_attempts"] = 1
        if "blocked" in description:
            values["extra_points_blocked"] = 1
        elif re.search(r"\b(?:no good|not good|miss(?:ed|es)?|wide|short)\b", description):
            values["extra_points_missed"] = 1
        elif re.search(r"\b(?:good|made|successful)\b", description):
            values["extra_points_made"] = 1
    elif role == "punter" and event_type == EVENT_PUNT:
        values["punt_attempts"] = 1
        if yards is not None:
            values["punt_yards"] = abs(int(yards))
    elif role in {"returner", "kick_returner"} and event_type == EVENT_KICKOFF:
        values["kick_returns"] = 1
        if yards is not None:
            values["kick_return_yards"] = int(yards)
        if touchdown:
            values["kick_return_touchdowns"] = 1
    elif role in {"returner", "punt_returner"} and event_type == EVENT_PUNT:
        values["punt_returns"] = 1
        if yards is not None:
            values["punt_return_yards"] = int(yards)
        if touchdown:
            values["punt_return_touchdowns"] = 1
    elif role == "lateral_receiver":
        # This is a source-reported ball-advancement event, not a reception.
        values["lateral_advances"] = 1
        if yards is not None:
            values["lateral_advancement_yards"] = int(yards)
    elif role == "defensive_returner":
        if yards is not None:
            if "intercept" in description:
                values["interception_return_yards"] = int(yards)
            elif side_of_ball == "defense":
                values["fumble_return_yards"] = int(yards)
            else:
                # Do not label an uncertain/offensive fumble advancement as
                # defensive return production before the recovering side is known.
                values["fumble_recovery_advancement_yards"] = int(yards)
        if touchdown:
            if "intercept" in description or side_of_ball == "defense":
                values["defensive_touchdowns"] = 1
            else:
                values["fumble_recovery_touchdowns"] = 1
    return values


def _persist_participant_stat_credits(
    cur,
    organization_id: int,
    game_id: int,
    play_id: int,
    participation_id: int,
    source_record_id: int,
    event: Mapping[str, Any],
    role: str,
    created_by_user_id: int | None,
    side_of_ball: str | None = None,
):
    values = _stat_values_for_participant(event, role, side_of_ball)
    if not values:
        return 0
    inserted = 0
    for stat_code, stat_value in values.items():
        cur.execute(
            """
            SELECT id
            FROM stat_definitions
            WHERE stat_code = %s
              AND (organization_id = %s OR organization_id IS NULL)
              AND scope = 'player'
              AND is_active = TRUE
            ORDER BY CASE WHEN organization_id = %s THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (stat_code, organization_id, organization_id),
        )
        definition = cur.fetchone()
        if definition is None:
            continue
        stat_definition_id = definition[0]
        cur.execute(
            """
            SELECT id
            FROM player_stat_credits
            WHERE organization_id = %s
              AND game_id = %s
              AND game_player_participation_id = %s
              AND play_id = %s
              AND stat_definition_id = %s
              AND data_origin = 'play_by_play_import'
              AND source_record_id = %s
            LIMIT 1
            """,
            (
                organization_id, game_id, participation_id, play_id,
                stat_definition_id, source_record_id,
            ),
        )
        if cur.fetchone() is not None:
            continue
        cur.execute(
            """
            INSERT INTO player_stat_credits (
                organization_id, game_id, game_player_participation_id,
                play_id, stat_definition_id, stat_value, data_origin,
                record_status, created_by_user_id, source_record_id, notes
            )
            VALUES (%s, %s, %s, %s, %s, %s, 'play_by_play_import',
                    'accepted', %s, %s, %s)
            """,
            (
                organization_id, game_id, participation_id, play_id,
                stat_definition_id, stat_value, created_by_user_id,
                source_record_id,
                "Derived from a human-accepted play-by-play event and participant role.",
            ),
        )
        inserted += 1
    return inserted



def _select_action_participant_candidate(
    candidate_rows,
    source_name: str,
    role: str | None,
    jersey: str | None,
):
    """Select a candidate only when source name, role, and jersey agree."""
    name_key = _clean(source_name).casefold()
    role_key = _clean(role).casefold()
    possible = [
        row for row in candidate_rows
        if _clean(row[1]).casefold() == name_key
        and _clean(row[3]).casefold() == role_key
    ]
    if not possible:
        return None

    jersey_key = str(jersey or "").lstrip("0")
    if jersey_key:
        possible = [
            row for row in possible
            if str(row[2] or "").lstrip("0") == jersey_key
        ]
        if not possible:
            return None

    identities = {(row[7], row[8], row[9]) for row in possible}
    if len(identities) != 1:
        return None
    return max(
        possible,
        key=lambda row: (
            row[5] in {"confirmed", "matched"},
            float(row[6] or 0),
            row[0],
        ),
    )


def _persist_play_action_sequence(
    cur,
    organization_id: int,
    game_id: int,
    play_id: int,
    source_record_id: int,
    event: Mapping[str, Any],
):
    """Persist the ordered actions and their independent participant links.

    This layer is intentionally separate from play_participants and stat
    credits: one player may perform several actions in one play, and an
    action may remain linked to an unresolved source identity for review.
    """
    actions = event.get("action_sequence") or []
    if not isinstance(actions, list):
        return 0

    cur.execute(
        """
        DELETE FROM play_actions
        WHERE organization_id = %s AND game_id = %s
          AND play_id = %s
          AND data_origin = 'play_by_play_import'
        """,
        (organization_id, game_id, play_id),
    )
    cur.execute(
        """
        SELECT
            id, source_player_name, source_jersey_number, role_guess,
            side_of_ball, match_status, confidence,
            game_player_participation_id, player_id, team_id, notes
        FROM play_import_participant_candidates
        WHERE organization_id = %s AND game_id = %s
          AND source_record_id = %s
          AND (play_id = %s OR play_id IS NULL)
        ORDER BY id
        """,
        (organization_id, game_id, source_record_id, play_id),
    )
    candidate_rows = cur.fetchall()
    current_possession = event.get("possession_team_id")
    previous_spot = _clean(event.get("yardline")) or None
    persisted = 0
    for index, action in enumerate(actions, start=1):
        if not isinstance(action, Mapping):
            continue
        sequence = int(action.get("action_sequence") or index)
        action_type = _clean(action.get("action_type")) or "unclassified"
        role = _clean(action.get("participant_role")) or None
        source_name = _clean(action.get("source_player_name"))
        jersey = _clean(action.get("jersey_number")) or None
        candidate = _select_action_participant_candidate(
            candidate_rows, source_name, role, jersey
        )

        candidate_id = candidate[0] if candidate else None
        participation_id = candidate[7] if candidate else None
        player_id = candidate[8] if candidate else None
        team_id = candidate[9] if candidate else None
        match_status = candidate[5] if candidate else (
            "ambiguous"
            if any(
                _clean(row[1]).casefold() == source_name.casefold()
                and _clean(row[3]).casefold() == (role or "").casefold()
                for row in candidate_rows
            )
            else "unmatched"
        )
        confidence = float(candidate[6] or 0) if candidate else 0.0
        side = candidate[4] if candidate else (
            _clean(action.get("side_of_ball")) or "unknown"
        )
        notes = candidate[10] if candidate else (
            "No unique candidate matched the source name, role, and jersey evidence."
            if match_status == "ambiguous" else None
        )

        possession_before = current_possession
        possession_after = current_possession
        transition_reason = None
        transition_confidence = None
        action_supports_transition = (
            role == "interceptor"
            and action_type in {"interception", "fumble_or_interception_return"}
        ) or (
            role == "fumble_recovery"
            and action_type in {"fumble_recovery", "fumble_or_interception_return"}
        )
        if (
            action_supports_transition
            and team_id is not None
            and current_possession is not None
            and int(team_id) != int(current_possession)
            and match_status in {"matched", "confirmed"}
        ):
            possession_after = team_id
            transition_reason = (
                "interception" if role == "interceptor" else "fumble_recovery"
            )
            transition_confidence = confidence
            current_possession = team_id

        field_spot = _clean(action.get("field_position")) or None
        cur.execute(
            """
            INSERT INTO play_actions (
                organization_id, game_id, play_id, source_record_id,
                action_sequence, action_type, action_detail, yards,
                field_position_before, field_position_after,
                possession_team_before_id, possession_team_after_id,
                possession_transition_reason, possession_transition_confidence,
                source_context_before, source_context_after, source_payload
            )
            VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s::jsonb
            )
            ON CONFLICT (organization_id, play_id, action_sequence)
            DO UPDATE SET
                source_record_id = EXCLUDED.source_record_id,
                action_type = EXCLUDED.action_type,
                action_detail = EXCLUDED.action_detail,
                yards = EXCLUDED.yards,
                field_position_before = EXCLUDED.field_position_before,
                field_position_after = EXCLUDED.field_position_after,
                possession_team_before_id = EXCLUDED.possession_team_before_id,
                possession_team_after_id = EXCLUDED.possession_team_after_id,
                possession_transition_reason = EXCLUDED.possession_transition_reason,
                possession_transition_confidence = EXCLUDED.possession_transition_confidence,
                source_context_before = EXCLUDED.source_context_before,
                source_context_after = EXCLUDED.source_context_after,
                source_payload = EXCLUDED.source_payload,
                updated_at = CURRENT_TIMESTAMP
            RETURNING id
            """,
            (
                organization_id, game_id, play_id, source_record_id,
                sequence, action_type, action.get("participant_reference"),
                action.get("yards"), previous_spot, field_spot,
                possession_before, possession_after, transition_reason,
                transition_confidence, action.get("source_context_before"),
                action.get("source_context_after"),
                json.dumps(dict(action), ensure_ascii=False, default=str),
            ),
        )
        action_id = cur.fetchone()[0]
        previous_spot = field_spot or previous_spot

        if source_name or candidate is not None:
            cur.execute(
                """
                INSERT INTO play_action_participants (
                    organization_id, game_id, play_id, action_id,
                    source_record_id, participant_candidate_id,
                    game_player_participation_id, player_id, team_id,
                    source_player_name, source_jersey_number,
                    participant_role, side_of_ball, match_status,
                    confidence, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (
                    action_id, source_player_name, participant_role
                )
                DO UPDATE SET
                    participant_candidate_id = EXCLUDED.participant_candidate_id,
                    game_player_participation_id = EXCLUDED.game_player_participation_id,
                    player_id = EXCLUDED.player_id,
                    team_id = EXCLUDED.team_id,
                    source_jersey_number = EXCLUDED.source_jersey_number,
                    side_of_ball = EXCLUDED.side_of_ball,
                    match_status = EXCLUDED.match_status,
                    confidence = EXCLUDED.confidence,
                    notes = EXCLUDED.notes,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    organization_id, game_id, play_id, action_id,
                    source_record_id, candidate_id, participation_id,
                    player_id, team_id, source_name, jersey, role, side,
                    match_status, confidence, notes,
                ),
            )
        persisted += 1
    return persisted



def _refresh_action_possession_transitions_for_candidate(
    cur,
    organization_id: int,
    participant_candidate_id: int,
):
    """Re-evaluate ordered possession changes after a player identity is resolved."""
    cur.execute(
        """
        SELECT DISTINCT play_id
        FROM play_action_participants
        WHERE organization_id = %s
          AND participant_candidate_id = %s
          AND play_id IS NOT NULL
        """,
        (organization_id, participant_candidate_id),
    )
    play_ids = [row[0] for row in cur.fetchall()]
    for play_id in play_ids:
        cur.execute(
            """
            SELECT
                a.id,
                a.action_sequence,
                a.action_type,
                a.possession_team_before_id,
                transition.participant_role,
                transition.team_id,
                transition.match_status,
                transition.confidence
            FROM play_actions a
            LEFT JOIN LATERAL (
                SELECT
                    ap.participant_role,
                    ap.team_id,
                    ap.match_status,
                    ap.confidence
                FROM play_action_participants ap
                WHERE ap.organization_id = a.organization_id
                  AND ap.action_id = a.id
                  AND (
                      (
                          ap.participant_role = 'interceptor'
                          AND a.action_type IN (
                              'interception', 'fumble_or_interception_return'
                          )
                      )
                      OR (
                          ap.participant_role = 'fumble_recovery'
                          AND a.action_type IN (
                              'fumble_recovery', 'fumble_or_interception_return'
                          )
                      )
                  )
                ORDER BY
                    CASE WHEN ap.match_status IN ('matched', 'confirmed')
                         THEN 0 ELSE 1 END,
                    ap.id
                LIMIT 1
            ) transition ON TRUE
            WHERE a.organization_id = %s AND a.play_id = %s
            ORDER BY a.action_sequence
            """,
            (organization_id, play_id),
        )
        actions = cur.fetchall()
        if not actions:
            continue
        current_possession = actions[0][3]
        for (
            action_id, _sequence, action_type, _old_before,
            role, team_id, match_status, confidence
        ) in actions:
            possession_before = current_possession
            possession_after = current_possession
            transition_reason = None
            transition_confidence = None
            action_supports_transition = (
                role == "interceptor"
                and action_type in {"interception", "fumble_or_interception_return"}
            ) or (
                role == "fumble_recovery"
                and action_type in {"fumble_recovery", "fumble_or_interception_return"}
            )
            if (
                action_supports_transition
                and team_id is not None
                and current_possession is not None
                and int(team_id) != int(current_possession)
                and match_status in {"matched", "confirmed"}
            ):
                possession_after = team_id
                transition_reason = (
                    "interception" if role == "interceptor" else "fumble_recovery"
                )
                transition_confidence = float(confidence or 0)
                current_possession = team_id
            cur.execute(
                """
                UPDATE play_actions
                SET possession_team_before_id = %s,
                    possession_team_after_id = %s,
                    possession_transition_reason = %s,
                    possession_transition_confidence = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s AND organization_id = %s
                """,
                (
                    possession_before, possession_after, transition_reason,
                    transition_confidence, action_id, organization_id,
                ),
            )



def _recalculate_team_game_stats(
    connection,
    cur,
    organization_id: int,
    game_id: int,
    created_by_user_id: int | None,
    batch_id: int,
):
    """Refresh calculated team totals from accepted plays without touching coach entries."""
    seed_global_stat_catalog(connection)
    cur.execute(
        """
        SELECT
            possession_team_id,
            COUNT(*) FILTER (
                WHERE COALESCE(event_type, 'scrimmage') = 'scrimmage'
                  AND COALESCE(rpn, '') IN ('R', 'P', '')
            ) AS team_plays,
            COALESCE(SUM(yards_gained) FILTER (
                WHERE COALESCE(event_type, 'scrimmage') = 'scrimmage'
                  AND COALESCE(rpn, '') IN ('R', 'P', '')
            ), 0) AS team_total_yards,
            COALESCE(SUM(yards_gained) FILTER (
                WHERE COALESCE(event_type, 'scrimmage') = 'scrimmage'
                  AND rpn = 'R'
            ), 0) AS team_rush_yards,
            COALESCE(SUM(yards_gained) FILTER (
                WHERE COALESCE(event_type, 'scrimmage') = 'scrimmage'
                  AND rpn = 'P'
            ), 0) AS team_pass_yards
        FROM plays
        WHERE organization_id = %s
          AND game_id = %s
          AND possession_team_id IS NOT NULL
        GROUP BY possession_team_id
        """,
        (organization_id, game_id),
    )
    team_totals = cur.fetchall()
    metrics = (
        "team_plays",
        "team_total_yards",
        "team_rush_yards",
        "team_pass_yards",
    )
    # Reset only importer-calculated records before rebuilding the current
    # picture. Coach-entered and source-reference records are never touched.
    cur.execute(
        """
        UPDATE team_game_stat_records AS record
        SET stat_value = 0,
            updated_at = CURRENT_TIMESTAMP
        FROM stat_definitions AS definition
        WHERE record.stat_definition_id = definition.id
          AND record.organization_id = %s
          AND record.game_id = %s
          AND record.data_origin = 'calculated'
          AND definition.stat_code = ANY(%s)
        """,
        (organization_id, game_id, list(metrics)),
    )
    for team_id, *values in team_totals:
        for stat_code, stat_value in zip(metrics, values):
            cur.execute(
                """
                SELECT id
                FROM stat_definitions
                WHERE stat_code = %s
                  AND (organization_id = %s OR organization_id IS NULL)
                  AND scope = 'team'
                  AND is_active = TRUE
                ORDER BY CASE WHEN organization_id = %s THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (stat_code, organization_id, organization_id),
            )
            definition = cur.fetchone()
            if definition is None:
                continue
            stat_definition_id = definition[0]
            cur.execute(
                """
                SELECT id
                FROM team_game_stat_records
                WHERE organization_id = %s
                  AND game_id = %s
                  AND team_id = %s
                  AND stat_definition_id = %s
                  AND data_origin = 'calculated'
                ORDER BY id
                LIMIT 1
                """,
                (organization_id, game_id, team_id, stat_definition_id),
            )
            existing = cur.fetchone()
            if existing:
                cur.execute(
                    """
                    UPDATE team_game_stat_records
                    SET stat_value = %s,
                        record_status = 'accepted',
                        created_by_user_id = %s,
                        notes = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE organization_id = %s
                      AND game_id = %s
                      AND team_id = %s
                      AND stat_definition_id = %s
                      AND data_origin = 'calculated'
                    """,
                    (
                        stat_value, created_by_user_id,
                        f"Calculated from accepted play records; latest batch #{batch_id}.",
                        organization_id, game_id, team_id, stat_definition_id,
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO team_game_stat_records (
                        organization_id, game_id, team_id, stat_definition_id,
                        stat_value, data_origin, record_status,
                        created_by_user_id, notes
                    )
                    VALUES (%s, %s, %s, %s, %s, 'calculated', 'accepted', %s, %s)
                    """,
                    (
                        organization_id, game_id, team_id, stat_definition_id,
                        stat_value, created_by_user_id,
                        f"Calculated from accepted play records; batch #{batch_id}.",
                    ),
                )


def _resolve_possession_team_id(
    cur,
    organization_id: int,
    team_name: str | None,
    game_id: int | None = None,
):
    name = _clean(team_name)
    if not name:
        return None
    allowed_team_ids = None
    if game_id is not None:
        cur.execute(
            """
            SELECT home_team_id, away_team_id
            FROM games
            WHERE organization_id = %s AND id = %s
            """,
            (organization_id, game_id),
        )
        game = cur.fetchone()
        if game is None:
            return None
        allowed_team_ids = [team_id for team_id in game if team_id is not None]
    resolution = resolve_team(
        cur,
        organization_id,
        name,
        allowed_team_ids=allowed_team_ids,
    )
    return resolution["team_id"] if resolution["status"] == "matched" else None


def _insert_imported_play(
    cur,
    organization_id: int,
    game_id: int,
    game_name: str,
    event: Mapping[str, Any],
    play_number: int,
    series_number: int | None = None,
):
    values = _event_to_play_values(event, game_name)
    possession_team_id = _resolve_possession_team_id(
        cur, organization_id, event.get("possession_team_name"), game_id
    )
    cur.execute(
        """
        INSERT INTO plays (
            game_name, series_number, play_number, quarter, game_time,
            down, distance, hash, rpn, yards_gained, result_reason,
            yardline, organization_id, game_id, event_type, possession_team_id,
            down_origin, distance_origin, yards_gained_origin
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, %s, %s,
                %s, NULL, %s, %s, %s, %s,
                CASE WHEN %s THEN 'unset' ELSE 'source' END,
                CASE WHEN %s THEN 'unset' ELSE 'source' END,
                CASE WHEN %s THEN 'unset' ELSE 'source' END)
        RETURNING id
        """,
        (
            game_name, series_number, play_number, values["quarter"], values["game_time"],
            values["down"], values["distance"], values["rpn"],
            values["yards_gained"], values["result_reason"],
            organization_id, game_id, values["event_type"], possession_team_id,
            values["down"] is None, values["distance"] is None, values["yards_gained"] is None,
        ),
    )
    return cur.fetchone()[0]


def _apply_split_correction(
    connection,
    cur,
    organization_id: int,
    game_id: int,
    game_name: str,
    batch_id: int,
    source_record_id: int,
    reconciliation_id: int,
    existing_play_id: int | None,
    corrected_records: list[Mapping[str, Any]],
    reviewer_user_id: int | None,
    overwrite_existing: bool,
    apply_participants: bool,
):
    if not isinstance(corrected_records, list) or len(corrected_records) < 2:
        raise ValueError(
            "A combined event must be corrected into at least two separate play rows."
        )
    events = normalize_events(corrected_records)
    if len(events) < 2 or any(event.event_type in _TIMELINE_ONLY for event in events):
        raise ValueError(
            "Split corrections must contain at least two actual football play events."
        )

    sync_game_roster_participants(cur, organization_id, game_id)
    participants = _load_game_participants(cur, organization_id, game_id)

    cur.execute(
        """
        UPDATE play_import_participant_candidates
        SET match_status = 'rejected',
            notes = 'Superseded by the reviewed split correction.'
        WHERE organization_id = %s AND source_record_id = %s
          AND play_id IS NULL
        """,
        (organization_id, source_record_id),
    )
    if existing_play_id is not None:
        cur.execute(
            """
            SELECT play_number, series_number
            FROM plays
            WHERE id = %s AND organization_id = %s AND game_id = %s
            FOR UPDATE
            """,
            (existing_play_id, organization_id, game_id),
        )
        existing_sequence = cur.fetchone()
        if existing_sequence is None:
            raise ValueError("The existing play selected for splitting no longer exists.")
        cur.execute(
            """
            DELETE FROM player_stat_credits
            WHERE organization_id = %s AND game_id = %s
              AND play_id = %s AND data_origin = 'play_by_play_import'
            """,
            (organization_id, game_id, existing_play_id),
        )
        cur.execute(
            """
            DELETE FROM play_participants
            WHERE organization_id = %s AND game_id = %s
              AND play_id = %s AND data_origin = 'play_by_play_import'
            """,
            (organization_id, game_id, existing_play_id),
        )
        base_play_number, series_number = existing_sequence
        shift = len(events) - 1
        if shift:
            cur.execute(
                """
                UPDATE plays
                SET play_number = play_number + 1000000
                WHERE organization_id = %s AND game_id = %s
                  AND play_number > %s
                """,
                (organization_id, game_id, base_play_number),
            )
            cur.execute(
                """
                UPDATE plays
                SET play_number = play_number - 1000000 + %s
                WHERE organization_id = %s AND game_id = %s
                  AND play_number > %s
                """,
                (
                    shift, organization_id, game_id,
                    base_play_number + 1000000,
                ),
            )
        next_play_number = base_play_number + 1
    else:
        cur.execute(
            """
            SELECT COALESCE(MAX(play_number), 0) + 1
            FROM plays
            WHERE organization_id = %s AND game_id = %s
            """,
            (organization_id, game_id),
        )
        next_play_number = cur.fetchone()[0]
        series_number = None

    play_ids = []
    for event_index, normalized_event in enumerate(events):
        event = normalized_event.to_dict()
        if event_index == 0 and existing_play_id is not None:
            values = _event_to_play_values(event, game_name)
            cur.execute(
                """
                SELECT quarter, game_time, down, distance, rpn,
                       yards_gained, result_reason, event_type, possession_team_id,
                       down_origin, distance_origin, yards_gained_origin
                FROM plays
                WHERE id = %s AND organization_id = %s AND game_id = %s
                FOR UPDATE
                """,
                (existing_play_id, organization_id, game_id),
            )
            current = cur.fetchone()
            if current is None:
                raise ValueError("The existing play selected for splitting no longer exists.")
            current_values = current[:9]
            current_origins = current[9:12]
            proposed = [
                values["quarter"], values["game_time"], values["down"],
                values["distance"], values["rpn"], values["yards_gained"],
                values["result_reason"], values["event_type"],
                _resolve_possession_team_id(
                    cur, organization_id, event.get("possession_team_name"), game_id
                ),
            ]
            def split_field_is_auto(index):
                return (
                    (index == 2 and current_origins[0] == "auto")
                    or (index == 3 and current_origins[1] == "auto")
                    or (index == 5 and current_origins[2] == "auto")
                )

            def split_field_is_manual(index):
                return (
                    (index == 2 and current_origins[0] == "manual")
                    or (index == 3 and current_origins[1] == "manual")
                    or (index == 5 and current_origins[2] == "manual")
                )

            if not overwrite_existing and any(
                old not in (None, "")
                and new not in (None, "")
                and old != new
                and not split_field_is_auto(index)
                for index, (old, new) in enumerate(zip(current_values, proposed))
            ):
                raise ValueError(
                    "Splitting this event would replace populated manual/source play fields. "
                    "Enable the explicit overwrite option and try again."
                )
            merged = [
                new if new is not None and (
                    overwrite_existing
                    or (
                        not split_field_is_manual(index)
                        and (old in (None, "") or split_field_is_auto(index))
                    )
                ) else old
                for index, (old, new) in enumerate(zip(current_values, proposed))
            ]
            cur.execute(
                """
                UPDATE plays
                SET quarter = %s, game_time = %s, down = %s,
                    distance = %s, rpn = %s, yards_gained = %s,
                    result_reason = %s, event_type = %s,
                    possession_team_id = %s,
                    down_origin = CASE WHEN %s THEN 'source' ELSE down_origin END,
                    distance_origin = CASE WHEN %s THEN 'source' ELSE distance_origin END,
                    yards_gained_origin = CASE WHEN %s THEN 'source' ELSE yards_gained_origin END
                WHERE id = %s AND organization_id = %s AND game_id = %s
                """,
                tuple(merged) + (
                    values["down"] is not None and (
                        overwrite_existing
                        or (current_origins[0] != "manual" and (
                            current_values[2] in (None, "") or current_origins[0] == "auto"
                        ))
                    ),
                    values["distance"] is not None and (
                        overwrite_existing
                        or (current_origins[1] != "manual" and (
                            current_values[3] in (None, "") or current_origins[1] == "auto"
                        ))
                    ),
                    values["yards_gained"] is not None and (
                        overwrite_existing
                        or (current_origins[2] != "manual" and (
                            current_values[5] in (None, "") or current_origins[2] == "auto"
                        ))
                    ),
                    existing_play_id, organization_id, game_id,
                ),
            )
            play_id = existing_play_id
        else:
            play_id = _insert_imported_play(
                cur, organization_id, game_id, game_name,
                event, next_play_number, series_number=series_number,
            )
            next_play_number += 1
        play_ids.append(play_id)

        if source_record_id is not None:
            cur.execute(
                """
                INSERT INTO play_import_record_play_links (
                    organization_id, source_record_id, play_id, relationship_type
                )
                VALUES (%s, %s, %s, 'split')
                ON CONFLICT (source_record_id, play_id) DO NOTHING
                """,
                (organization_id, source_record_id, play_id),
            )

        candidate_rows = _participant_candidates(
            normalized_event.description, participants
        )
        for candidate in candidate_rows:
            cur.execute(
                """
                INSERT INTO play_import_participant_candidates (
                    organization_id, game_id, source_record_id, play_id,
                    source_jersey_number, source_player_name, participant_yards,
                    role_guess, side_of_ball, match_status, confidence,
                    game_player_participation_id, player_id, team_id, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    organization_id, game_id, source_record_id, play_id,
                    candidate["source_jersey_number"],
                    candidate["source_player_name"], candidate["participant_yards"],
                    candidate["role_guess"], candidate["side_of_ball"],
                    candidate["match_status"], candidate["confidence"],
                    candidate["game_player_participation_id"],
                    candidate["player_id"], candidate["team_id"],
                    candidate["notes"],
                ),
            )
            if (
                apply_participants
                and candidate["match_status"] == "matched"
                and candidate["game_player_participation_id"]
                and candidate["role_guess"]
            ):
                save_play_participant(
                    cur, organization_id, game_id, play_id,
                    candidate["game_player_participation_id"],
                    candidate["role_guess"],
                    side_of_ball=candidate["side_of_ball"],
                    notes="Imported from reviewed split play-by-play event.",
                    data_origin="play_by_play_import",
                )
                cur.execute(
                    """
                    UPDATE game_player_participation
                    SET participation_status = 'played',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE organization_id = %s AND game_id = %s AND id = %s
                    """,
                    (
                        organization_id, game_id,
                        candidate["game_player_participation_id"],
                    ),
                )
                seed_global_stat_catalog(connection)
                participant_event = dict(event)
                participant_event["participant_action_type"] = candidate.get("action_type")
                if candidate["participant_yards"] is not None:
                    participant_event["yards_gained"] = candidate["participant_yards"]
                _persist_participant_stat_credits(
                    cur, organization_id, game_id, play_id,
                    candidate["game_player_participation_id"],
                    source_record_id, participant_event,
                    candidate["role_guess"], reviewer_user_id,
                    side_of_ball=candidate["side_of_ball"],
                )

        action_event = _event_payload(normalized_event)
        action_event["possession_team_id"] = _resolve_possession_team_id(
            cur, organization_id, action_event.get("possession_team_name"), game_id
        )
        _persist_play_action_sequence(
            cur, organization_id, game_id, play_id,
            source_record_id, action_event,
        )

    first_play_id = play_ids[0]
    cur.execute(
        """
        UPDATE play_import_source_records
        SET record_status = 'matched', matched_play_id = %s
        WHERE id = %s AND organization_id = %s
        """,
        (first_play_id, source_record_id, organization_id),
    )
    cur.execute(
        """
        UPDATE play_import_reconciliations
        SET decision_status = 'corrected',
            reviewer_user_id = %s,
            reviewed_at = CURRENT_TIMESTAMP,
            proposed_payload = %s::jsonb
        WHERE id = %s AND organization_id = %s
        """,
        (
            reviewer_user_id,
            json.dumps(
                {"split_events": [event.to_dict() for event in events]},
                default=str,
            ),
            reconciliation_id, organization_id,
        ),
    )
    cur.execute(
        """
        UPDATE play_import_batches b
        SET import_status = CASE
            WHEN EXISTS (
                SELECT 1 FROM play_import_reconciliations r
                WHERE r.import_batch_id = b.id
                  AND r.organization_id = b.organization_id
                  AND r.decision_status = 'pending'
            ) OR EXISTS (
                SELECT 1 FROM play_import_stat_observations o
                WHERE o.import_batch_id = b.id
                  AND o.organization_id = b.organization_id
                  AND o.review_status = 'pending'
            ) THEN 'reconciliation_required'
            ELSE 'accepted'
        END,
        completed_at = CASE
            WHEN NOT EXISTS (
                SELECT 1 FROM play_import_reconciliations r
                WHERE r.import_batch_id = b.id
                  AND r.organization_id = b.organization_id
                  AND r.decision_status = 'pending'
            ) AND NOT EXISTS (
                SELECT 1 FROM play_import_stat_observations o
                WHERE o.import_batch_id = b.id
                  AND o.organization_id = b.organization_id
                  AND o.review_status = 'pending'
            ) THEN CURRENT_TIMESTAMP
            ELSE NULL
        END
        WHERE b.id = %s AND b.organization_id = %s
        """,
        (batch_id, organization_id),
    )
    cur.execute(
        """
        SELECT import_status FROM play_import_batches
        WHERE id = %s AND organization_id = %s
        """,
        (batch_id, organization_id),
    )
    if cur.fetchone()[0] == "accepted":
        _recalculate_team_game_stats(
            connection, cur, organization_id, game_id,
            reviewer_user_id, batch_id,
        )
    _mark_source_document_preserved_if_batch_reviewed(
        cur, organization_id, batch_id
    )
    return first_play_id


def _append_reconciliation_review_history(
    cur,
    organization_id: int,
    batch_id: int,
    reconciliation_id: int,
    source_record_id: int | None,
    existing_play_id: int | None,
    decision: str,
    reviewer_user_id: int | None,
    before_payload: Mapping[str, Any] | None,
    after_payload: Mapping[str, Any] | None,
):
    """Append an immutable-in-practice review event to existing batch JSONB metadata.

    This deliberately uses the existing batch metadata column so review history
    survives without introducing a schema migration or overwriting source facts.
    """
    cur.execute(
        """
        UPDATE play_import_batches
        SET source_metadata = jsonb_set(
            COALESCE(source_metadata, '{}'::jsonb),
            '{reconciliation_review_history}',
            (
                CASE
                    WHEN jsonb_typeof(
                        COALESCE(source_metadata->'reconciliation_review_history', '[]'::jsonb)
                    ) = 'array'
                    THEN COALESCE(source_metadata->'reconciliation_review_history', '[]'::jsonb)
                    ELSE '[]'::jsonb
                END
                || jsonb_build_array(jsonb_build_object(
                    'reconciliation_id', %s::bigint,
                    'source_record_id', %s::bigint,
                    'existing_play_id', %s::bigint,
                    'decision', %s::text,
                    'reviewer_user_id', %s::integer,
                    'reviewed_at', CURRENT_TIMESTAMP,
                    'before_payload', %s::jsonb,
                    'after_payload', %s::jsonb
                ))
            ),
            TRUE
        )
        WHERE id = %s AND organization_id = %s
        """,
        (
            reconciliation_id, source_record_id, existing_play_id,
            decision, reviewer_user_id,
            json.dumps(before_payload or {}, default=str),
            json.dumps(after_payload or {}, default=str),
            batch_id, organization_id,
        ),
    )
    if cur.rowcount != 1:
        raise ValueError("The import batch could not retain reconciliation review history.")


def apply_reconciliation_decision(
    connection_factory,
    organization_id: int,
    reconciliation_id: int,
    decision: str,
    reviewer_user_id: int | None = None,
    corrected_event: Mapping[str, Any] | list[Mapping[str, Any]] | None = None,
    overwrite_existing: bool = False,
    apply_participants: bool = False,
) -> int | None:
    """Apply one reviewed proposal without silently replacing populated fields."""
    decision = _clean(decision).casefold()
    if decision not in {"accepted", "rejected", "corrected"}:
        raise ValueError("Decision must be accepted, rejected, or corrected.")
    if decision == "corrected" and not corrected_event:
        raise ValueError("Provide corrected event data when choosing Corrected.")

    with connection_factory() as connection:
        with connection.transaction():
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        r.id, r.import_batch_id, r.source_record_id,
                        r.existing_play_id, r.proposed_action,
                        r.proposed_payload, r.decision_status,
                        b.game_id, g.name, s.normalized_payload
                    FROM play_import_reconciliations r
                    JOIN play_import_batches b
                      ON b.id = r.import_batch_id
                     AND b.organization_id = r.organization_id
                    JOIN games g
                      ON g.id = b.game_id
                     AND g.organization_id = b.organization_id
                    LEFT JOIN play_import_source_records s
                      ON s.id = r.source_record_id
                     AND s.organization_id = r.organization_id
                    WHERE r.id = %s AND r.organization_id = %s
                    FOR UPDATE OF r
                    """,
                    (reconciliation_id, organization_id),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValueError("Reconciliation item was not found.")
                (
                    _rid, batch_id, source_record_id, existing_play_id,
                    proposed_action, proposed_payload, current_decision,
                    game_id, game_name, normalized_payload,
                ) = row

                if current_decision != "pending" and not (
                    current_decision == "accepted"
                    and decision == "accepted"
                    and apply_participants
                ):
                    raise ValueError(
                        "This reconciliation item has already been reviewed. "
                        "Only an accepted item may be reopened to apply its "
                        "high-confidence player-role matches."
                    )

                if decision == "rejected":
                    cur.execute(
                        """
                        UPDATE play_import_reconciliations
                        SET decision_status = 'rejected',
                            reviewer_user_id = %s,
                            reviewed_at = CURRENT_TIMESTAMP
                        WHERE id = %s AND organization_id = %s
                        """,
                        (reviewer_user_id, reconciliation_id, organization_id),
                    )
                    if source_record_id is not None:
                        cur.execute(
                            """
                            UPDATE play_import_source_records
                            SET record_status = 'rejected'
                            WHERE id = %s AND organization_id = %s
                            """,
                            (source_record_id, organization_id),
                        )
                    cur.execute(
                        """
                        UPDATE play_import_batches b
                        SET import_status = CASE
                            WHEN EXISTS (
                                SELECT 1 FROM play_import_reconciliations r
                                WHERE r.import_batch_id = b.id
                                  AND r.organization_id = b.organization_id
                                  AND r.decision_status = 'pending'
                            ) OR EXISTS (
                                SELECT 1 FROM play_import_stat_observations o
                                WHERE o.import_batch_id = b.id
                                  AND o.organization_id = b.organization_id
                                  AND o.review_status = 'pending'
                            ) THEN 'reconciliation_required'
                            ELSE 'accepted'
                        END,
                        completed_at = CASE
                            WHEN NOT EXISTS (
                                SELECT 1 FROM play_import_reconciliations r
                                WHERE r.import_batch_id = b.id
                                  AND r.organization_id = b.organization_id
                                  AND r.decision_status = 'pending'
                            ) AND NOT EXISTS (
                                SELECT 1 FROM play_import_stat_observations o
                                WHERE o.import_batch_id = b.id
                                  AND o.organization_id = b.organization_id
                                  AND o.review_status = 'pending'
                            ) THEN CURRENT_TIMESTAMP
                            ELSE NULL
                        END
                        WHERE b.id = %s AND b.organization_id = %s
                        """,
                        (batch_id, organization_id),
                    )
                    _append_reconciliation_review_history(
                        cur, organization_id, batch_id, reconciliation_id,
                        source_record_id, existing_play_id, "rejected",
                        reviewer_user_id, proposed_payload,
                        {
                            "proposed_action": proposed_action,
                            "record_status": "rejected",
                        },
                    )
                    _mark_source_document_preserved_if_batch_reviewed(
                        cur, organization_id, batch_id
                    )
                    return None

                if proposed_action == "split" and decision == "corrected":
                    play_id = _apply_split_correction(
                        connection,
                        cur,
                        organization_id,
                        game_id,
                        game_name,
                        batch_id,
                        source_record_id,
                        reconciliation_id,
                        existing_play_id,
                        corrected_event,
                        reviewer_user_id,
                        overwrite_existing,
                        apply_participants,
                    )
                    _append_reconciliation_review_history(
                        cur, organization_id, batch_id, reconciliation_id,
                        source_record_id, existing_play_id, "corrected",
                        reviewer_user_id, proposed_payload,
                        {
                            "proposed_action": "split",
                            "events": corrected_event if isinstance(corrected_event, list) else [corrected_event],
                        },
                    )
                    return play_id

                event = dict(corrected_event) if decision == "corrected" else (
                    normalized_payload or proposed_payload or {}
                )
                if proposed_action in {"ignore", "unmatched"}:
                    play_id = existing_play_id
                elif proposed_action in {"split", "combine"} and decision != "corrected":
                    raise ValueError(
                        "This item needs an explicit corrected event breakdown; "
                        "it cannot be split or combined automatically."
                    )
                elif proposed_action == "insert" or existing_play_id is None:
                    values = _event_to_play_values(event, game_name)
                    cur.execute(
                        """
                        SELECT COALESCE(MAX(play_number), 0) + 1
                        FROM plays
                        WHERE organization_id = %s AND game_id = %s
                        """,
                        (organization_id, game_id),
                    )
                    next_play_number = cur.fetchone()[0]
                    possession_team_id = _resolve_possession_team_id(
                        cur, organization_id,
                        event.get("possession_team_name"), game_id
                    )
                    cur.execute(
                        """
                        INSERT INTO plays (
                            game_name, series_number, play_number, quarter,
                            game_time, down, distance, hash, rpn, yards_gained,
                            result_reason, yardline, organization_id, game_id,
                            event_type, possession_team_id,
                            down_origin, distance_origin, yards_gained_origin
                        )
                        VALUES (%s, NULL, %s, %s, %s, %s, %s, NULL, %s, %s,
                                %s, NULL, %s, %s, %s, %s,
                                CASE WHEN %s THEN 'unset' ELSE 'source' END,
                                CASE WHEN %s THEN 'unset' ELSE 'source' END,
                                CASE WHEN %s THEN 'unset' ELSE 'source' END)
                        RETURNING id
                        """,
                        (
                            game_name, next_play_number, values["quarter"],
                            values["game_time"], values["down"], values["distance"],
                            values["rpn"], values["yards_gained"],
                            values["result_reason"], organization_id, game_id,
                            values["event_type"], possession_team_id,
                            values["down"] is None, values["distance"] is None, values["yards_gained"] is None,
                        ),
                    )
                    play_id = cur.fetchone()[0]
                else:
                    play_id = existing_play_id
                    values = _event_to_play_values(event, game_name)
                    cur.execute(
                        """
                        SELECT quarter, game_time, down, distance, rpn,
                               yards_gained, result_reason, event_type,
                               possession_team_id, down_origin, distance_origin,
                               yards_gained_origin
                        FROM plays
                        WHERE id = %s AND organization_id = %s AND game_id = %s
                        FOR UPDATE
                        """,
                        (play_id, organization_id, game_id),
                    )
                    existing = cur.fetchone()
                    if existing is None:
                        raise ValueError("The matched play no longer exists.")
                    existing_values = existing[:9]
                    existing_origins = existing[9:12]
                    fields = [
                        "quarter", "game_time", "down", "distance", "rpn",
                        "yards_gained", "result_reason", "event_type",
                    ]
                    merged = list(existing_values)
                    proposed_values = [
                        values["quarter"], values["game_time"], values["down"],
                        values["distance"], values["rpn"], values["yards_gained"],
                        values["result_reason"], values["event_type"],
                    ]
                    for index, proposed_value in enumerate(proposed_values):
                        if proposed_value is None:
                            continue
                        current_value = existing_values[index]
                        auto_owned = (
                            (index == 2 and existing_origins[0] == "auto")
                            or (index == 3 and existing_origins[1] == "auto")
                            or (index == 5 and existing_origins[2] == "auto")
                        )
                        manual_owned = (
                            (index == 2 and existing_origins[0] == "manual")
                            or (index == 3 and existing_origins[1] == "manual")
                            or (index == 5 and existing_origins[2] == "manual")
                        )
                        if (
                            overwrite_existing
                            or (
                                not manual_owned
                                and (current_value in (None, "") or auto_owned)
                            )
                        ):
                            merged[index] = proposed_value
                    possession_team_id = _resolve_possession_team_id(
                        cur, organization_id, event.get("possession_team_name"), game_id
                    )
                    if possession_team_id is not None and (
                        overwrite_existing or existing_values[8] is None
                    ):
                        merged[8] = possession_team_id
                    cur.execute(
                        """
                        UPDATE plays
                        SET quarter = %s, game_time = %s, down = %s,
                            distance = %s, rpn = %s, yards_gained = %s,
                            result_reason = %s, event_type = %s,
                            possession_team_id = %s,
                            down_origin = CASE WHEN %s THEN 'source' ELSE down_origin END,
                            distance_origin = CASE WHEN %s THEN 'source' ELSE distance_origin END,
                            yards_gained_origin = CASE WHEN %s THEN 'source' ELSE yards_gained_origin END
                        WHERE id = %s AND organization_id = %s AND game_id = %s
                        """,
                        tuple(merged[:9]) + (
                            values["down"] is not None and (
                                overwrite_existing
                                or (existing_origins[0] != "manual" and (
                                    existing_values[2] in (None, "") or existing_origins[0] == "auto"
                                ))
                            ),
                            values["distance"] is not None and (
                                overwrite_existing
                                or (existing_origins[1] != "manual" and (
                                    existing_values[3] in (None, "") or existing_origins[1] == "auto"
                                ))
                            ),
                            values["yards_gained"] is not None and (
                                overwrite_existing
                                or (existing_origins[2] != "manual" and (
                                    existing_values[5] in (None, "") or existing_origins[2] == "auto"
                                ))
                            ),
                            play_id, organization_id, game_id,
                        ),
                    )

                cur.execute(
                    """
                    UPDATE play_import_reconciliations
                    SET decision_status = %s,
                        reviewer_user_id = %s,
                        reviewed_at = CURRENT_TIMESTAMP,
                        proposed_payload = %s::jsonb
                    WHERE id = %s AND organization_id = %s
                    """,
                    (
                        "corrected" if decision == "corrected" else "accepted",
                        reviewer_user_id,
                        json.dumps(event, default=str),
                        reconciliation_id, organization_id,
                    ),
                )
                if current_decision == "pending":
                    _append_reconciliation_review_history(
                        cur, organization_id, batch_id, reconciliation_id,
                        source_record_id, existing_play_id,
                        "corrected" if decision == "corrected" else "accepted",
                        reviewer_user_id, proposed_payload,
                        {
                            "proposed_action": proposed_action,
                            "record_status": (
                                "ignored" if proposed_action in {"ignore", "unmatched"}
                                else decision
                            ),
                            "event": event,
                        },
                    )
                if source_record_id is not None:
                    cur.execute(
                        """
                        UPDATE play_import_source_records
                        SET record_status = %s,
                            matched_play_id = %s
                        WHERE id = %s AND organization_id = %s
                        """,
                        (
                            "ignored" if proposed_action == "ignore" else "matched",
                            play_id,
                            source_record_id, organization_id,
                        ),
                    )
                    if play_id is not None and proposed_action != "ignore":
                        cur.execute(
                            """
                            INSERT INTO play_import_record_play_links (
                                organization_id, source_record_id, play_id,
                                relationship_type
                            )
                            VALUES (%s, %s, %s, %s)
                            ON CONFLICT (source_record_id, play_id) DO NOTHING
                            """,
                            (
                                organization_id, source_record_id, play_id,
                                "split" if proposed_action == "split" else "matched",
                            ),
                        )
                        if decision == "corrected":
                            corrected_candidates = _participant_candidates(
                                event.get("description", ""),
                                _load_game_participants(
                                    cur, organization_id, game_id
                                ),
                            )
                            cur.execute(
                                """
                                DELETE FROM play_import_participant_candidates
                                WHERE organization_id = %s
                                  AND source_record_id = %s
                                """,
                                (organization_id, source_record_id),
                            )
                            for candidate in corrected_candidates:
                                cur.execute(
                                    """
                                    INSERT INTO play_import_participant_candidates (
                                        organization_id, game_id, source_record_id,
                                        play_id, source_jersey_number,
                                        source_player_name, role_guess, side_of_ball,
                                        match_status, confidence,
                                        game_player_participation_id, player_id,
                                        team_id, notes
                                    )
                                    VALUES (
                                        %s, %s, %s, %s, %s, %s, %s, %s,
                                        %s, %s, %s, %s, %s, %s
                                    )
                                    """,
                                    (
                                        organization_id, game_id, source_record_id,
                                        play_id,
                                        candidate.get("source_jersey_number"),
                                        candidate.get("source_player_name"),
                                        candidate.get("role_guess"),
                                        candidate.get("side_of_ball"),
                                        candidate.get("match_status"),
                                        candidate.get("confidence"),
                                        candidate.get("game_player_participation_id"),
                                        candidate.get("player_id"),
                                        candidate.get("team_id"),
                                        candidate.get("notes"),
                                    ),
                                )
                            if not apply_participants:
                                cur.execute(
                                    """
                                    DELETE FROM player_stat_credits
                                    WHERE organization_id = %s AND game_id = %s
                                      AND play_id = %s
                                      AND data_origin = 'play_by_play_import'
                                    """,
                                    (organization_id, game_id, play_id),
                                )
                                cur.execute(
                                    """
                                    DELETE FROM play_participants
                                    WHERE organization_id = %s AND game_id = %s
                                      AND play_id = %s
                                      AND data_origin = 'play_by_play_import'
                                    """,
                                    (organization_id, game_id, play_id),
                                )
                        if apply_participants:
                            # Replace only prior PBP-derived assignments and
                            # credits for this play; coach-owned records survive.
                            cur.execute(
                                """
                                DELETE FROM player_stat_credits
                                WHERE organization_id = %s AND game_id = %s
                                  AND play_id = %s
                                  AND data_origin = 'play_by_play_import'
                                """,
                                (organization_id, game_id, play_id),
                            )
                            cur.execute(
                                """
                                DELETE FROM play_participants
                                WHERE organization_id = %s AND game_id = %s
                                  AND play_id = %s
                                  AND data_origin = 'play_by_play_import'
                                """,
                                (organization_id, game_id, play_id),
                            )
                            cur.execute(
                                """
                                UPDATE play_import_participant_candidates
                                SET play_id = %s
                                WHERE organization_id = %s
                                  AND source_record_id = %s
                                  AND play_id IS NULL
                                  AND match_status IN ('matched', 'confirmed')
                                """,
                                (play_id, organization_id, source_record_id),
                            )
                            cur.execute(
                                """
                                SELECT game_player_participation_id, role_guess,
                                       side_of_ball, participant_yards, action_type, notes
                                FROM play_import_participant_candidates
                                WHERE organization_id = %s
                                  AND source_record_id = %s
                                  AND match_status IN ('matched', 'confirmed')
                                  AND game_player_participation_id IS NOT NULL
                                  AND role_guess IS NOT NULL
                                ORDER BY id
                                """,
                                (organization_id, source_record_id),
                            )
                            seed_global_stat_catalog(connection)
                            for (
                                participation_id, role_guess, side,
                                participant_yards, action_type, candidate_notes,
                            ) in cur.fetchall():
                                save_play_participant(
                                    cur,
                                    organization_id,
                                    game_id,
                                    play_id,
                                    participation_id,
                                    role_guess,
                                    side_of_ball=side,
                                    notes=candidate_notes or "Imported from reviewed play-by-play source.",
                                    data_origin="play_by_play_import",
                                )
                                cur.execute(
                                    """
                                    UPDATE game_player_participation
                                    SET participation_status = 'played',
                                        updated_at = CURRENT_TIMESTAMP
                                    WHERE organization_id = %s AND game_id = %s AND id = %s
                                    """,
                                    (organization_id, game_id, participation_id),
                                )
                                if "role inferred from trailing parenthetical defender group" in (candidate_notes or "").casefold():
                                    # Keep the inferred defender/action visible and
                                    # reviewable, but do not award a tackle credit
                                    # until the role is explicitly confirmed.
                                    continue
                                participant_event = dict(event)
                                participant_event["participant_action_type"] = action_type
                                if participant_yards is not None:
                                    participant_event["yards_gained"] = participant_yards
                                _persist_participant_stat_credits(
                                    cur,
                                    organization_id,
                                    game_id,
                                    play_id,
                                    participation_id,
                                    source_record_id,
                                    participant_event,
                                    role_guess,
                                    reviewer_user_id,
                                    side_of_ball=side,
                                )
                if play_id is not None and source_record_id is not None:
                    _persist_play_action_sequence(
                        cur,
                        organization_id,
                        game_id,
                        play_id,
                        source_record_id,
                        event,
                    )
                cur.execute(
                    """
                    UPDATE play_import_batches b
                    SET import_status = CASE
                        WHEN EXISTS (
                            SELECT 1
                            FROM play_import_reconciliations r
                            WHERE r.import_batch_id = b.id
                              AND r.organization_id = b.organization_id
                              AND r.decision_status = 'pending'
                        ) OR EXISTS (
                            SELECT 1 FROM play_import_stat_observations o
                            WHERE o.import_batch_id = b.id
                              AND o.organization_id = b.organization_id
                              AND o.review_status = 'pending'
                        ) THEN 'reconciliation_required'
                        ELSE 'accepted'
                    END,
                    completed_at = CASE
                        WHEN NOT EXISTS (
                            SELECT 1
                            FROM play_import_reconciliations r
                            WHERE r.import_batch_id = b.id
                              AND r.organization_id = b.organization_id
                              AND r.decision_status = 'pending'
                        ) AND NOT EXISTS (
                            SELECT 1 FROM play_import_stat_observations o
                            WHERE o.import_batch_id = b.id
                              AND o.organization_id = b.organization_id
                              AND o.review_status = 'pending'
                        ) THEN CURRENT_TIMESTAMP
                        ELSE NULL
                    END
                    WHERE b.id = %s AND b.organization_id = %s
                    """,
                    (batch_id, organization_id),
                )
                cur.execute(
                    """
                    SELECT import_status
                    FROM play_import_batches
                    WHERE id = %s AND organization_id = %s
                    """,
                    (batch_id, organization_id),
                )
                batch_status = cur.fetchone()[0]
                if batch_status == "accepted":
                    _recalculate_team_game_stats(
                        connection,
                        cur,
                        organization_id,
                        game_id,
                        reviewer_user_id,
                        batch_id,
                    )
                _mark_source_document_preserved_if_batch_reviewed(
                    cur, organization_id, batch_id
                )
                return play_id

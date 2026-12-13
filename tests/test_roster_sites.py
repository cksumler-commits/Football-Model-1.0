"""Live integration baseline for the production college-football roster extractor."""
from __future__ import annotations

import json
import os
import re
import sys
import time
import traceback
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for import_path in (ROOT, SRC):
    if str(import_path) not in sys.path:
        sys.path.insert(0, str(import_path))

from bs4 import BeautifulSoup
from src.roster_extractor import (
    RosterEngine, PLAYER_FIELDS, clean_text, TableExtractor,
    split_roster_name_and_number, is_plausible_player_name,
    normalize_class_year, normalize_position, initialize_extracted_player,
    store_source_field, CardExtractor, PatternExtractor, source_field_type,
)


TEST_URLS = [
    ("Clemson list", "https://clemsontigers.com/sports/football/roster?view=list"),
    ("Clemson table", "https://clemsontigers.com/sports/football/roster?view=table"),
    ("Clemson card", "https://clemsontigers.com/sports/football/roster?view=card"),
    ("Penn State card", "https://gopsusports.com/sports/football/roster?view=card"),
    ("UCLA list", "https://uclabruins.com/sports/football/roster?view=list"),
    ("Texas A&M table", "https://12thman.com/sports/football/roster?view=table"),
    ("LSU list", "https://lsusports.net/sports/fb/roster?view=list"),
    ("Florida A&M 2025 view 2", "https://famuathletics.com/sports/football/roster/2025?view=2"),
    ("Florida A&M 2025 view 1", "https://famuathletics.com/sports/football/roster/2025?view=1"),
    ("Baylor default", "https://baylorbears.com/sports/football/roster"),
    ("James Madison default", "https://jmusports.com/sports/football/roster"),
    ("App State view 2", "https://appstatesports.com/sports/football/roster?view=2"),
    ("App State view 3", "https://appstatesports.com/sports/football/roster?view=3"),
    ("SMU default", "https://smumustangs.com/sports/football/roster"),
    ("Louisiana Tech default", "https://latechsports.com/sports/football/roster"),
    ("Nebraska table", "https://huskers.com/sports/football/roster?view=table"),
    ("Nebraska list", "https://huskers.com/sports/football/roster?view=list"),
    ("Nebraska card", "https://huskers.com/sports/football/roster?view=card"),
    ("Marauders 2026 view 2", "https://maraudersports.com/sports/football/roster/2026?view=2"),
    ("Notre Dame list", "https://fightingirish.com/sports/football/roster?view=list"),
    ("Notre Dame card", "https://fightingirish.com/sports/football/roster?view=card"),
    ("Notre Dame table", "https://fightingirish.com/sports/football/roster?view=table"),
]


def normalized(value: object) -> str:
    return re.sub(r"\s+", " ", clean_text(value)).casefold()


def profile_key(player: dict) -> str:
    raw_fields = player.get("raw_fields") or {}
    value = clean_text(player.get("profile_url") or raw_fields.get("Profile URL"))
    if not value:
        return ""
    parsed = urlparse(value)
    return (parsed.netloc.casefold() + parsed.path.rstrip("/").casefold()) if parsed.netloc else value.split("#", 1)[0].rstrip("/").casefold()


def source_advertised_missing_fields(player: dict) -> set[str]:
    """Only call a field an extraction miss when its source cell had a value."""
    headers = player.get("source_headers") or []
    values = player.get("raw_source_row") or []
    populated_source_fields = {
        field
        for header, value in zip(headers, values)
        if clean_text(value) and (field := source_field_type(header))
    }
    audited_fields = ("jersey_number", "position", "class_year", "height", "weight")
    return {
        field for field in audited_fields
        if field in populated_source_fields and not clean_text(player.get(field))
    }


def duplicate_groups(players: list[dict], key_function):
    grouped = defaultdict(list)
    for player in players:
        key = key_function(player)
        if key:
            grouped[key].append(player)
    return {key: records for key, records in grouped.items() if len(records) > 1}


def summarize_site(label: str, url: str) -> dict:
    started = time.perf_counter()
    result = {
        "label": label, "url": url, "status": "ERROR", "seconds": 0,
        "player_count": 0, "duplicate_profile_groups": [],
        "duplicate_name_jersey_groups": [], "missing_fields": {},
        "methods": {}, "first_players": [], "incomplete_players": [], "quality_issues": [], "source_supported_missing": {}, "source_headers": [], "error": "",
    }
    try:
        # Exercise the same production entry point called by the application.
        players = RosterEngine.extract(url)
        result["status"] = "PASS" if players else "FAIL"
        result["player_count"] = len(players)

        profile_duplicates = duplicate_groups(players, profile_key)
        name_jersey_duplicates = duplicate_groups(
            players,
            lambda p: normalized(p.get("name")) + "|" + normalized(p.get("jersey_number"))
            if normalized(p.get("name")) else "",
        )
        result["duplicate_profile_groups"] = [
            {"profile": key, "count": len(records),
             "names": [clean_text(p.get("name")) for p in records[:6]]}
            for key, records in profile_duplicates.items()
        ]
        result["duplicate_name_jersey_groups"] = [
            {"name_jersey": key, "count": len(records)}
            for key, records in name_jersey_duplicates.items()
        ]
        result["missing_fields"] = {
            field: sum(not clean_text(player.get(field)) for player in players)
            for field in PLAYER_FIELDS if field not in {"first_name", "last_name"}
        }

        advertised_fields = set()
        for player in players:
            for header in player.get('source_headers') or []:
                mapped = source_field_type(header)
                if mapped:
                    advertised_fields.add(mapped)
        result['source_headers'] = sorted(advertised_fields)
        supported_missing = Counter()
        for player in players:
            for field in source_advertised_missing_fields(player):
                if field in advertised_fields:
                    supported_missing[field] += 1
        result['source_supported_missing'] = dict(supported_missing)
        result['incomplete_players'] = [
            {'source_row_index': p.get('source_row_index'), 'name': clean_text(p.get('name')),
             'jersey': clean_text(p.get('jersey_number')), 'position': clean_text(p.get('position')),
             'class': clean_text(p.get('class_year')), 'height': clean_text(p.get('height')),
             'weight': clean_text(p.get('weight')),
             'missing': [f for f in ('jersey_number', 'position', 'class_year', 'height', 'weight') if not clean_text(p.get(f))],
             'method': clean_text(p.get('extraction_method')), 'methods': p.get('extraction_methods') or [],
             'profile_url': clean_text(p.get('profile_url')), 'source_headers': p.get('source_headers') or [],
             'raw_source_row': p.get('raw_source_row') or [], 'raw_fields': p.get('raw_fields') or {}}
            for p in players
            if any(not clean_text(p.get(f)) for f in ('jersey_number', 'position', 'class_year', 'height', 'weight'))
        ]
        quality_issues = []
        if profile_duplicates:
            quality_issues.append(str(len(profile_duplicates)) + ' duplicate profile URL group(s)')
        bad_names = [clean_text(p.get('name')) for p in players if not is_plausible_player_name(p.get('name', ''))]
        if bad_names:
            quality_issues.append(str(len(bad_names)) + ' invalid/non-player name(s)')
        if supported_missing:
            quality_issues.append('source-advertised fields missing: ' + ', '.join(f'{k}={v}' for k, v in sorted(supported_missing.items())))
        result['quality_issues'] = quality_issues
        result['status'] = 'PASS' if players and not quality_issues else 'FAIL'

        methods = Counter()
        for player in players:
            values = player.get("extraction_methods") or [player.get("extraction_method") or "Unknown"]
            for method in values:
                methods[method] += 1
        result["methods"] = dict(methods)

        result["first_players"] = [
            {
                "name": clean_text(p.get("name")),
                "jersey": clean_text(p.get("jersey_number")),
                "position": clean_text(p.get("position")),
                "class": clean_text(p.get("class_year")),
                "height": clean_text(p.get("height")),
                "weight": clean_text(p.get("weight")),
                "method": clean_text(p.get("extraction_method")),
                "profile_url": clean_text(p.get("profile_url")),
                "source_headers": p.get("source_headers") or [],
                "raw_source_row": p.get("raw_source_row") or [],
            }
            for p in players[:10]
        ]
        name_counts = Counter(normalized(p.get("name")) for p in players if normalized(p.get("name")))
        result["repeated_names"] = {name: count for name, count in name_counts.items() if count > 1}

    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc(limit=8)

    result["seconds"] = round(time.perf_counter() - started, 2)
    return result


def markdown_report(results: list[dict]) -> str:
    lines = [
        "## Live roster extractor integration test",
        "",
        "This invokes the production RosterEngine.extract(url) entry point.",
        "PASS means the engine returned records; it does not certify accuracy.",
        "Duplicate and missing-field diagnostics must be reviewed.",
        "",
        "| Site | Result | Records | Duplicate profile groups | Name/jersey collisions | Seconds |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for item in results:
        lines.append(
            f"| {item['label']} | {item['status']} | {item['player_count']} "
            f"| {len(item['duplicate_profile_groups'])} "
            f"| {len(item['duplicate_name_jersey_groups'])} | {item['seconds']} |"
        )

    for item in results:
        lines.extend(["", f"### {item['label']}", "", f"URL: {item['url']}", ""])
        if item["error"]:
            lines.extend([f"Error: {item['error']}", ""])
            continue
        lines.extend([
            "**First extracted records**", "",
            "| Name | # | Pos | Class | Height | Weight | Method |",
            "|---|---:|---|---|---|---:|---|",
        ])
        for player in item["first_players"]:
            values = [player["name"], player["jersey"], player["position"],
                      player["class"], player["height"], player["weight"], player["method"]]
            lines.append("| " + " | ".join(v.replace("|", "/") for v in values) + " |")
        lines.extend(["", "**Missing-field counts**", "", "| Field | Missing |", "|---|---:|"])
        for field, count in item["missing_fields"].items():
            lines.append(f"| {field} | {count} |")
        lines.extend(["", f"Extraction method observations: {json.dumps(item['methods'], sort_keys=True)}", ""])
        if item["duplicate_profile_groups"]:
            lines.extend(["**Duplicate profile URLs (definite duplicate warning)**", ""])
            for group in item["duplicate_profile_groups"]:
                lines.append(f"- {group['count']} records: {group['profile']} — {', '.join(group['names'])}")
        if item["duplicate_name_jersey_groups"]:
            lines.extend(["", "**Repeated name + jersey combinations**", ""])
            for group in item["duplicate_name_jersey_groups"]:
                lines.append(f"- {group['name_jersey']} appears {group['count']} times")
        if item.get("repeated_names"):
            lines.extend(["", f"Repeated names (review; may be legitimate): {json.dumps(item['repeated_names'], sort_keys=True)}"])

    failed = [item for item in results if item["status"] != "PASS"]
    lines.extend([
        "", f"**Execution result:** {len(results) - len(failed)}/{len(results)} sites returned records.",
        "", "This is a live-site baseline, not an accuracy certification. Website markup,",
        "access controls, and network responses can change between runs.",
    ])
    return "\n".join(lines)



def run_merge_regression_tests() -> None:
    """Deterministic checks for roster completeness and identity resolution."""

    def player(name: str, number: str = "", profile: str = "", **fields) -> dict:
        record = {
            "name": name,
            "jersey_number": number,
            "profile_url": profile,
            "raw_fields": {},
            "custom_fields": {},
            "source_conflicts": {},
            "extraction_methods": [],
            "source_candidates": [],
        }
        record.update(fields)
        return record

    def candidate(method: str, players: list[dict], index: int) -> dict:
        return {
            "method": method,
            "players": players,
            "candidate_id": f"unit:{index}:{method}",
            "page_index": 0,
        }

    # A secondary strategy must contribute players absent from the first
    # strategy, while overlapping players are consolidated.
    merged = RosterEngine.merge_candidates([
        candidate("HTML Table", [
            player("Alex Smith", "1", "https://school.test/alex"),
            player("Jordan Lee", "2", "https://school.test/jordan"),
        ], 1),
        candidate("Roster Cards", [
            player("Alex Smith", "1", "https://school.test/alex", height="6'1\""),
            player("Jordan Lee", "2", "https://school.test/jordan"),
            player("Taylor Brown", "3", "https://school.test/taylor"),
        ], 2),
    ])
    assert len(merged) == 3, f"Secondary candidate player was lost: {len(merged)}"
    alex = next(p for p in merged if p["name"] == "Alex Smith")
    assert alex.get("height") == "6'1\"", "Matching observation did not enrich missing fields"
    assert len(alex.get("extraction_methods", [])) == 2, "Overlapping observations were not consolidated"

    # Identical names with different jersey numbers are distinct athletes.
    same_name = RosterEngine.merge_candidates([
        candidate("HTML Table", [
            player("Chris Johnson", "4", "https://school.test/chris-4"),
            player("Chris Johnson", "7", "https://school.test/chris-7"),
        ], 3),
    ])
    assert len(same_name) == 2, "Same-name players with different numbers were merged"

    # Name-only matching is safe when the name is unique and one source
    # omitted the jersey number.
    enriched = RosterEngine.merge_candidates([
        candidate("HTML Table", [player("Morgan Davis")], 4),
        candidate("Roster Cards", [player("Morgan Davis", "9")], 5),
    ])
    assert len(enriched) == 1, "Unique name with a missing jersey number was duplicated"
    assert enriched[0]["jersey_number"] == "9", "Missing jersey number was not enriched"

    # Jersey numbers accidentally included in the displayed name must be
    # split out, and table headings must never become player records.
    assert split_roster_name_and_number("0 Nicholas Dimitris") == ("Nicholas Dimitris", "0")
    assert split_roster_name_and_number("#17 John Smith") == ("John Smith", "17")
    assert is_plausible_player_name("Nicholas Dimitris")
    assert not is_plausible_player_name("Name")
    assert not is_plausible_player_name("0 Nicholas Dimitris")

    sample_table = BeautifulSoup("""
        <table>
          <tr><th>Name</th><th>Number</th><th>Position</th></tr>
          <tr><td><a href="/roster/nicholas-dimitris">0 Nicholas Dimitris</a></td><td>0</td><td>DL</td></tr>
        </table>
    """, "html.parser")
    table_candidates = TableExtractor.extract_candidates(sample_table)
    assert len(table_candidates) == 1, "Valid synthetic roster table was not detected"
    table_players = table_candidates[0]["players"]
    assert len(table_players) == 1, "Table header was incorrectly emitted as a player"
    assert table_players[0]["name"] == "Nicholas Dimitris", "Jersey prefix leaked into player name"
    assert table_players[0]["jersey_number"] == "0", "Zero jersey number was not preserved"

    assert normalize_class_year("R-Sr. Watts, Calif. UNLV") == "Redshirt Senior"
    assert normalize_position("DEFENSIVE LINEMAN DL 6'5\" 305 LBS") == "DL"
    combined_position = initialize_extracted_player("Sample Player")
    store_source_field(combined_position, "Position", "DEFENSIVE LINEMAN DL 6'5\" 305 LBS")
    assert combined_position["position"] == "DL"
    assert combined_position["height"] == "6'5\""
    assert combined_position["weight"] == "305"

    # Card extraction must use the same normalization path as table extraction.
    sample_card = BeautifulSoup("""
        <div class="roster-player">
          <h3 class="player-name">Sample Player</h3>
          <span class="jersey-number">12</span>
          <span class="position">DL 6'5" 305 lbs</span>
          <span class="class-year">R-Sr. Hometown Previous School</span>
        </div>
    """, "html.parser")
    card_players = CardExtractor.extract(sample_card)
    assert len(card_players) == 1, "Synthetic roster card was not extracted"
    assert card_players[0]["class_year"] == "Redshirt Senior", (
        "Card class metadata leaked into canonical class_year"
    )
    assert card_players[0]["position"] == "DL", (
        "Card position/measurement text was not normalized"
    )
    assert card_players[0]["height"] == '6\'5"', (
        "Card embedded height was not extracted"
    )
    assert card_players[0]["weight"] == "305", (
        "Card embedded weight was not extracted"
    )
    assert card_players[0]["raw_fields"].get("Class Metadata Remainder") == (
        "Hometown Previous School"
    )
    assert not is_plausible_player_name("Football Roster"), (
        "Generic page heading was accepted as a player name"
    )

    for navigation_label in ("Bio", "Full Bio", "View Full Bio", "View Profile"):
        assert not PatternExtractor.is_likely_name(navigation_label), (
            f"Navigation label was accepted as a player name: {navigation_label}"
        )
        assert not is_plausible_player_name(navigation_label), (
            f"Navigation label passed final player-name validation: {navigation_label}"
        )

    # A CTA link inside a real athlete card must not become a second athlete.
    sample_cta_page = BeautifulSoup("""
        <div class="roster-card">
          <a href="/sports/football/roster/sample-player">Sample Player</a>
          <span>QB 6'2\" 210 lbs Junior #12</span>
          <a href="/sports/football/roster/sample-player">Full Bio</a>
        </div>
    """, "html.parser")
    cta_players = PatternExtractor.extract(sample_cta_page)
    assert [p["name"] for p in cta_players] == ["Sample Player"], (
        "Full Bio navigation link was incorrectly extracted as a player"
    )

    # An advertised column with an empty source cell is not an extraction miss.
    blank_source_number = {
        "source_headers": ["Full Name", "#", "Pos."],
        "raw_source_row": ["Alex Smith", "", "QB"],
        "jersey_number": "",
        "position": "QB",
    }
    assert source_advertised_missing_fields(blank_source_number) == set(), (
        "An intentionally blank source cell was misreported as lost extraction"
    )
    populated_source_number = {
        "source_headers": ["Full Name", "#", "Pos."],
        "raw_source_row": ["Alex Smith", "12", "QB"],
        "jersey_number": "",
        "position": "QB",
    }
    assert source_advertised_missing_fields(populated_source_number) == {"jersey_number"}, (
        "A populated source jersey number missing from the canonical field was not detected"
    )

    # An ambiguous name-only observation must not be assigned to either
    # of two athletes who share a name but have different jersey numbers.
    ambiguous = RosterEngine.merge_candidates([
        candidate("HTML Table", [
            player("Jamie Williams", "10"),
            player("Jamie Williams", "20"),
        ], 6),
        candidate("Roster Cards", [player("Jamie Williams")], 7),
    ])
    assert len(ambiguous) == 3, "Ambiguous name-only observation was merged into a specific athlete"



def main() -> int:
    print("Running deterministic roster-merge regression checks.", flush=True)
    run_merge_regression_tests()
    print("Roster-merge regression checks passed.", flush=True)
    print("Running production roster extraction against all 22 configured live URLs.", flush=True)
    print("The run continues after individual site failures.", flush=True)
    results = []
    for index, (label, url) in enumerate(TEST_URLS, start=1):
        print(f"\n[{index}/{len(TEST_URLS)}] {label}: {url}", flush=True)
        result = summarize_site(label, url)
        results.append(result)
        print(json.dumps(result, indent=2, ensure_ascii=False), flush=True)

    report = markdown_report(results)
    print("\n" + report, flush=True)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary_file:
            summary_file.write(report + "\n")

    failures = [item for item in results if item["status"] != "PASS"]
    print(f"\nCompleted: {len(results) - len(failures)}/{len(results)} sites returned records.", flush=True)
    # Initially fail only when a site yields no records at all. The detailed
    # quality evidence becomes the basis for strict accuracy assertions next.
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

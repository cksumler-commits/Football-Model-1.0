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
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.roster_extractor import RosterEngine, PLAYER_FIELDS, clean_text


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
        "methods": {}, "first_players": [], "error": "",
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


def main() -> int:
    print("Running production roster extraction against all configured live sites.", flush=True)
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

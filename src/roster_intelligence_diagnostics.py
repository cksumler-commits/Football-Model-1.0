
"""
Football Model - Roster Intelligence Diagnostics

Read-only project inspection.
Does NOT modify source files or databases.
Does NOT print player records, passwords, or database credentials.

Run from the project root:
    python src/roster_intelligence_diagnostics.py
"""

import ast
import json
import platform
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = PROJECT_ROOT / "src"

SOURCE_FILES = [
    "roster_extractor.py",
    "roster_import_parser.py",
    "roster_import_mapping.py",
    "roster_field_mapping.py",
    "roster_membership_management.py",
    "roster_management.py",
    "pdf_document_engine.py",
    "pdf_structure_analyzer.py",
    "roster_pdf_reconstruction.py",
    "roster_pdf_reconstruction_pipeline.py",
    "roster_pdf_diagnostics.py",
    "website_diagnostics.py",
]

TEST_FILES = [
    "test_roster_sites.py",
    "test_roster_pdf.py",
    "test_roster_mapping.py",
]

IMPORTANT_CONSTANTS = (
    "PLAYER_FIELDS",
    "DISPLAY_FIELDS",
    "STANDARD_FIELDS",
    "HEADER_ALIASES",
    "FIELD_KEYWORDS",
    "EXTRA_ALIASES",
    "IGNORE_FIELD",
    "CUSTOM_FIELD",
    "CORE_FIELDS",
    "POSITION",
    "HEIGHT",
    "WEIGHT",
    "CLASS",
    "EXPERIENCE",
)

MAX_REPORT_CHARACTERS = 35000


class Report:
    def __init__(self):
        self.lines = []
        self.size = 0
        self.truncated = False

    def add(self, value=""):
        if self.truncated:
            return

        value = str(value)

        if self.size + len(value) > MAX_REPORT_CHARACTERS:
            self.lines.append(
                "\n[REPORT LIMIT REACHED. "
                "Some diagnostic details were omitted.]"
            )
            self.truncated = True
            return

        self.lines.append(value)
        self.size += len(value) + 1

    def section(self, title):
        self.add()
        self.add("=" * 78)
        self.add(title)
        self.add("=" * 78)

    def output(self):
        return "\n".join(self.lines)


def run_git(args):
    try:
        result = subprocess.run(
            ["git"] + args,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result.stdout.strip() or result.stderr.strip() or "No output"
    except Exception as error:
        return f"Unavailable: {type(error).__name__}"


def get_assignment_name(node):
    targets = getattr(node, "targets", [])
    if isinstance(node, ast.AnnAssign):
        targets = [node.target]

    for target in targets:
        if isinstance(target, ast.Name):
            return target.id

    return None


def inspect_source_file(report, relative_path):
    path = SOURCE_ROOT / relative_path

    report.add()
    report.add(f"FILE: src/{relative_path}")

    if not path.exists():
        report.add("STATUS: Not present on this branch")
        return

    report.add(f"SIZE: {path.stat().st_size:,} bytes")

    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except Exception as error:
        report.add(
            f"PARSE ERROR: {type(error).__name__}: {error}"
        )
        return

    classes = []
    functions = []
    important_values = []

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [
                child.name
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            classes.append((node.name, methods))

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(node.name)

        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            name = get_assignment_name(node)

            if not name:
                continue

            if name in IMPORTANT_CONSTANTS or any(
                word in name.lower()
                for word in (
                    "alias",
                    "keyword",
                    "pattern",
                    "mapping",
                    "field_type",
                    "field_options",
                )
            ):
                value_node = (
                    node.value
                    if isinstance(node, ast.AnnAssign)
                    else node.value
                )

                try:
                    value = ast.literal_eval(value_node)
                    rendered = json.dumps(
                        value,
                        ensure_ascii=False,
                        default=str,
                    )

                    if len(rendered) > 1800:
                        rendered = rendered[:1800] + "... [shortened]"

                    important_values.append((name, rendered))
                except Exception:
                    important_values.append(
                        (name, "[Dynamic or non-literal definition]")
                    )

    report.add("CLASSES AND METHODS:")

    for class_name, methods in classes:
        report.add(f"  CLASS {class_name}")

        for method in methods:
            report.add(f"    - {method}")

    report.add("MODULE FUNCTIONS:")

    for function in functions:
        report.add(f"  - {function}")

    report.add("RECOGNITION-RELATED CONSTANTS:")

    for name, value in important_values:
        report.add(f"  {name}: {value}")


def inspect_database(report):
    report.section("LOCAL WEBSITE EXTRACTOR DATABASE")

    database_path = SOURCE_ROOT / "roster_extractor.db"

    report.add(f"Database exists: {database_path.exists()}")

    if not database_path.exists():
        return

    report.add(f"Database size: {database_path.stat().st_size:,} bytes")

    try:
        uri = "file:" + quote(str(database_path)) + "?mode=ro"

        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row

        tables = connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
            ORDER BY name
            """
        ).fetchall()

        report.add("TABLES:")

        for table_row in tables:
            table = table_row["name"]

            columns = connection.execute(
                f'PRAGMA table_info("{table}")'
            ).fetchall()

            report.add(f"\n  TABLE: {table}")
            report.add(
                "  COLUMNS: "
                + ", ".join(column["name"] for column in columns)
            )

            count = connection.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0]

            report.add(f"  ROW COUNT: {count}")

        # Report source field names only.
        # Never print player names or field values.
        if any(row["name"] == "players" for row in tables):
            field_counts = Counter()

            rows = connection.execute(
                "SELECT raw_fields, custom_fields FROM players"
            )

            for row in rows:
                for column in ("raw_fields", "custom_fields"):
                    raw = row[column]

                    if not raw:
                        continue

                    try:
                        data = json.loads(raw)
                    except (TypeError, ValueError):
                        continue

                    if isinstance(data, dict):
                        for field_name in data:
                            field_counts[
                                f"{column}: {field_name}"
                            ] += 1

            report.add()
            report.add("MOST COMMON PRESERVED FIELD LABELS:")

            for name, count in field_counts.most_common(60):
                report.add(f"  {name}: {count} records")

        connection.close()

    except Exception as error:
        report.add(
            f"DATABASE INSPECTION ERROR: "
            f"{type(error).__name__}: {error}"
        )
        report.add("No database changes were attempted.")


def inspect_project(report):
    report.section("PROJECT ENVIRONMENT")

    report.add(f"Python: {sys.version}")
    report.add(f"Platform: {platform.platform()}")
    report.add(f"Project root: {PROJECT_ROOT}")

    report.add(f"Git branch: {run_git(['branch', '--show-current'])}")
    report.add(f"Git commit: {run_git(['rev-parse', '--short', 'HEAD'])}")

    report.add("Git status:")
    report.add(run_git(["status", "--short"]))


def inspect_files(report):
    report.section("SOURCE FILE INVENTORY")

    for relative_path in SOURCE_FILES:
        inspect_source_file(report, relative_path)

    report.section("TEST AND DIAGNOSTIC FILES")

    for filename in TEST_FILES:
        path = PROJECT_ROOT / "tests" / filename

        if not path.exists():
            path = SOURCE_ROOT / filename

        if path.exists():
            report.add(
                f"{path.relative_to(PROJECT_ROOT)} "
                f"({path.stat().st_size:,} bytes)"
            )
        else:
            report.add(f"{filename}: Not found")


def main():
    report = Report()

    report.add("FOOTBALL MODEL - ROSTER INTELLIGENCE DIAGNOSTIC")
    report.add("READ-ONLY INSPECTION")
    report.add("No source files or databases are modified.")

    inspect_project(report)
    inspect_files(report)
    inspect_database(report)

    print(report.output())

    print()
    print("=" * 78)
    print("END OF DIAGNOSTIC REPORT")
    print("=" * 78)


if __name__ == "__main__":
    main()

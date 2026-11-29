import json
import re
from collections import Counter
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QHeaderView,
    QScrollArea,
)

if __package__:
    from .roster_extractor import (
        HEADERS,
        TIMEOUT,
        CardExtractor,
        PatternExtractor,
        StructuredDataExtractor,
        TableExtractor,
        clean_text,
    )
else:
    from roster_extractor import (
        HEADERS,
        TIMEOUT,
        CardExtractor,
        PatternExtractor,
        StructuredDataExtractor,
        TableExtractor,
        clean_text,
    )


DEFAULT_TEST_URLS = [
    "https://clemsontigers.com/sports/football/roster?view=list",
    "https://clemsontigers.com/sports/football/roster?view=table",
    "https://clemsontigers.com/sports/football/roster?view=card",
    "https://gopsusports.com/sports/football/roster?view=card",
    "https://uclabruins.com/sports/football/roster?view=list",
    "https://12thman.com/sports/football/roster?view=table",
    "https://lsusports.net/sports/fb/roster?view=list",
    "https://famuathletics.com/sports/football/roster/2025?view=2",
    "https://famuathletics.com/sports/football/roster/2025?view=1",
    "https://baylorbears.com/sports/football/roster",
]


CARD_SELECTORS = list(CardExtractor.CARD_SELECTORS)


def _count_strategy_outputs(soup):
    records = []
    summaries = []
    errors = []

    strategies = [
        ("HTML Table", TableExtractor.extract_candidates),
        ("Roster Cards", CardExtractor.extract),
        ("Structured JSON-LD", StructuredDataExtractor.extract),
        ("Pattern-Based Roster", PatternExtractor.extract),
    ]

    for name, extractor in strategies:
        try:
            extracted = extractor(soup) or []

            if name == "HTML Table":
                count = sum(
                    len(candidate.get("players", []))
                    for candidate in extracted
                )
                details = [
                    {
                        "candidate": index + 1,
                        "players": len(candidate.get("players", [])),
                        "headers": candidate.get("headers", []),
                        "table_index": candidate.get("table_index"),
                        "score": candidate.get("score", 0),
                    }
                    for index, candidate in enumerate(extracted)
                ]
                for candidate_index, candidate in enumerate(extracted, 1):
                    for player in candidate.get("players", []):
                        records.append({
                            "strategy": name,
                            "candidate": candidate_index,
                            "player": player,
                        })
            else:
                count = len(extracted)
                details = []
                for player in extracted:
                    records.append({
                        "strategy": name,
                        "candidate": 1,
                        "player": player,
                    })

            summaries.append({
                "strategy": name,
                "count": count,
                "details": details,
                "error": "",
            })

        except Exception as error:
            message = f"{name}: {type(error).__name__}: {error}"
            errors.append(message)
            summaries.append({
                "strategy": name,
                "count": 0,
                "details": [],
                "error": message,
            })

    return records, summaries, errors

def _inspect_structure(soup):
    tables = []
    for index, table in enumerate(soup.find_all("table")):
        rows = table.find_all("tr")
        header = []
        for row in rows[:5]:
            cells = row.find_all(["th", "td"], recursive=False)
            values = [clean_text(cell.get_text(" ", strip=True)) for cell in cells]
            if values:
                header = values
                if row.find("th"):
                    break
        tables.append({
            "index": index,
            "rows": len(rows),
            "columns": len(header),
            "header_preview": header,
        })

    selector_counts = []
    for selector in CARD_SELECTORS:
        try:
            count = len(soup.select(selector))
        except Exception:
            count = 0
        if count:
            selector_counts.append((selector, count))

    json_ld_scripts = soup.find_all(
        "script",
        attrs={"type": re.compile(r"application/ld\+json", re.I)},
    )

    likely_name_links = []
    for anchor in soup.find_all("a", href=True):
        text = clean_text(anchor.get_text(" ", strip=True))
        if PatternExtractor.is_likely_name(text):
            likely_name_links.append({
                "name": text,
                "href": anchor.get("href", ""),
            })

    return {
        "tables": tables,
        "card_selectors": selector_counts,
        "json_ld_count": len(json_ld_scripts),
        "likely_name_links": likely_name_links,
        "definition_lists": len(soup.find_all("dl")),
        "data_label_elements": len(soup.select("[data-label]")),
        "page_text_length": len(soup.get_text(" ", strip=True)),
    }


def _analyze_html(html, page_url, source_name):
    soup = BeautifulSoup(html, "html.parser")
    title = clean_text(soup.title.get_text(" ", strip=True)) if soup.title else ""
    structure = _inspect_structure(soup)
    strategy_records, strategy_summaries, strategy_errors = _count_strategy_outputs(soup)

    for item in strategy_records:
        player = item["player"]
        profile_url = player.get("profile_url", "")
        if profile_url and not profile_url.startswith(("http://", "https://")):
            from urllib.parse import urljoin
            player["profile_url"] = urljoin(page_url, profile_url)

    return {
        "source": source_name,
        "url": page_url,
        "title": title,
        "structure": structure,
        "strategy_summaries": strategy_summaries,
        "strategy_records": strategy_records,
        "strategy_errors": strategy_errors,
        "page_text": soup.get_text("\n", strip=True)[:25000],
        "soup": soup,
    }


def inspect_website(url):
    url = clean_text(url)
    if not url:
        raise ValueError("A blank URL was supplied.")

    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    parsed = urlparse(url)
    if not parsed.netloc:
        raise ValueError(f"Invalid URL: {url}")

    diagnostics = {
        "requested_url": url,
        "request_error": "",
        "browser_error": "",
        "http_status": None,
        "content_type": "",
        "request_analysis": None,
        "browser_analysis": None,
        "screenshot": None,
        "browser_available": False,
    }

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=TIMEOUT,
        )
        diagnostics["http_status"] = response.status_code
        diagnostics["content_type"] = response.headers.get("Content-Type", "")
        response.raise_for_status()

        if "html" not in diagnostics["content_type"].lower():
            raise RuntimeError(
                f"Expected HTML but received {diagnostics['content_type'] or 'unknown content type'}."
            )

        diagnostics["request_analysis"] = _analyze_html(
            response.text,
            response.url,
            "Requests",
        )
    except Exception as error:
        diagnostics["request_error"] = f"{type(error).__name__}: {error}"

    try:
        from playwright.sync_api import sync_playwright

        diagnostics["browser_available"] = True
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(
                user_agent=HEADERS["User-Agent"],
                viewport={"width": 1440, "height": 1000},
                device_scale_factor=1,
            )
            page.set_default_navigation_timeout(45000)
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(1200)

            # Trigger common lazy-loaded roster sections without changing the page.
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(500)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(250)

            rendered_html = page.content()
            rendered_url = page.url
            try:
                screenshot = page.screenshot(full_page=True, animations="disabled")
            except Exception:
                screenshot = page.screenshot(full_page=False, animations="disabled")

            diagnostics["screenshot"] = screenshot
            diagnostics["browser_analysis"] = _analyze_html(
                rendered_html,
                rendered_url,
                "Playwright rendered page",
            )
            browser.close()
    except ImportError:
        diagnostics["browser_error"] = (
            "Playwright is not installed. Install it and its Chromium browser "
            "to inspect the rendered page and capture screenshots."
        )
    except Exception as error:
        diagnostics["browser_error"] = f"{type(error).__name__}: {error}"

    request_analysis = diagnostics["request_analysis"]
    browser_analysis = diagnostics["browser_analysis"]

    def total_players(analysis):
        if not analysis:
            return 0
        return sum(item["count"] for item in analysis["strategy_summaries"])

    # Use the browser-rendered DOM as the primary view when it exposes at least
    # as many strategy observations as the raw HTTP response.
    if browser_analysis and (
        not request_analysis
        or total_players(browser_analysis) >= total_players(request_analysis)
    ):
        primary = browser_analysis
    else:
        primary = request_analysis

    diagnostics["primary_analysis"] = primary

    if primary:
        records = primary["strategy_records"]
        names = [
            clean_text(item["player"].get("name", "")).casefold()
            for item in records
            if clean_text(item["player"].get("name", ""))
        ]
        duplicates = {
            name: count
            for name, count in Counter(names).items()
            if count > 1
        }
        diagnostics["duplicate_observations"] = duplicates

        all_players = [item["player"] for item in records]
        fields = [
            "name", "jersey_number", "position", "height", "weight",
            "class_year", "experience", "hometown", "high_school",
            "previous_school",
        ]
        diagnostics["missing_fields"] = {
            field: sum(not clean_text(player.get(field, "")) for player in all_players)
            for field in fields
        }
        diagnostics["primary_record_count"] = len(all_players)
    else:
        diagnostics["duplicate_observations"] = {}
        diagnostics["missing_fields"] = {}
        diagnostics["primary_record_count"] = 0

    return diagnostics


class WebsiteDiagnosticWorker(QThread):
    progress = Signal(int, int, str)
    result_ready = Signal(object)
    completed = Signal()
    failed = Signal(str)

    def __init__(self, urls):
        super().__init__()
        self.urls = list(urls)

    def run(self):
        try:
            total = len(self.urls)
            for index, url in enumerate(self.urls, start=1):
                self.progress.emit(index, total, url)
                try:
                    result = inspect_website(url)
                    self.result_ready.emit(result)
                except Exception as error:
                    self.result_ready.emit({
                        "requested_url": url,
                        "fatal_error": f"{type(error).__name__}: {error}",
                        "primary_analysis": None,
                        "request_analysis": None,
                        "browser_analysis": None,
                        "screenshot": None,
                        "primary_record_count": 0,
                        "duplicate_observations": {},
                        "missing_fields": {},
                    })
            self.completed.emit()
        except Exception as error:
            self.failed.emit(f"{type(error).__name__}: {error}")


class WebsiteDiagnosticsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Website Roster Diagnostics")
        self.resize(1500, 950)

        self.worker = None
        self.results = []
        self.current_result = None

        root = QVBoxLayout(self)

        intro = QLabel(
            "Inspect what the website returns, what the browser renders, "
            "what each extraction strategy detects, and which player fields "
            "are actually recovered. Screenshots remain in memory; this tool "
            "does not save files."
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        root.addWidget(QLabel("Roster URLs — one per line"))
        self.urls_edit = QTextEdit()
        self.urls_edit.setPlainText("\n".join(DEFAULT_TEST_URLS))
        self.urls_edit.setMaximumHeight(150)
        root.addWidget(self.urls_edit)

        controls = QHBoxLayout()
        self.inspect_button = QPushButton("Run Website Diagnosis")
        self.inspect_button.clicked.connect(self.start_inspection)
        self.clear_button = QPushButton("Clear Results")
        self.clear_button.clicked.connect(self.clear_results)
        controls.addWidget(self.inspect_button)
        controls.addWidget(self.clear_button)
        controls.addStretch()
        root.addLayout(controls)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        self.status = QLabel("Ready. The ten current test URLs are preloaded.")
        root.addWidget(self.status)

        self.result_selector = QComboBox()
        self.result_selector.currentIndexChanged.connect(self.show_selected_result)
        root.addWidget(self.result_selector)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self.summary_view = QTextEdit()
        self.summary_view.setReadOnly(True)
        self.tabs.addTab(self.summary_view, "Summary")

        self.structure_view = QTextEdit()
        self.structure_view.setReadOnly(True)
        self.tabs.addTab(self.structure_view, "Page Structure")

        self.players_table = QTableWidget()
        self.players_table.setColumnCount(8)
        self.players_table.setHorizontalHeaderLabels([
            "Strategy", "Name", "Jersey", "Position",
            "Class", "Height", "Weight", "Profile URL",
        ])
        self.players_table.setAlternatingRowColors(True)
        self.players_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.players_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.players_table.horizontalHeader().setStretchLastSection(True)
        self.tabs.addTab(self.players_table, "Detected Players")

        screenshot_page = QWidget()
        screenshot_layout = QVBoxLayout(screenshot_page)
        self.screenshot_label = QLabel(
            "A rendered screenshot will appear here when Playwright is available."
        )
        self.screenshot_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.screenshot_label.setMinimumSize(500, 350)
        self.screenshot_label.setScaledContents(False)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.screenshot_label)
        screenshot_layout.addWidget(scroll)
        self.tabs.addTab(screenshot_page, "Browser Screenshot")

        self.raw_view = QTextEdit()
        self.raw_view.setReadOnly(True)
        self.tabs.addTab(self.raw_view, "Visible Page Text")

        footer = QHBoxLayout()
        self.copy_button = QPushButton("Copy Diagnosis")
        self.copy_button.clicked.connect(self.copy_diagnosis)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        footer.addWidget(self.copy_button)
        footer.addStretch()
        footer.addWidget(self.close_button)
        root.addLayout(footer)

    def start_inspection(self):
        urls = [
            clean_text(line)
            for line in self.urls_edit.toPlainText().splitlines()
            if clean_text(line)
        ]
        if not urls:
            QMessageBox.warning(self, "No URLs", "Enter at least one roster URL.")
            return

        if self.worker and self.worker.isRunning():
            return

        self.results = []
        self.current_result = None
        self.result_selector.clear()
        self.clear_views()

        self.inspect_button.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, len(urls))
        self.progress.setValue(0)
        self.status.setText("Starting website diagnosis...")

        self.worker = WebsiteDiagnosticWorker(urls)
        self.worker.progress.connect(self.on_progress)
        self.worker.result_ready.connect(self.on_result_ready)
        self.worker.completed.connect(self.on_completed)
        self.worker.failed.connect(self.on_failed)
        self.worker.start()

    def on_progress(self, current, total, url):
        self.progress.setMaximum(total)
        self.progress.setValue(current)
        self.status.setText(f"Inspecting {current}/{total}: {url}")

    def on_result_ready(self, result):
        self.results.append(result)
        url = result.get("requested_url", "Unknown URL")
        self.result_selector.addItem(
            f"{len(self.results)}. {url}",
            len(self.results) - 1,
        )
        self.result_selector.setCurrentIndex(self.result_selector.count() - 1)

    def on_completed(self):
        self.inspect_button.setEnabled(True)
        self.progress.setVisible(False)
        successful = sum(bool(item.get("primary_analysis")) for item in self.results)
        total_players = sum(item.get("primary_record_count", 0) for item in self.results)
        self.status.setText(
            f"Diagnosis finished: {successful}/{len(self.results)} pages produced "
            f"at least one strategy observation; {total_players} total strategy "
            "observations (not deduplicated)."
        )

    def on_failed(self, error):
        self.inspect_button.setEnabled(True)
        self.progress.setVisible(False)
        self.status.setText("Diagnosis worker failed.")
        QMessageBox.critical(self, "Diagnosis Error", error)

    def clear_views(self):
        self.summary_view.clear()
        self.structure_view.clear()
        self.players_table.setRowCount(0)
        self.screenshot_label.clear()
        self.screenshot_label.setText("No screenshot loaded.")
        self.raw_view.clear()

    def clear_results(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.warning(
                self,
                "Diagnosis Running",
                "Wait for the current diagnosis to finish before clearing results.",
            )
            return
        self.results = []
        self.current_result = None
        self.result_selector.clear()
        self.clear_views()
        self.status.setText("Results cleared.")

    def show_selected_result(self, index):
        if index < 0 or index >= len(self.results):
            return

        result = self.results[index]
        self.current_result = result
        self.render_result(result)

    def render_result(self, result):
        self.clear_views()
        lines = [
            f"REQUESTED URL: {result.get('requested_url', '')}",
            f"HTTP STATUS: {result.get('http_status') or 'Unavailable'}",
            f"CONTENT TYPE: {result.get('content_type') or 'Unavailable'}",
            f"PLAYWRIGHT AVAILABLE: {'Yes' if result.get('browser_available') else 'No'}",
        ]

        if result.get("fatal_error"):
            lines.extend(["", "FATAL ERROR:", result["fatal_error"]])

        if result.get("request_error"):
            lines.extend(["", "REQUEST ERROR:", result["request_error"]])

        if result.get("browser_error"):
            lines.extend(["", "BROWSER ERROR:", result["browser_error"]])

        primary = result.get("primary_analysis")
        request_analysis = result.get("request_analysis")
        browser_analysis = result.get("browser_analysis")

        for label, analysis in (
            ("REQUESTS", request_analysis),
            ("BROWSER RENDERED", browser_analysis),
        ):
            lines.extend(["", f"--- {label} ---"])
            if not analysis:
                lines.append("No page analysis available.")
                continue
            lines.append(f"Title: {analysis.get('title') or '[No title]'}")
            lines.append(f"Final URL: {analysis.get('url')}")
            lines.append(f"Page text length: {analysis['structure']['page_text_length']}")
            for strategy in analysis["strategy_summaries"]:
                lines.append(
                    f"{strategy['strategy']}: {strategy['count']} observations"
                )
                for detail in strategy.get("details", []):
                    lines.append(
                        f"  Candidate {detail['candidate']}: "
                        f"{detail['players']} players; headers={detail['headers']}"
                    )
                if strategy.get("error"):
                    lines.append(f"  ERROR: {strategy['error']}")
            if analysis.get("strategy_errors"):
                lines.append("Strategy errors:")
                lines.extend(f"  {error}" for error in analysis["strategy_errors"])

        if primary:
            lines.extend([
                "",
                "--- PRIMARY DIAGNOSIS ---",
                f"Selected source: {primary['source']}",
                f"Total observations (before cross-strategy deduplication): "
                f"{result.get('primary_record_count', 0)}",
                f"Repeated-name observations: {len(result.get('duplicate_observations', {}))}",
                "",
                "MISSING CORE FIELD COUNTS:",
            ])
            for field, count in result.get("missing_fields", {}).items():
                lines.append(f"  {field}: {count}")
            if result.get("duplicate_observations"):
                lines.extend(["", "REPEATED NAMES ACROSS STRATEGY OUTPUTS:"])
                for name, count in sorted(result["duplicate_observations"].items()):
                    lines.append(f"  {name}: {count} observations")

        self.summary_view.setPlainText("\n".join(lines))

        if primary:
            structure = primary["structure"]
            structure_lines = [
                f"ANALYZED SOURCE: {primary['source']}",
                f"PAGE TITLE: {primary['title']}",
                f"FINAL URL: {primary['url']}",
                "",
                f"HTML TABLES: {len(structure['tables'])}",
            ]
            for table in structure["tables"]:
                structure_lines.append(
                    f"  Table {table['index']}: {table['rows']} rows, "
                    f"{table['columns']} detected header cells"
                )
                structure_lines.append(
                    f"    Header preview: {table['header_preview']}"
                )

            structure_lines.extend([
                "",
                "MATCHED ROSTER CARD SELECTORS:",
            ])
            if structure["card_selectors"]:
                for selector, count in structure["card_selectors"]:
                    structure_lines.append(f"  {selector}: {count}")
            else:
                structure_lines.append("  No configured card selectors matched.")

            structure_lines.extend([
                "",
                f"JSON-LD SCRIPT TAGS: {structure['json_ld_count']}",
                f"DEFINITION LISTS: {structure['definition_lists']}",
                f"DATA-LABEL ELEMENTS: {structure['data_label_elements']}",
                f"LIKELY PLAYER-NAME LINKS: {len(structure['likely_name_links'])}",
                "",
                "LIKELY PLAYER-NAME LINKS (first 100):",
            ])
            for item in structure["likely_name_links"][:100]:
                structure_lines.append(f"  {item['name']} -> {item['href']}")

            self.structure_view.setPlainText("\n".join(structure_lines))

            records = primary["strategy_records"]
            self.players_table.setRowCount(len(records))
            for row, item in enumerate(records):
                player = item["player"]
                values = [
                    item["strategy"],
                    player.get("name", ""),
                    player.get("jersey_number", ""),
                    player.get("position", ""),
                    player.get("class_year", ""),
                    player.get("height", ""),
                    player.get("weight", ""),
                    player.get("profile_url", ""),
                ]
                for column, value in enumerate(values):
                    cell = QTableWidgetItem(str(value or ""))
                    cell.setToolTip(
                        json.dumps(
                            {
                                "raw_fields": player.get("raw_fields", {}),
                                "custom_fields": player.get("custom_fields", {}),
                                "source_conflicts": player.get("source_conflicts", {}),
                                "warnings": player.get("warnings", []),
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    self.players_table.setItem(row, column, cell)

            self.players_table.resizeColumnsToContents()

            self.raw_view.setPlainText(primary.get("page_text", ""))

        screenshot = result.get("screenshot")
        if screenshot:
            pixmap = QPixmap()
            if pixmap.loadFromData(screenshot):
                scaled = pixmap.scaled(
                    1400,
                    1800,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.screenshot_label.setPixmap(scaled)
                self.screenshot_label.resize(scaled.size())
            else:
                self.screenshot_label.setText("Screenshot bytes could not be displayed.")
        elif result.get("browser_error"):
            self.screenshot_label.setText(
                "No rendered screenshot is available.\n\n"
                + result["browser_error"]
            )
        else:
            self.screenshot_label.setText("No screenshot was captured.")

    def copy_diagnosis(self):
        if not self.current_result:
            QMessageBox.information(
                self,
                "No Diagnosis Selected",
                "Run a diagnosis and select a website first.",
            )
            return

        QApplication.clipboard().setText(
            self.summary_view.toPlainText()
            + "\n\n"
            + self.structure_view.toPlainText()
            + "\n\n"
            + self.raw_view.toPlainText()[:12000]
        )
        self.status.setText("Diagnosis copied to clipboard.")

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            QMessageBox.warning(
                self,
                "Diagnosis Running",
                "Wait for the current diagnosis to finish before closing.",
            )
            event.ignore()
            return
        event.accept()

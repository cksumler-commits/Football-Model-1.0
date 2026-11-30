
import sys
import re
import json
import csv
import sqlite3
from wsgiref import headers
import requests

from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import (
    urlparse,
    urlunparse,
    parse_qs,
    urlencode,
    urljoin,
)

from roster_intelligence import (
    RosterIntelligence,
    ServiceIntelligenceProvider,
)


from bs4 import BeautifulSoup

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QTabWidget,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QMessageBox,
    QFileDialog,
    QComboBox,
    QHeaderView,
    QProgressBar,
)


# ============================================================
# CONFIGURATION
# ============================================================

APP_NAME = "Football Roster Extractor"
APP_VERSION = "1.0"

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "roster_extractor.db"

TIMEOUT = 25

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,"
        "application/xml;q=0.9,*/*;q=0.8"
    ),
}

PLAYER_FIELDS = [
    "name",
    "first_name",
    "last_name",
    "jersey_number",
    "position",
    "height",
    "weight",
    "class_year",
    "experience",
    "hometown",
    "high_school",
    "previous_school",
]

DISPLAY_FIELDS = [
    "name",
    "jersey_number",
    "position",
    "height",
    "weight",
    "class_year",
    "experience",
    "hometown",
    "high_school",
    "previous_school",
    "school",
    "season",
    "warnings",
    "source_url",
]

HEADER_ALIASES = {
    "name": {
        "name", "player", "playername",
        "athlete", "studentathlete", "fullname"
    },
    "jersey_number": {
        "number", "jerseynumber", "jersey",
        "no", "uniformnumber", "num"
    },
    "position": {
        "position", "pos"
    },
    "height": {
        "height", "ht"
    },
    "weight": {
        "weight", "wt"
    },
    "class_year": {
        "class", "year", "academicclass",
        "classyear", "eligibility", "academicyear"
    },
    "experience": {
        "experience", "eligibilityexperience",
        "seasonsplayed"
    },
    "hometown": {
        "hometown", "home", "hometownlocation",
        "citystate"
    },
    "high_school": {
        "highschool", "prep", "prepschool"
    },
    "previous_school": {
        "previousschool", "prevschool",
        "lastschool", "collegetransfer"
    },
}


# ============================================================
# GENERAL UTILITIES
# ============================================================

def clean_text(value):

    if value is None:
        return ""

    value = str(value)
    value = value.replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value)

    return value.strip()


def normalize_header(value):

    value = clean_text(value).lower()

    return re.sub(
        r"[^a-z0-9]",
        "",
        value
    )


def empty_player():

    return {
        field: ""
        for field in PLAYER_FIELDS
    }


def split_name(name):

    name = clean_text(name)

    parts = name.split()

    if len(parts) < 2:
        return name, ""

    return (
        " ".join(parts[:-1]),
        parts[-1]
    )



def normalize_position(position):

    position = clean_text(position).upper()

    aliases = {
        "QUARTERBACK": "QB",
        "QB": "QB",

        "RUNNING BACK": "RB",
        "HALFBACK": "RB",
        "TAILBACK": "RB",
        "RB": "RB",
        "HB": "RB",
        "TB": "RB",

        "FULLBACK": "FB",
        "FB": "FB",

        "WIDE RECEIVER": "WR",
        "WR": "WR",

        "TIGHT END": "TE",
        "TE": "TE",

        "OFFENSIVE LINE": "OL",
        "OL": "OL",
        "OFFENSIVE TACKLE": "OT",
        "OT": "OT",
        "OFFENSIVE GUARD": "OG",
        "OG": "OG",
        "CENTER": "C",
        "OC": "C",
        "C": "C",

        "DEFENSIVE LINE": "DL",
        "DL": "DL",
        "DEFENSIVE END": "DE",
        "DE": "DE",
        "DEFENSIVE TACKLE": "DT",
        "DT": "DT",
        "NOSE TACKLE": "NT",
        "NT": "NT",
        "NOSE GUARD": "NG",
        "NG": "NG",

        "LINEBACKER": "LB",
        "LB": "LB",
        "INSIDE LINEBACKER": "ILB",
        "ILB": "ILB",
        "MIDDLE LINEBACKER": "MLB",
        "MLB": "MLB",
        "OUTSIDE LINEBACKER": "OLB",
        "OLB": "OLB",

        "EDGE": "EDGE",
        "EDGE RUSHER": "EDGE",

        "CORNERBACK": "CB",
        "CB": "CB",

        "DEFENSIVE BACK": "DB",
        "DB": "DB",

        "SAFETY": "S",
        "S": "S",
        "FREE SAFETY": "FS",
        "FS": "FS",
        "STRONG SAFETY": "SS",
        "SS": "SS",

        "NICKEL": "NB",
        "NICKELBACK": "NB",
        "NB": "NB",

        "KICKER": "K",
        "K": "K",

        "PLACE KICKER": "PK",
        "PK": "PK",

        "PUNTER": "P",
        "P": "P",

        "LONG SNAPPER": "LS",
        "LS": "LS",

        "ATHLETE": "ATH",
        "ATH": "ATH",

        "RETURNER": "RET",
        "RET": "RET",
        "KICK RETURNER": "KR",
        "KR": "KR",
        "PUNT RETURNER": "PR",
        "PR": "PR",

        "ROVER": "ROVER",
        "BANDIT": "BANDIT",
        "JACK": "JACK",
    }

    # Keep unfamiliar position labels rather than discarding them.
    return aliases.get(position, position)
    


def infer_school(soup, url):

    if soup.title:
        title = clean_text(soup.title.get_text())

        title = re.sub(
            r"\s*[|–—-]\s*.*$",
            "",
            title
        )

        if title:
            return title

    hostname = urlparse(url).hostname or ""

    return hostname.replace("www.", "")


def infer_season(soup, url):

    text = ""

    if soup.title:
        text += soup.title.get_text(" ", strip=True)

    text += " " + url

    matches = re.findall(
        r"\b20\d{2}\b",
        text
    )

    return matches[0] if matches else ""


def complete_player(player):

    for field in PLAYER_FIELDS:
        player.setdefault(field, "")

    player["name"] = clean_text(player["name"])

    first, last = split_name(player["name"])

    player["first_name"] = first
    player["last_name"] = last

    player["jersey_number"] = clean_text(
        player["jersey_number"]
    ).lstrip("#")

    player["position"] = normalize_position(
        player["position"]
    )

    return player


# ============================================================
# WEBSITE RETRIEVAL
# ============================================================

class WebsiteRetriever:

    @staticmethod
    def retrieve(url, use_browser=True):

        url = url.strip()

        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        errors = []

        # First attempt: ordinary HTTP request.
        try:

            response = requests.get(
                url,
                headers=HEADERS,
                timeout=TIMEOUT
            )

            response.raise_for_status()

            content_type = response.headers.get(
                "Content-Type", ""
            ).lower()

            if "html" not in content_type:
                raise RuntimeError(
                    "The website did not return HTML."
                )

            soup = BeautifulSoup(
                response.text,
                "html.parser"
            )

            return soup, response.url, "Requests"

        except Exception as error:
            errors.append(str(error))

        # Second attempt: optional JavaScript browser.
        if use_browser:

            try:

                from playwright.sync_api import sync_playwright

                with sync_playwright() as playwright:

                    browser = playwright.chromium.launch(
                        headless=True
                    )

                    page = browser.new_page(
                        user_agent=HEADERS["User-Agent"]
                    )

                    page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=45000
                    )

                    page.wait_for_timeout(2000)

                    html = page.content()
                    final_url = page.url

                    browser.close()

                soup = BeautifulSoup(
                    html,
                    "html.parser"
                )

                return soup, final_url, "Playwright"

            except ImportError:
                errors.append(
                    "Playwright is not installed."
                )

            except Exception as error:
                errors.append(
                    f"Browser retrieval failed: {error}"
                )

        raise RuntimeError(
            "Unable to retrieve website.\n\n"
            + "\n".join(errors)
        )

    @staticmethod
    def retrieve_browser(url):

        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:

            browser = playwright.chromium.launch(
                headless=True
            )

            page = browser.new_page()

            page.goto(
                url,
                wait_until="networkidle",
                timeout=60000
            )

            html = page.content()
            final_url = page.url

            browser.close()

        return (
            BeautifulSoup(html, "html.parser"),
            final_url,
            "Playwright"
        )


# ============================================================
# SHARED EXTRACTION UTILITIES
# ============================================================

def normalize_source_label(value):
    value = clean_text(value).lower()
    return re.sub(r"[^a-z0-9]", "", value)


def source_field_type(label):
    normalized = normalize_source_label(label)

    for field, aliases in HEADER_ALIASES.items():
        if normalized in aliases:
            return field

    # Common additional labels that map to existing core fields.
    extra_aliases = {
        "jersey_number": {
            "uniform", "uniformno", "squadnumber",
            "playernumber", "number"
        },
        "class_year": {
            "academicstanding", "eligibilityyear",
            "rosterclass", "studentclass"
        },
        "height": {"playerheight", "ht"},
        "weight": {"playerweight", "wt"},
        "experience": {
            "yearsplayed", "collegiateexperience",
            "eligibilityexperience"
        },
    }

    for field, aliases in extra_aliases.items():
        if normalized in aliases:
            return field

    return ""
ROSTER_INTELLIGENCE = RosterIntelligence(
    local_field_resolver=source_field_type,
    hosted_provider=ServiceIntelligenceProvider(
        base_url="http://127.0.0.1:8000",
        timeout=2.0,
    ),
)

def normalize_height(value):
    value = clean_text(value)

    if not value:
        return ""

    value = value.replace("′", "'").replace("″", '"')
    value = value.replace(" feet ", "'").replace(" foot ", "'")
    value = value.replace(" inches", '"').replace(" inch", '"')

    match = re.search(
        r"(?<!\d)([4-7])\s*['-]\s*(\d{1,2})\s*(?:\"|in)?",
        value,
        re.IGNORECASE,
    )

    if match:
        feet = int(match.group(1))
        inches = int(match.group(2))

        if 0 <= inches <= 11:
            return f"{feet}'{inches}\""

    return value


def initialize_extracted_player(name=""):
    player = empty_player()
    player["name"] = clean_text(name)

    player["raw_fields"] = {}
    player["custom_fields"] = {}
    player["source_headers"] = []
    player["raw_source_row"] = []
    player["warnings"] = []
    player["extraction_methods"] = []
    player["source_candidates"] = []
    player["source_conflicts"] = {}

    return player


def store_source_field(player, label, value):
    """
    Preserve every source label/value pair.

    Known labels populate core fields.
    Unknown labels become individual custom fields.
    Every non-empty value remains represented in raw_fields.
    """

    label = clean_text(label)
    value = clean_text(value)

    if not label or not value:
        return

    raw_fields = player.setdefault("raw_fields", {})
    custom_fields = player.setdefault("custom_fields", {})

    raw_fields[label] = value

    interpretation = ROSTER_INTELLIGENCE.interpret_field(label)

    field = interpretation.canonical_field

    if field:
        normalized_value = value

        if field == "height":
            normalized_value = normalize_height(value)

        elif field == "position":
            normalized_value = normalize_position(value)

        current = clean_text(player.get(field, ""))

        if not current:
            player[field] = normalized_value

        elif current.casefold() != normalized_value.casefold():
            conflicts = player.setdefault("source_conflicts", {})
            alternatives = conflicts.setdefault(field, [])

            if normalized_value not in alternatives:
                alternatives.append(normalized_value)

            # Keep the alternate label/value available for review.
            custom_fields[f"Alternative {label}"] = value

    else:
        # Do not overwrite an existing value from another source.
        if label not in custom_fields:
            custom_fields[label] = value

        elif clean_text(custom_fields[label]).casefold() != value.casefold():
            alternatives = custom_fields.setdefault(
                f"{label} (additional values)", []
            )

            if not isinstance(alternatives, list):
                alternatives = [alternatives]
                custom_fields[f"{label} (additional values)"] = alternatives

            if value not in alternatives:
                alternatives.append(value)


def extract_labeled_pairs(element):
    """
    Extract label/value pairs from common roster markup.

    Supports:
      - table rows
      - definition lists
      - data-label attributes
      - aria-label attributes
      - class names containing label/value semantics
      - visible text in 'Label: Value' format
    """

    pairs = {}

    if element is None:
        return pairs

    # Table-style rows.
    for row in element.find_all("tr"):
        cells = row.find_all(["th", "td"], recursive=False)

        if len(cells) >= 2:
            label = clean_text(cells[0].get_text(" ", strip=True))
            value = clean_text(
                " ".join(
                    cell.get_text(" ", strip=True)
                    for cell in cells[1:]
                )
            )

            is_numeric_label = bool(
                re.fullmatch(r"#?\s*\d{1,3}", label)
            )

            is_player_name = (
                bool(label)
                and PatternExtractor.is_likely_name(label)
            )

            if (
                label
                and value
                and not is_numeric_label
                and not is_player_name
            ):
                pairs[label] = value

    # Definition lists.
    for dt in element.find_all("dt"):
        dd = dt.find_next_sibling("dd")

        if dd:
            label = clean_text(dt.get_text(" ", strip=True))
            value = clean_text(dd.get_text(" ", strip=True))

            if label and value:
                pairs[label] = value

    # Explicit semantic attributes.
    for node in element.find_all(True):
        labels = [
            node.get("data-label"),
            node.get("aria-label"),
            node.get("title"),
        ]

        for label in labels:
            label = clean_text(label)

            if not label:
                continue

            value = clean_text(node.get_text(" ", strip=True))

            if value and value.casefold() != label.casefold():
                pairs.setdefault(label, value)

    # Label/value class conventions.
    label_nodes = element.select(
        "[class*='label'], [class*='Label'], "
        "[class*='title'], [class*='Title']"
    )

    for label_node in label_nodes:
        label = clean_text(label_node.get_text(" ", strip=True))

        if not label or len(label) > 60:
            continue

        value = ""

        sibling = label_node.find_next_sibling()

        if sibling:
            value = clean_text(sibling.get_text(" ", strip=True))

        if not value and label_node.parent:
            parent_text = clean_text(
                label_node.parent.get_text(" ", strip=True)
            )

            if parent_text.startswith(label):
                value = clean_text(parent_text[len(label):])

        if value and value.casefold() != label.casefold():
            pairs.setdefault(label.rstrip(":"), value)

    # Plain text "Label: Value" pairs.
    text = element.get_text("\n", strip=True)

    for line in text.splitlines():
        line = clean_text(line)

        if ":" not in line:
            continue

        label, value = line.split(":", 1)
        label = clean_text(label)
        value = clean_text(value)

        if (
            label
            and value
            and len(label) <= 60
            and len(value) <= 250
        ):
            pairs.setdefault(label, value)

    return pairs


def preserve_source_element(player, element):
    if element is None:
        return

    text = clean_text(element.get_text(" ", strip=True))

    if text:
        player.setdefault("raw_fields", {})[
            "Source Record Text"
        ] = text

    pairs = extract_labeled_pairs(element)

    for label, value in pairs.items():
        store_source_field(player, label, value)


def finalize_extracted_player(player):
    complete_player(player)

    player.setdefault("raw_fields", {})
    player.setdefault("custom_fields", {})
    player.setdefault("source_headers", [])
    player.setdefault("raw_source_row", [])
    player.setdefault("warnings", [])
    player.setdefault("extraction_methods", [])
    player.setdefault("source_candidates", [])
    player.setdefault("source_conflicts", {})

    if player.get("height"):
        player["height"] = normalize_height(player["height"])

    return player


# ============================================================
# EXTRACTION STRATEGY 1: HTML TABLES
# ============================================================

class TableExtractor:

    @staticmethod
    def identify_columns(headers):
        mapping = {}

        for index, header in enumerate(headers):
            field = source_field_type(header)

            if field and field not in mapping:
                mapping[field] = index

        return mapping

    @staticmethod
    def extract_candidates(soup):
        candidates = []

        for table_index, table in enumerate(soup.find_all("table")):
            rows = table.find_all("tr")

            for header_index, header_row in enumerate(rows[:15]):
                header_cells = header_row.find_all(
                    ["th", "td"],
                    recursive=False,
                )

                headers = [
                    clean_text(cell.get_text(" ", strip=True))
                    for cell in header_cells
                ]

                mapping = TableExtractor.identify_columns(headers)

                if "name" not in mapping or len(headers) < 2:
                    continue

                players = []

                for row_index, row in enumerate(
                    rows[header_index + 1:],
                    start=header_index + 1,
                ):
                    cells = row.find_all(
                        ["td", "th"],
                        recursive=False,
                    )

                    if not cells:
                        continue

                    values = [
                        clean_text(cell.get_text(" ", strip=True))
                        for cell in cells
                    ]

                    name_index = mapping["name"]

                    if name_index >= len(cells):
                        continue

                    name = values[name_index]

                    anchor = cells[name_index].find("a")

                    player = initialize_extracted_player(name)

                    if anchor:
                        player["name"] = clean_text(
                            anchor.get_text(" ", strip=True)
                        )

                        href = anchor.get("href")

                        if href:
                            player["profile_url"] = href

                    if not player["name"]:
                        continue

                    # Preserve every column, not only recognized fields.
                    player["source_headers"] = list(headers)
                    player["raw_source_row"] = list(values)
                    player["source_row_index"] = row_index

                    for column_index, header in enumerate(headers):
                        if column_index < len(values):
                            store_source_field(
                                player,
                                header,
                                values[column_index],
                            )

                    # Extract profile links from the row as a fallback.
                    if not player.get("profile_url"):
                        link = row.find("a", href=True)

                        if link:
                            player["profile_url"] = link["href"]

                    player["raw_fields"]["Table Index"] = table_index
                    player["raw_fields"]["Table Row"] = row_index

                    finalize_extracted_player(player)
                    players.append(player)

                if players:
    # Only collect unknown labels from a confirmed roster table.
    # These are actual column headers, not player values.
                    for header in headers:
                        if not source_field_type(header):
                            ROSTER_INTELLIGENCE.record_unknown_header(header)

                    candidates.append({
        "method": "HTML Table",
        "players": players,
        "headers": headers,
        "table_index": table_index,
        "score": TableExtractor.score(players),
    })
                # Stop after the first plausible header in this table.
                break

        return candidates

    @staticmethod
    def remove_duplicates(players):
        """
        Compatibility method only.

        It intentionally does not remove anything.
        Duplicate review happens after extraction.
        """
        return list(players)

    @staticmethod
    def score(players):
        if not players:
            return 0

        populated = 0

        for player in players:
            populated += sum(
                bool(clean_text(player.get(field, "")))
                for field in PLAYER_FIELDS
            )

            populated += len(player.get("custom_fields") or {})

        return len(players) * 100 + (
            populated / len(players)
        ) * 10

    @staticmethod
    def extract(soup):
        candidates = TableExtractor.extract_candidates(soup)

        if not candidates:
            return []

        return max(
            candidates,
            key=lambda item: item["score"],
        )["players"]


# ============================================================
# EXTRACTION STRATEGY 2: ROSTER CARDS
# ============================================================



class CardExtractor:

    CARD_SELECTORS = [
        ".sidearm-roster-player",
        ".roster-player",
        ".roster-item",
        ".player-card",
        ".roster-card",
        "[class*='roster-player']",
        "[class*='rosterPlayer']",
        "[class*='player-card']",
        "[class*='playerCard']",
    ]

    NAME_SELECTORS = [
        ".sidearm-roster-player-name",
        ".roster-player-name",
        ".player-name",
        "[class*='player-name']",
        "[class*='playerName']",
        "h3",
        "h2",
    ]

    FIELD_KEYWORDS = {
        "jersey_number": [
            "jersey-number",
            "player-number",
            "uniform-number",
            "number",
        ],
        "position": [
            "position",
            "player-position",
        ],
        "height": [
            "height",
            "player-height",
        ],
        "weight": [
            "weight",
            "player-weight",
        ],
        "class_year": [
            "academic-year",
            "class-year",
            "player-class",
            "academic-class",
            "roster-class",
        ],
        "experience": ["experience"],
        "hometown": ["hometown", "home-town"],
        "high_school": ["highschool", "high-school"],
        "previous_school": [
            "previous-school",
            "prev-school",
        ],
    }

    @classmethod
    def find_name(cls, card):
        for selector in cls.NAME_SELECTORS:
            try:
                elements = card.select(selector)
            except Exception:
                elements = []

            for element in elements:
                name = clean_text(
                    element.get_text(" ", strip=True)
                )

                if PatternExtractor.is_likely_name(name):
                    return element, name

        return None, ""

    @staticmethod
    def _normalized_class_tokens(element):
        classes = element.get("class", [])

        if isinstance(classes, str):
            classes = classes.split()

        return [
            normalize_source_label(token)
            for token in classes
        ]

    @classmethod
    def contains_multiple_player_names(cls, card):
        """
        Reject containers representing multiple players.

        Checks both configured name elements and profile links.
        This catches oversized roster containers where player
        names are links rather than headings.
        """

        player_names = set()

        def add_name(value):
            name = clean_text(value)

            if not PatternExtractor.is_likely_name(name):
                return False

            normalized = " ".join(
                name.casefold().split()
            )

            player_names.add(normalized)

            return len(player_names) > 1

        # First inspect configured name elements.
        for selector in cls.NAME_SELECTORS:
            try:
                elements = card.select(selector)
            except Exception:
                elements = []

            for element in elements:
                name = clean_text(
                    element.get_text(" ", strip=True)
                )

                if add_name(name):
                    return True

        # Also inspect links. Some athletic websites put each
        # player's name inside an anchor without using a heading.
        for anchor in card.find_all("a", href=True):
            name = clean_text(
                anchor.get_text(" ", strip=True)
            )

            if add_name(name):
                return True

        return False

    @classmethod
    def find_field(cls, card, keywords):
        normalized_keywords = {
            normalize_source_label(keyword)
            for keyword in keywords
        }

        # Search class-based field identifiers.
        for element in card.find_all(True):
            tokens = cls._normalized_class_tokens(element)

            if any(
                token == keyword
                or token.endswith(keyword)
                or (
                    len(keyword) >= 6
                    and keyword in token
                )
                for token in tokens
                for keyword in normalized_keywords
            ):
                value = clean_text(
                    element.get_text(" ", strip=True)
                )

                if value:
                    return value

        # Search data attributes.
        for element in card.find_all(True):
            for attribute in (
                "data-label",
                "aria-label",
                "title",
            ):
                label = normalize_source_label(
                    element.get(attribute, "")
                )

                if label in normalized_keywords:
                    value = clean_text(
                        element.get_text(" ", strip=True)
                    )

                    if value:
                        return value

        # Search definition-list markup.
        for dt in card.find_all("dt"):
            label = normalize_source_label(
                dt.get_text(" ", strip=True)
            )

            if label in normalized_keywords:
                dd = dt.find_next_sibling("dd")

                if dd:
                    return clean_text(
                        dd.get_text(" ", strip=True)
                    )

        # Search adjacent label/value markup.
        for element in card.find_all(True):
            label = normalize_source_label(
                element.get_text(" ", strip=True)
            )

            if label not in normalized_keywords:
                continue

            sibling = element.find_next_sibling()

            if sibling:
                value = clean_text(
                    sibling.get_text(" ", strip=True)
                )

                if value:
                    return value

        return ""

    @classmethod
    def extract(cls, soup):
        cards = []

        # Collect possible card containers.
        for selector in cls.CARD_SELECTORS:
            try:
                found = soup.select(selector)
            except Exception:
                found = []

            for card in found:
                if card not in cards:
                    cards.append(card)

        # Prefer the smallest recognized card containers.
        selected = []

        for card in cards:
            nested = card.select(
                ", ".join(cls.CARD_SELECTORS)
            )

            if nested:
                continue

            selected.append(card)

        if selected:
            cards = selected

        players = []
        seen_profiles = set()
        seen_records = set()

        for card_index, card in enumerate(cards):

            # Reject page-level and section-level containers
            # containing multiple different player names.
            if cls.contains_multiple_player_names(card):
                continue

            name_element, name = cls.find_name(card)

            if not name:
                continue

            player = initialize_extracted_player(name)

            # Extract fields.
            for field, keywords in cls.FIELD_KEYWORDS.items():
                value = cls.find_field(card, keywords)

                if value:
                    player[field] = value
                    player["raw_fields"][field] = value

            # Resolve the player's profile link.
            if name_element:
                anchor = (
                    name_element
                    if name_element.name == "a"
                    else name_element.find("a", href=True)
                )

                if anchor and anchor.get("href"):
                    player["profile_url"] = anchor["href"]

            if not player.get("profile_url"):
                anchor = card.find("a", href=True)

                if anchor:
                    player["profile_url"] = anchor["href"]

            # Preserve source evidence.
            preserve_source_element(player, card)

            player["raw_fields"]["Card Index"] = card_index

            finalize_extracted_player(player)

            # Do not accept empty or obviously incomplete cards.
            if not any(
                clean_text(player.get(field, ""))
                for field in (
                    "jersey_number",
                    "position",
                    "height",
                    "weight",
                    "class_year",
                )
            ):
                continue

            # Prevent the same profile from being emitted twice
            # by overlapping selectors.
            profile = clean_text(
                player.get("profile_url", "")
            )

            if profile:
                normalized_profile = (
                    profile.rstrip("/").casefold()
                )

                if normalized_profile in seen_profiles:
                    continue

                seen_profiles.add(normalized_profile)

            else:
                # Fallback identity when no profile URL exists.
                identity = (
                    name.casefold(),
                    clean_text(
                        player.get("jersey_number", "")
                    ),
                    clean_text(
                        player.get("position", "")
                    ).casefold(),
                    clean_text(
                        player.get("height", "")
                    ),
                    clean_text(
                        player.get("weight", "")
                    ),
                )

                if identity in seen_records:
                    continue

                seen_records.add(identity)

            players.append(player)

        return players



# ============================================================
# EXTRACTION STRATEGY 3: STRUCTURED JSON-LD
# ============================================================

class StructuredDataExtractor:

    PLAYER_TYPES = {
        "person",
        "athlete",
        "sportsathlete",
    }

    @staticmethod
    def _walk(value):
        if isinstance(value, dict):
            yield value

            for child in value.values():
                yield from StructuredDataExtractor._walk(child)

        elif isinstance(value, list):
            for child in value:
                yield from StructuredDataExtractor._walk(child)

    @staticmethod
    def _scalar(value):
        if value is None:
            return ""

        if isinstance(value, (str, int, float)):
            return clean_text(value)

        if isinstance(value, dict):
            return clean_text(
                value.get("name")
                or value.get("value")
                or value.get("@id")
                or ""
            )

        return ""

    @classmethod
    def extract(cls, soup):
        players = []

        for script in soup.find_all(
            "script",
            type="application/ld+json",
        ):
            try:
                data = json.loads(script.string or script.get_text())
            except (json.JSONDecodeError, TypeError):
                continue

            for item in cls._walk(data):
                raw_type = item.get("@type", "")
                types = (
                    raw_type
                    if isinstance(raw_type, list)
                    else [raw_type]
                )

                normalized_types = {
                    clean_text(value).split("/")[-1].lower()
                    for value in types
                }

                if not normalized_types.intersection(cls.PLAYER_TYPES):
                    continue

                name = cls._scalar(item.get("name"))

                if not name:
                    continue

                player = initialize_extracted_player(name)

                for key, value in item.items():
                    if key.startswith("@"):
                        continue

                    if isinstance(value, (dict, list)):
                        player["raw_fields"][key] = json.dumps(
                            value,
                            ensure_ascii=False,
                        )

                        # Preserve nested objects as custom data too.
                        if key not in {
                            "address",
                            "image",
                            "sameAs",
                        }:
                            player["custom_fields"][key] = json.dumps(
                                value,
                                ensure_ascii=False,
                            )

                        continue

                    scalar = cls._scalar(value)

                    if scalar:
                        store_source_field(
                            player,
                            key,
                            scalar,
                        )

                profile = (
                    item.get("url")
                    or item.get("@id")
                    or ""
                )

                if profile:
                    player["profile_url"] = cls._scalar(profile)

                finalize_extracted_player(player)
                players.append(player)

        return players


# ============================================================
# EXTRACTION STRATEGY 4: PATTERN-BASED ROSTER
# ============================================================


class PatternExtractor:

    NAME_PATTERN = re.compile(
        r"^[A-Z][A-Za-zÀ-ÿ'’.-]+"
        r"(?:\s+[A-Z][A-Za-zÀ-ÿ'’.-]+){1,4}$"
    )

    HEIGHT_PATTERN = re.compile(
        r"\b([4-7])\s*['′-]\s*(\d{1,2})\s*[\"″]?"
    )

    WEIGHT_PATTERN = re.compile(
        r"\b(?:1[4-9]\d|[2-3]\d{2})\s*(?:lbs?|pounds)?\b",
        re.IGNORECASE,
    )

    JERSEY_PATTERN = re.compile(
        r"(?:^|\s)#\s*(\d{1,2})\b"
    )

    POSITION_PATTERN = re.compile(
        r"\b(?:"
        r"quarterback|QB|"
        r"running back|halfback|tailback|RB|HB|"
        r"fullback|FB|"
        r"wide receiver|WR|"
        r"tight end|TE|"
        r"offensive line|offensive tackle|offensive guard|OL|OT|OG|"
        r"center|"
        r"defensive line|defensive end|defensive tackle|DL|DE|DT|"
        r"nose tackle|NT|"
        r"linebacker|inside linebacker|middle linebacker|outside linebacker|LB|ILB|MLB|OLB|"
        r"edge|edge rusher|EDGE|"
        r"cornerback|CB|"
        r"defensive back|DB|"
        r"safety|free safety|strong safety|FS|SS|S|"
        r"nickel|nickelback|NB|"
        r"place kicker|placekicker|kicker|PK|K|"
        r"punter|P|"
        r"long snapper|LS|"
        r"athlete|ATH|"
        r")\b",
        re.IGNORECASE,
    )

    CLASS_PATTERN = re.compile(
        r"\b(?:"
        r"freshman|sophomore|junior|senior|"
        r"graduate student|graduate|"
        r"redshirt freshman|redshirt sophomore|"
        r"redshirt junior|redshirt senior|"
        r"5th.year senior"
        r")\b",
        re.IGNORECASE,
    )

    FIELD_LABELS = {
        "position": ["position", "pos"],
        "height": ["height", "ht"],
        "weight": ["weight", "wt"],
        "class_year": [
            "class", "year", "academic year",
            "eligibility", "academic standing"
        ],
        "experience": ["experience", "years played"],
        "hometown": ["hometown", "home town"],
        "high_school": ["high school", "prep school"],
        "previous_school": ["previous school", "prev school"],
    }

    @classmethod
    def is_likely_name(cls, value):
        value = clean_text(value)

        if not value or len(value) > 65:
            return False

        if any(char.isdigit() for char in value):
            return False

        if ":" in value or "@" in value:
            return False

        return bool(cls.NAME_PATTERN.match(value))

    @classmethod
    def has_player_evidence(cls, text):
        text = clean_text(text)

        if not cls.POSITION_PATTERN.search(text):
            return False

        supporting_signals = sum([
            bool(cls.HEIGHT_PATTERN.search(text)),
            bool(cls.WEIGHT_PATTERN.search(text)),
            bool(cls.CLASS_PATTERN.search(text)),
            bool(cls.JERSEY_PATTERN.search(text)),
        ])

        return supporting_signals >= 2

    @classmethod
    def find_record_container(cls, anchor):
        current = anchor

        for _ in range(8):
            if current is None:
                break

            text = clean_text(
                current.get_text(" ", strip=True)
            )

            link_count = len(
                current.find_all("a", href=True)
            )

            if (
                30 <= len(text) <= 1200
                and link_count <= 8
                and cls.has_player_evidence(text)
            ):
                return current

            current = current.parent

        # Never fall back to an arbitrary parent.
        return None

    @staticmethod
    def extract_number_from_value(value):
        match = re.search(
            r"\b(\d{1,2})\b",
            clean_text(value)
        )

        return match.group(1) if match else ""

    @classmethod
    def extract_player(cls, anchor, record):
        name = clean_text(
            anchor.get_text(" ", strip=True)
        )

        if not cls.is_likely_name(name):
            return None

        if record is None:
            return None

        text = clean_text(
            record.get_text(" ", strip=True)
        )

        if not cls.has_player_evidence(text):
            return None

        player = initialize_extracted_player(name)

        if anchor.get("href"):
            player["profile_url"] = anchor["href"]

        height = cls.HEIGHT_PATTERN.search(text)

        if height:
            player["height"] = normalize_height(
                height.group(0)
            )

        weight = cls.WEIGHT_PATTERN.search(text)

        if weight:
            player["weight"] = weight.group(0).split()[0]

        number = cls.JERSEY_PATTERN.search(text)

        if number:
            player["jersey_number"] = number.group(1)

        for label, field in (
            (label, field)
            for field, labels in cls.FIELD_LABELS.items()
            for label in labels
        ):
            pattern = re.compile(
                rf"\b{re.escape(label)}\s*:\s*([^|,;]+)",
                re.IGNORECASE,
            )

            match = pattern.search(text)

            if match:
                store_source_field(
                    player,
                    label,
                    match.group(1),
                )

        preserve_source_element(player, record)

        # Retain the evidence used to identify the player.
        player["raw_fields"]["Pattern Source Text"] = text

        finalize_extracted_player(player)

        # Final validation: position plus at least two
        # independent supporting roster fields.
        if not player.get("position"):
            return None

        supporting_fields = [
            "height",
            "weight",
            "class_year",
            "jersey_number",
        ]

        if sum(
            bool(clean_text(player.get(field, "")))
            for field in supporting_fields
        ) < 2:
            return None

        return player

    @classmethod
    def extract(cls, soup):
        players = []

        for anchor in soup.find_all("a", href=True):
            name = clean_text(
                anchor.get_text(" ", strip=True)
            )

            if not cls.is_likely_name(name):
                continue

            record = cls.find_record_container(anchor)

            if record is None:
                continue

            player = cls.extract_player(anchor, record)

            if player:
                players.append(player)

        return players



# ============================================================
# NORMALIZATION, VALIDATION, AND DUPLICATE REVIEW
# ============================================================

class PlayerValidator:

    @staticmethod
    def _normalized(value):
        value = clean_text(value).casefold()
        return re.sub(r"\s+", " ", value)

    @staticmethod
    def flag_duplicates(players):
        """
        Flag every repeated name within the same source roster.

        No player records are merged or removed.
        """

        groups = {}

        for index, player in enumerate(players):
            player["duplicate_status"] = ""
            player["duplicate_group"] = ""
            player["duplicate_reason"] = ""

            name = PlayerValidator._normalized(
                player.get("name", "")
            )

            if not name:
                continue

            roster_identity = (
                clean_text(player.get("source_url", "")).casefold(),
                clean_text(player.get("school", "")).casefold(),
                clean_text(player.get("season", "")).casefold(),
            )

            groups.setdefault(
                (roster_identity, name),
                [],
            ).append(index)

        group_number = 0

        for (_, name), indexes in groups.items():
            if len(indexes) < 2:
                continue

            group_number += 1
            group_id = f"DUP-{group_number:03d}"

            for index in indexes:
                player = players[index]

                player["duplicate_status"] = (
                    "Repeated name — review required"
                )

                player["duplicate_group"] = group_id

                player["duplicate_reason"] = (
                    f"The name '{player.get('name', '')}' "
                    f"appears {len(indexes)} times in this roster. "
                    "Review each record manually. "
                    "No records were merged or deleted."
                )

        return players

    @staticmethod
    def validate(players):
        for player in players:
            finalize_extracted_player(player)

            warnings = player.get("warnings") or []

            if isinstance(warnings, str):
                warnings = [
                    item.strip()
                    for item in warnings.split(";")
                    if item.strip()
                ]

            warnings = [
                warning
                for warning in warnings
                if warning not in {
                    "Missing player name",
                    "Missing position",
                    "Missing jersey number",
                    "Missing class year",
                }
            ]

            if not player.get("name"):
                warnings.append("Missing player name")

            if not player.get("position"):
                warnings.append("Missing position")

            if not player.get("jersey_number"):
                warnings.append("Missing jersey number")

            if not player.get("class_year"):
                warnings.append("Missing class year")

            player["warnings"] = list(dict.fromkeys(warnings))

        PlayerValidator.flag_duplicates(players)

        return players


# ============================================================
# MAIN EXTRACTION ENGINE
# ============================================================

class RosterEngine:

    STRATEGIES = [
        ("HTML Table", TableExtractor.extract_candidates),
        ("Roster Cards", CardExtractor.extract),
        ("Structured JSON-LD", StructuredDataExtractor.extract),
        ("Pattern-Based Roster", PatternExtractor.extract),
    ]

    @staticmethod
    def build_url_variants(url):
        variants = [url]

        parsed = urlparse(url)
        query = parse_qs(parsed.query)

        if query.get("view", [""])[0].lower() != "table":
            query["view"] = ["table"]

            table_url = urlunparse((
                parsed.scheme,
                parsed.netloc,
                parsed.path,
                parsed.params,
                urlencode(query, doseq=True),
                parsed.fragment,
            ))

            if table_url not in variants:
                variants.append(table_url)

        return variants

    @staticmethod
    def score_candidate(candidate):
        players = candidate.get("players", [])

        if not players:
            return 0

        populated = 0

        for player in players:
            populated += sum(
                bool(clean_text(player.get(field, "")))
                for field in PLAYER_FIELDS
            )

            populated += len(player.get("custom_fields") or {})

        return (
            len(players) * 100
            + (populated / len(players)) * 10
        )

    @staticmethod
    def _profile_key(player):
        profile = clean_text(
            player.get("profile_url")
            or (player.get("raw_fields") or {}).get("Profile URL", "")
        )

        if not profile:
            return ""

        return profile.split("#", 1)[0].rstrip("/").casefold()

    @staticmethod
    def _merge_observation(primary, secondary):
        """
        Merge only observations already matched by profile URL.

        Conflicting values are preserved for manual review.
        """

        conflicts = primary.setdefault("source_conflicts", {})

        for field in PLAYER_FIELDS:
            first = clean_text(primary.get(field, ""))
            second = clean_text(secondary.get(field, ""))

            if not first and second:
                primary[field] = secondary[field]

            elif (
                first
                and second
                and first.casefold() != second.casefold()
            ):
                alternatives = conflicts.setdefault(field, [])

                if second not in alternatives:
                    alternatives.append(second)

        for container_name in ("raw_fields", "custom_fields"):
            target = primary.setdefault(container_name, {})
            incoming = secondary.get(container_name) or {}

            for key, value in incoming.items():
                if key not in target:
                    target[key] = value

                elif target[key] != value:
                    alternative_key = f"{key} (additional source)"
                    existing = target.setdefault(alternative_key, [])

                    if not isinstance(existing, list):
                        existing = [existing]
                        target[alternative_key] = existing

                    if value not in existing:
                        existing.append(value)

        for list_field in (
            "source_headers",
            "raw_source_row",
            "extraction_methods",
            "source_candidates",
        ):
            target = primary.setdefault(list_field, [])

            for value in secondary.get(list_field) or []:
                if value not in target:
                    target.append(value)

        return primary

    @staticmethod
    def merge_candidates(candidates):
        """
        Preserve all records from every strategy.

        Cross-strategy enrichment occurs only when both observations
        have the same resolved profile URL and come from different
        extraction candidates.

        Same-candidate repeated entries are never merged.
        """

        records = []
        profile_index = {}

        for candidate in candidates:
            method = candidate.get("method", "Unknown")
            candidate_id = candidate.get("candidate_id")

            for incoming in candidate.get("players", []):
                incoming = dict(incoming)

                incoming.setdefault("extraction_methods", [])
                if method not in incoming["extraction_methods"]:
                    incoming["extraction_methods"].append(method)

                incoming.setdefault("source_candidates", [])
                source_description = {
                    "method": method,
                    "candidate_id": candidate_id,
                    "page_index": candidate.get("page_index"),
                }

                if source_description not in incoming["source_candidates"]:
                    incoming["source_candidates"].append(source_description)

                profile = RosterEngine._profile_key(incoming)

                match_index = None

                if profile:
                    for existing_index in profile_index.get(profile, []):
                        existing = records[existing_index]

                        if existing.get("_candidate_id") != candidate_id:
                            match_index = existing_index
                            break

                if match_index is None:
                    incoming["_candidate_id"] = candidate_id
                    records.append(incoming)

                    if profile:
                        profile_index.setdefault(profile, []).append(
                            len(records) - 1
                        )
                else:
                    RosterEngine._merge_observation(
                        records[match_index],
                        incoming,
                    )

        return records

    @staticmethod
    def collect_candidates(soup, page_url, page_index):
        candidates = []
        errors = []

        for method, extractor in RosterEngine.STRATEGIES:
            try:
                result = extractor(soup)

                if method == "HTML Table":
                    strategy_candidates = result or []
                elif result:
                    strategy_candidates = [{
                        "method": method,
                        "players": result,
                    }]
                else:
                    strategy_candidates = []

                for candidate in strategy_candidates:
                    candidate = dict(candidate)
                    candidate["method"] = method
                    candidate["candidate_id"] = None
                    candidate["page_index"] = page_index

                    candidate_id = (
                        f"{page_index}:{len(candidates)}:{method}"
                    )

                    candidate["candidate_id"] = candidate_id

                    normalized_players = []

                    for player in candidate.get("players", []):
                        player = finalize_extracted_player(dict(player))

                        player["_candidate_id"] = candidate_id
                        player["_candidate_method"] = method
                        player["_page_index"] = page_index

                        profile = player.get("profile_url")

                        if profile:
                            absolute_profile = urljoin(
                                page_url,
                                profile,
                            )

                            player["profile_url"] = absolute_profile
                            player["raw_fields"]["Profile URL"] = (
                                absolute_profile
                            )

                        normalized_players.append(player)

                    candidate["players"] = normalized_players
                    candidate["score"] = (
                        RosterEngine.score_candidate(candidate)
                    )

                    if normalized_players:
                        candidates.append(candidate)

            except Exception as error:
                errors.append(
                    f"{method}: {type(error).__name__}: {error}"
                )

        return candidates, errors

    @staticmethod
    def extract(url, school="", season=""):
        original_url = clean_text(url)

        if not original_url:
            raise ValueError("A roster URL is required.")

        if not original_url.startswith(("http://", "https://")):
            original_url = "https://" + original_url
        ROSTER_INTELLIGENCE.begin_extraction_batch(original_url)

        page_results = []
        all_candidates = []
        errors = []
        strategy_errors = []

        variants = RosterEngine.build_url_variants(original_url)

        # First attempt: normal HTTP retrieval.
        for candidate_url in variants:
            try:
                soup, final_url, retrieval_method = (
                    WebsiteRetriever.retrieve(
                        candidate_url,
                        use_browser=False,
                    )
                )

                page_results.append({
                    "soup": soup,
                    "final_url": final_url,
                    "retrieval_method": retrieval_method,
                })

            except Exception as error:
                errors.append(
                    f"{candidate_url}: "
                    f"{type(error).__name__}: {error}"
                )

        def process_page(page, page_index):
            candidates, page_errors = RosterEngine.collect_candidates(
                page["soup"],
                page["final_url"],
                page_index,
            )

            strategy_errors.extend(
                f"Page {page_index + 1}: {message}"
                for message in page_errors
            )

            all_candidates.extend(candidates)

        for index, page in enumerate(page_results):
            process_page(page, index)

        # Browser fallback when normal retrieval finds no candidates.
        if not all_candidates:
            for candidate_url in variants:
                try:
                    soup, final_url, retrieval_method = (
                        WebsiteRetriever.retrieve_browser(candidate_url)
                    )

                    page = {
                        "soup": soup,
                        "final_url": final_url,
                        "retrieval_method": retrieval_method,
                    }

                    page_index = len(page_results)
                    page_results.append(page)
                    process_page(page, page_index)

                    if all_candidates:
                        break

                except Exception as error:
                    errors.append(
                        f"Browser fallback {candidate_url}: "
                        f"{type(error).__name__}: {error}"
                    )

        if not all_candidates:
            details = []

            if errors:
                details.append(
                    "Retrieval errors:\n" + "\n".join(errors)
                )

            if strategy_errors:
                details.append(
                    "Extraction errors:\n" + "\n".join(strategy_errors)
                )

            message = (
                "No recognizable player records were extracted. "
                "The page may require JavaScript or use an unsupported layout."
            )

            if details:
                message += "\n\n" + "\n\n".join(details)

            raise RuntimeError(message)

        # Choose the best page for metadata, not as the sole source of players.
        best_candidate = max(
            all_candidates,
            key=lambda candidate: candidate.get("score", 0),
        )

        best_page_index = best_candidate.get("page_index", 0)
        best_page = page_results[best_page_index]

        soup = best_page["soup"]
        final_url = best_page["final_url"]

        title = (
            clean_text(soup.title.get_text(" ", strip=True))
            if soup.title
            else ""
        )

        detected_school = (
            clean_text(school)
            or infer_school(soup, final_url)
        )

        detected_season = (
            clean_text(season)
            or infer_season(soup, final_url)
        )

        players = RosterEngine.merge_candidates(all_candidates)

        for player in players:
            finalize_extracted_player(player)

            player["school"] = detected_school
            player["season"] = detected_season
            player["source_url"] = original_url
            player["retrieved_url"] = final_url
            player["source_title"] = title
            player["retrieval_method"] = best_page["retrieval_method"]

            methods = player.get("extraction_methods") or []

            player["extraction_method"] = (
                ", ".join(methods) if methods else "Unknown"
            )

            if strategy_errors:
                player.setdefault("warnings", []).append(
                    "One or more extraction strategies reported errors."
                )

        ROSTER_INTELLIGENCE.submit_unknown_candidates()

        return PlayerValidator.validate(players)


# ============================================================
    


# ============================================================
# LOCAL DATABASE
# ============================================================

# ============================================================
# LOCAL DATABASE
# ============================================================

class RosterDatabase:

    JSON_FIELDS = {
        "warnings",
        "raw_fields",
        "custom_fields",
        "source_headers",
        "raw_source_row",
        "extraction_methods",
        "source_candidates",
        "source_conflicts",
    }

    JSON_DEFAULTS = {
        "warnings": [],
        "raw_fields": {},
        "custom_fields": {},
        "source_headers": [],
        "raw_source_row": [],
        "extraction_methods": [],
        "source_candidates": [],
        "source_conflicts": {},
    }

    def __init__(self):
        self.connection = sqlite3.connect(DATABASE_PATH)
        self.connection.row_factory = sqlite3.Row

        self.connection.execute("PRAGMA foreign_keys = ON")
        self.create_tables()

    def create_tables(self):
        cursor = self.connection.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rosters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                school TEXT NOT NULL,
                season TEXT,
                source_url TEXT,
                source_title TEXT,
                extraction_method TEXT,
                imported_at TEXT,
                player_count INTEGER
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS players (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                roster_id INTEGER NOT NULL,
                name TEXT,
                first_name TEXT,
                last_name TEXT,
                jersey_number TEXT,
                position TEXT,
                height TEXT,
                weight TEXT,
                class_year TEXT,
                experience TEXT,
                hometown TEXT,
                high_school TEXT,
                previous_school TEXT,
                school TEXT,
                season TEXT,
                source_url TEXT,
                source_title TEXT,
                extraction_method TEXT,
                warnings TEXT,
                FOREIGN KEY(roster_id)
                    REFERENCES rosters(id)
                    ON DELETE CASCADE
            )
        """)

        existing_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(players)"
            ).fetchall()
        }

        new_columns = {
            "retrieved_url": "TEXT",
            "retrieval_method": "TEXT",
            "profile_url": "TEXT",
            "source_row_index": "INTEGER",
            "raw_fields": "TEXT",
            "custom_fields": "TEXT",
            "source_headers": "TEXT",
            "raw_source_row": "TEXT",
            "extraction_methods": "TEXT",
            "source_candidates": "TEXT",
            "source_conflicts": "TEXT",
            "duplicate_status": "TEXT",
            "duplicate_group": "TEXT",
            "duplicate_reason": "TEXT",
        }

        for column, column_type in new_columns.items():
            if column not in existing_columns:
                cursor.execute(
                    f"ALTER TABLE players "
                    f"ADD COLUMN {column} {column_type}"
                )

        self.connection.commit()

    @staticmethod
    def _json_value(value, default):
        if value is None:
            value = default

        return json.dumps(
            value,
            ensure_ascii=False,
        )

    def save_roster(self, players):
        if not players:
            raise ValueError("No players to save.")

        first = players[0]
        cursor = self.connection.cursor()

        try:
            cursor.execute("""
                INSERT INTO rosters (
                    school,
                    season,
                    source_url,
                    source_title,
                    extraction_method,
                    imported_at,
                    player_count
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                first.get("school", ""),
                first.get("season", ""),
                first.get("source_url", ""),
                first.get("source_title", ""),
                first.get("extraction_method", ""),
                datetime.now(timezone.utc).isoformat(),
                len(players),
            ))

            roster_id = cursor.lastrowid

            columns = [
                "roster_id",
                "name",
                "first_name",
                "last_name",
                "jersey_number",
                "position",
                "height",
                "weight",
                "class_year",
                "experience",
                "hometown",
                "high_school",
                "previous_school",
                "school",
                "season",
                "source_url",
                "source_title",
                "extraction_method",
                "warnings",
                "retrieved_url",
                "retrieval_method",
                "profile_url",
                "source_row_index",
                "raw_fields",
                "custom_fields",
                "source_headers",
                "raw_source_row",
                "extraction_methods",
                "source_candidates",
                "source_conflicts",
                "duplicate_status",
                "duplicate_group",
                "duplicate_reason",
            ]

            placeholders = ", ".join("?" for _ in columns)

            sql = (
                f"INSERT INTO players ({', '.join(columns)}) "
                f"VALUES ({placeholders})"
            )

            for player in players:
                values = []

                for column in columns:
                    if column == "roster_id":
                        values.append(roster_id)

                    elif column in self.JSON_FIELDS:
                        values.append(
                            self._json_value(
                                player.get(column),
                                self.JSON_DEFAULTS[column],
                            )
                        )

                    else:
                        values.append(player.get(column, ""))

                cursor.execute(sql, values)

            self.connection.commit()
            return roster_id

        except Exception:
            self.connection.rollback()
            raise

    def get_rosters(self):
        cursor = self.connection.cursor()

        cursor.execute("""
            SELECT *
            FROM rosters
            ORDER BY id DESC
        """)

        return cursor.fetchall()

    def get_players(self, roster_id):
        cursor = self.connection.cursor()

        cursor.execute("""
            SELECT *
            FROM players
            WHERE roster_id = ?
            ORDER BY id
        """, (roster_id,))

        return cursor.fetchall()

    def close(self):
        self.connection.close()


# ============================================================
# EXPORT ENGINE
# ============================================================

class RosterExporter:

    @staticmethod
    def export_json(players, path):
        with open(
            path,
            "w",
            encoding="utf-8",
        ) as file:
            json.dump(
                players,
                file,
                indent=4,
                ensure_ascii=False,
            )

    @staticmethod
    def export_csv(players, path):
        fields = list(DISPLAY_FIELDS)

        review_fields = [
            "duplicate_status",
            "duplicate_group",
            "duplicate_reason",
        ]

        for field in review_fields:
            if field not in fields:
                fields.append(field)

        custom_names = []
        raw_names = []

        for player in players:
            for name in (player.get("custom_fields") or {}):
                if name not in custom_names:
                    custom_names.append(name)

            for name in (player.get("raw_fields") or {}):
                if name not in raw_names:
                    raw_names.append(name)

        for name in custom_names:
            if name not in fields:
                fields.append(name)

        for name in raw_names:
            source_name = f"Source: {name}"

            if source_name not in fields:
                fields.append(source_name)

        extra_fields = [
            "retrieved_url",
            "retrieval_method",
            "profile_url",
            "source_row_index",
            "extraction_method",
            "extraction_methods",
            "source_candidates",
            "source_conflicts",
        ]

        for field in extra_fields:
            if field not in fields:
                fields.append(field)

        with open(
            path,
            "w",
            newline="",
            encoding="utf-8-sig",
        ) as file:
            writer = csv.DictWriter(
                file,
                fieldnames=fields,
                extrasaction="ignore",
            )

            writer.writeheader()

            for player in players:
                row = dict(player)

                for field in (
                    "warnings",
                    "extraction_methods",
                    "source_candidates",
                    "source_conflicts",
                ):
                    value = row.get(field)

                    if isinstance(value, (list, dict)):
                        row[field] = json.dumps(
                            value,
                            ensure_ascii=False,
                        )

                for name, value in (
                    player.get("custom_fields") or {}
                ).items():
                    if isinstance(value, (list, dict)):
                        value = json.dumps(
                            value,
                            ensure_ascii=False,
                        )

                    row[name] = value

                for name, value in (
                    player.get("raw_fields") or {}
                ).items():
                    if isinstance(value, (list, dict)):
                        value = json.dumps(
                            value,
                            ensure_ascii=False,
                        )

                    row[f"Source: {name}"] = value

                writer.writerow(row)


# ============================================================


# ============================================================
# BACKGROUND EXTRACTION WORKER
# ============================================================

class ExtractionWorker(QThread):

    progress = Signal(int, int, str)
    completed = Signal(list, list)
    failed = Signal(str)

    def __init__(self, tasks):

        super().__init__()

        self.tasks = tasks

    def run(self):

        all_players = []
        failures = []

        try:

            total = len(self.tasks)

            for index, task in enumerate(self.tasks, start=1):

                url = task["url"]

                self.progress.emit(
                    index,
                    total,
                    url
                )

                try:

                    players = RosterEngine.extract(
                        url,
                        task.get("school", ""),
                        task.get("season", "")
                    )

                    for player in players:
                        player["_batch_source"] = url

                    all_players.extend(players)

                except Exception as error:

                    failures.append({
                        "url": url,
                        "error": str(error)
                    })

            self.completed.emit(
                all_players,
                failures
            )

        except Exception as error:

            self.failed.emit(str(error))


# ============================================================
# MAIN APPLICATION
# ============================================================

class RosterExtractorWindow(QMainWindow):

    def __init__(self):
        super().__init__()

        self.setWindowTitle(
            f"{APP_NAME} {APP_VERSION}"
        )

        self.resize(1550, 900)

        self.database = RosterDatabase()

        self.current_players = []
        self.result_fields = list(DISPLAY_FIELDS)
        self.worker = None

        self.review_fields = [
            "duplicate_status",
            "duplicate_group",
            "duplicate_reason",
        ]

        self.tabs = QTabWidget()

        self.single_tab = QWidget()
        self.batch_tab = QWidget()
        self.library_tab = QWidget()

        self.tabs.addTab(
            self.single_tab,
            "Individual Extraction"
        )

        self.tabs.addTab(
            self.batch_tab,
            "Batch Extraction"
        )

        self.tabs.addTab(
            self.library_tab,
            "Roster Library"
        )

        self.build_single_tab()
        self.build_batch_tab()
        self.build_library_tab()

        self.results_table = QTableWidget()
        self.results_table.setColumnCount(len(DISPLAY_FIELDS))
        self.results_table.setHorizontalHeaderLabels(DISPLAY_FIELDS)

        self.results_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )

        self.results_table.setAlternatingRowColors(True)

        self.results_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )

        self.results_table.setSelectionMode(
            QTableWidget.SelectionMode.ExtendedSelection
        )

        self.results_table.setSortingEnabled(False)

        self.status_label = QLabel("Ready.")

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)

        main = QWidget()
        layout = QVBoxLayout(main)

        layout.addWidget(
            QLabel("FOOTBALL ROSTER EXTRACTOR")
        )

        layout.addWidget(self.tabs)

        layout.addWidget(
            QLabel("Player Records — Editable Preview")
        )

        layout.addWidget(self.results_table)

        actions = QHBoxLayout()

        self.save_button = QPushButton("Save to Local Library")
        self.save_button.clicked.connect(self.save_results)

        self.json_button = QPushButton("Export JSON")
        self.json_button.clicked.connect(self.export_json)

        self.csv_button = QPushButton("Export CSV")
        self.csv_button.clicked.connect(self.export_csv)

        self.select_flagged_button = QPushButton(
            "Select Flagged Duplicates"
        )
        self.select_flagged_button.clicked.connect(
            self.select_flagged_duplicates
        )

        self.delete_selected_button = QPushButton(
            "Delete Selected Rows"
        )
        self.delete_selected_button.clicked.connect(
            self.delete_selected_rows
        )

        self.clear_button = QPushButton("Clear Results")
        self.clear_button.clicked.connect(self.clear_results)

        actions.addWidget(self.save_button)
        actions.addWidget(self.json_button)
        actions.addWidget(self.csv_button)
        actions.addWidget(self.select_flagged_button)
        actions.addWidget(self.delete_selected_button)
        actions.addWidget(self.clear_button)

        layout.addLayout(actions)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status_label)

        self.setCentralWidget(main)

        self.set_actions_enabled(False)
        self.refresh_library()

    # --------------------------------------------------------
    # INDIVIDUAL EXTRACTION
    # --------------------------------------------------------

    def build_single_tab(self):
        layout = QVBoxLayout(self.single_tab)

        layout.addWidget(QLabel("Roster URL"))

        self.single_url = QLineEdit()

        self.single_url.setPlaceholderText(
            "Paste a college football roster URL..."
        )

        self.single_url.setText(
            "https://lsusports.net/sports/fb/roster?view=list"
        )

        layout.addWidget(self.single_url)

        layout.addWidget(
            QLabel("School / Team Name (optional)")
        )

        self.single_school = QLineEdit()

        self.single_school.setPlaceholderText(
            "Automatically detected if left blank"
        )

        layout.addWidget(self.single_school)

        layout.addWidget(QLabel("Season (optional)"))

        self.single_season = QLineEdit()

        self.single_season.setPlaceholderText(
            "Example: 2026"
        )

        layout.addWidget(self.single_season)

        self.single_button = QPushButton("Extract Roster")
        self.single_button.clicked.connect(self.start_single)

        layout.addWidget(self.single_button)

    # --------------------------------------------------------
    # BATCH EXTRACTION
    # --------------------------------------------------------

    def build_batch_tab(self):
        layout = QVBoxLayout(self.batch_tab)

        layout.addWidget(
            QLabel("Enter one roster URL per line.")
        )

        self.batch_urls = QTextEdit()

        self.batch_urls.setPlaceholderText(
            "https://school1.edu/sports/football/roster\n"
            "https://school2.edu/sports/fb/roster\n"
            "https://school3.edu/football/roster"
        )

        layout.addWidget(self.batch_urls)

        self.batch_button = QPushButton("Process All Rosters")
        self.batch_button.clicked.connect(self.start_batch)

        layout.addWidget(self.batch_button)

    # --------------------------------------------------------
    # LIBRARY
    # --------------------------------------------------------

    def build_library_tab(self):
        layout = QVBoxLayout(self.library_tab)

        self.library_table = QTableWidget()
        self.library_table.setColumnCount(6)

        self.library_table.setHorizontalHeaderLabels([
            "ID",
            "School",
            "Season",
            "Players",
            "Imported",
            "Source",
        ])

        self.library_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )

        layout.addWidget(self.library_table)

        buttons = QHBoxLayout()

        refresh_button = QPushButton("Refresh Library")
        refresh_button.clicked.connect(self.refresh_library)

        load_button = QPushButton("Load Selected Roster")
        load_button.clicked.connect(self.load_selected_roster)

        buttons.addWidget(refresh_button)
        buttons.addWidget(load_button)

        layout.addLayout(buttons)

    # --------------------------------------------------------
    # WORKER MANAGEMENT
    # --------------------------------------------------------

    def start_single(self):
        url = self.single_url.text().strip()

        if not url:
            QMessageBox.warning(
                self,
                "Missing URL",
                "Enter a roster URL."
            )
            return

        task = {
            "url": url,
            "school": self.single_school.text().strip(),
            "season": self.single_season.text().strip(),
        }

        self.start_worker([task])

    def start_batch(self):
        urls = [
            line.strip()
            for line in self.batch_urls.toPlainText().splitlines()
            if line.strip()
        ]

        if not urls:
            QMessageBox.warning(
                self,
                "Missing URLs",
                "Enter at least one URL."
            )
            return

        tasks = [
            {
                "url": url,
                "school": "",
                "season": "",
            }
            for url in urls
        ]

        self.start_worker(tasks)

    def start_worker(self, tasks):
        if self.worker and self.worker.isRunning():
            return

        self.current_players = []
        self.result_fields = list(DISPLAY_FIELDS)

        self.results_table.clear()
        self.results_table.setRowCount(0)
        self.results_table.setColumnCount(len(DISPLAY_FIELDS))
        self.results_table.setHorizontalHeaderLabels(DISPLAY_FIELDS)

        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, len(tasks))
        self.progress_bar.setValue(0)

        self.status_label.setText("Starting extraction...")

        self.set_actions_enabled(False)

        self.single_button.setDisabled(True)
        self.batch_button.setDisabled(True)

        self.worker = ExtractionWorker(tasks)

        self.worker.progress.connect(self.on_progress)
        self.worker.completed.connect(self.on_completed)
        self.worker.failed.connect(self.on_failed)

        self.worker.start()

    def on_progress(self, current, total, url):
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(current)

        self.status_label.setText(
            f"Processing {current}/{total}: {url}"
        )

    def on_completed(self, players, failures):
        self.current_players = players

        self.display_players(players)

        self.progress_bar.setVisible(False)

        self.single_button.setDisabled(False)
        self.batch_button.setDisabled(False)

        self.set_actions_enabled(bool(players))

        successful = len({
            player.get("source_url")
            for player in players
        })

        summary = (
            f"Completed: {successful} successful rosters, "
            f"{len(players)} players, "
            f"{len(failures)} failed URLs."
        )

        self.status_label.setText(summary)

        if failures:
            details = "\n\n".join(
                f"{item['url']}\n{item['error']}"
                for item in failures
            )

            QMessageBox.warning(
                self,
                "Extraction Finished with Errors",
                summary + "\n\n" + details
            )
        else:
            QMessageBox.information(
                self,
                "Extraction Complete",
                summary
            )

    def on_failed(self, error):
        self.progress_bar.setVisible(False)

        self.single_button.setDisabled(False)
        self.batch_button.setDisabled(False)

        self.set_actions_enabled(
            bool(self.current_players)
        )

        QMessageBox.critical(
            self,
            "Extraction Error",
            error
        )

    # --------------------------------------------------------
    # RESULT DISPLAY
    # --------------------------------------------------------

        # --------------------------------------------------------
    # RESULT DISPLAY
    # --------------------------------------------------------

    def display_players(self, players):
        self.results_table.setSortingEnabled(False)

        fields = list(DISPLAY_FIELDS)

        for field in self.review_fields:
            if field not in fields:
                fields.append(field)

        custom_fields = []

        for player in players:
            for field_name in (
                player.get("custom_fields") or {}
            ):
                if (
                    field_name not in custom_fields
                    and field_name not in fields
                ):
                    custom_fields.append(field_name)

        self.result_fields = fields + custom_fields

        self.results_table.clear()
        self.results_table.setColumnCount(
            len(self.result_fields)
        )

        self.results_table.setHorizontalHeaderLabels(
            self.result_fields
        )

        self.results_table.setRowCount(len(players))

        for row, player in enumerate(players):
            for column, field in enumerate(self.result_fields):

                if field in DISPLAY_FIELDS:
                    value = player.get(field, "")

                elif field in self.review_fields:
                    value = player.get(field, "")

                else:
                    value = (
                        player.get("custom_fields") or {}
                    ).get(field, "")

                if isinstance(value, (list, dict)):
                    value = json.dumps(
                        value,
                        ensure_ascii=False,
                    )

                self.results_table.setItem(
                    row,
                    column,
                    QTableWidgetItem(str(value or "")),
                )

        self.results_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )

        self.results_table.setAlternatingRowColors(True)
        self.results_table.setSortingEnabled(False)

    def read_results(self):
        records = []

        for row in range(self.results_table.rowCount()):
            if row < len(self.current_players):
                player = dict(self.current_players[row])
            else:
                player = {}

            custom_fields = dict(
                player.get("custom_fields") or {}
            )

            for column, field in enumerate(self.result_fields):
                item = self.results_table.item(row, column)
                value = item.text() if item else ""

                if field in DISPLAY_FIELDS:
                    if field == "warnings":
                        value = [
                            warning.strip()
                            for warning in value.split(";")
                            if warning.strip()
                        ]

                    player[field] = value

                elif field in self.review_fields:
                    player[field] = value

                elif value or field in custom_fields:
                    custom_fields[field] = value

            player["custom_fields"] = custom_fields

            first, last = split_name(
                player.get("name", "")
            )

            player["first_name"] = first
            player["last_name"] = last

            records.append(player)

        # Recalculate repeated-name flags from the current preview.
        # This never merges or removes any record.
        PlayerValidator.flag_duplicates(records)

        return records
    # --------------------------------------------------------
    # SAVE RESULTS
    # --------------------------------------------------------

    def save_results(self):
        records = self.read_results()

        if not records:
            return

        groups = {}

        for player in records:
            source = player.get("source_url", "")

            if not source:
                QMessageBox.warning(
                    self,
                    "Missing Source",
                    "A player record is missing its source URL."
                )
                return

            groups.setdefault(source, []).append(player)

        saved = 0

        try:
            for players in groups.values():
                self.database.save_roster(players)
                saved += 1

            self.refresh_library()

            QMessageBox.information(
                self,
                "Saved",
                f"Saved {len(records)} players across "
                f"{saved} roster records."
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Database Error",
                str(error)
            )

    # --------------------------------------------------------
    # EXPORTS
    # --------------------------------------------------------

    def export_json(self):
        records = self.read_results()

        if not records:
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export JSON",
            "roster.json",
            "JSON Files (*.json)"
        )

        if path:
            try:
                RosterExporter.export_json(records, path)

                QMessageBox.information(
                    self,
                    "Export Complete",
                    "JSON export completed."
                )

            except Exception as error:
                QMessageBox.critical(
                    self,
                    "Export Error",
                    str(error)
                )

    def export_csv(self):
        records = self.read_results()

        if not records:
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export CSV",
            "roster.csv",
            "CSV Files (*.csv)"
        )

        if path:
            try:
                RosterExporter.export_csv(records, path)

                QMessageBox.information(
                    self,
                    "Export Complete",
                    "CSV export completed."
                )

            except Exception as error:
                QMessageBox.critical(
                    self,
                    "Export Error",
                    str(error)
                )

    # --------------------------------------------------------
    # LIBRARY OPERATIONS
    # --------------------------------------------------------

    def refresh_library(self):
        rosters = self.database.get_rosters()

        self.library_table.setRowCount(len(rosters))

        for row, roster in enumerate(rosters):
            values = [
                roster["id"],
                roster["school"],
                roster["season"],
                roster["player_count"],
                roster["imported_at"],
                roster["source_url"],
            ]

            for column, value in enumerate(values):
                self.library_table.setItem(
                    row,
                    column,
                    QTableWidgetItem(str(value or ""))
                )

    def load_selected_roster(self):
        row = self.library_table.currentRow()

        if row < 0:
            return

        item = self.library_table.item(row, 0)

        if not item:
            return

        roster_id = int(item.text())

        database_players = self.database.get_players(
            roster_id
        )

        players = []

        for record in database_players:
            player = dict(record)

            player.pop("id", None)
            player.pop("roster_id", None)

            for field in RosterDatabase.JSON_FIELDS:
                raw_value = player.get(field)

                default = RosterDatabase.JSON_DEFAULTS[field]

                try:
                    if raw_value:
                        player[field] = json.loads(raw_value)
                    else:
                        player[field] = default.copy()

                except (json.JSONDecodeError, TypeError):
                    player[field] = default.copy()

            # Older database records may not contain these fields.
            player.setdefault("profile_url", "")
            player.setdefault("source_row_index", None)
            player.setdefault("duplicate_status", "")
            player.setdefault("duplicate_group", "")
            player.setdefault("duplicate_reason", "")
            player.setdefault("source_conflicts", {})

            players.append(player)

        # Rebuild review flags for older saved records too.
        PlayerValidator.flag_duplicates(players)

        self.current_players = players

        self.display_players(players)

        self.tabs.setCurrentIndex(0)

        self.status_label.setText(
            f"Loaded {len(players)} saved player records."
        )

        self.set_actions_enabled(bool(players))

    # --------------------------------------------------------
    # GENERAL INTERFACE
    # --------------------------------------------------------

    def select_flagged_duplicates(self):
        self.results_table.clearSelection()

        status_column = None

        for column, field in enumerate(self.result_fields):
            if field == "duplicate_status":
                status_column = column
                break

        if status_column is None:
            QMessageBox.information(
                self,
                "No Duplicate Information",
                "There is no duplicate-review information to select."
            )
            return

        selected_count = 0

        for row in range(self.results_table.rowCount()):
            item = self.results_table.item(
                row,
                status_column
            )

            if not item:
                continue

            status = item.text().strip().casefold()

            if status and status not in {
                "unique",
                "none",
                "not flagged",
            }:
                self.results_table.selectRow(row)
                selected_count += 1

        self.status_label.setText(
            f"Selected {selected_count} flagged duplicate records."
        )

        if selected_count == 0:
            QMessageBox.information(
                self,
                "No Flagged Duplicates",
                "No flagged duplicate records were found."
            )

    def delete_selected_rows(self):
        selected_rows = sorted(
            {
                index.row()
                for index in self.results_table.selectionModel().selectedRows()
            },
            reverse=True
        )

        if not selected_rows:
            QMessageBox.information(
                self,
                "Nothing Selected",
                "Select one or more player rows first."
            )
            return

        answer = QMessageBox.question(
            self,
            "Confirm Removal",
            (
                f"Remove {len(selected_rows)} selected player records "
                "from the current preview?\n\n"
                "This does not delete records already saved "
                "in the local library."
            ),
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        for row in selected_rows:
            if 0 <= row < len(self.current_players):
                self.current_players.pop(row)

        self.display_players(self.current_players)

        self.set_actions_enabled(
            bool(self.current_players)
        )

        self.status_label.setText(
            f"Removed {len(selected_rows)} records from the current preview. "
            f"{len(self.current_players)} records remain."
        )



    def set_actions_enabled(self, enabled):
        self.save_button.setEnabled(enabled)
        self.json_button.setEnabled(enabled)
        self.csv_button.setEnabled(enabled)
        self.select_flagged_button.setEnabled(enabled)
        self.delete_selected_button.setEnabled(enabled)

    def clear_results(self):
        self.current_players = []
        self.result_fields = list(DISPLAY_FIELDS)

        self.results_table.clear()
        self.results_table.setRowCount(0)
        self.results_table.setColumnCount(len(DISPLAY_FIELDS))
        self.results_table.setHorizontalHeaderLabels(DISPLAY_FIELDS)

        self.status_label.setText("Results cleared.")

        self.set_actions_enabled(False)

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            QMessageBox.warning(
                self,
                "Extraction Running",
                "Wait for extraction to finish before closing."
            )

            event.ignore()
            return

        self.database.close()
        event.accept()


# ============================================================
# APPLICATION ENTRY POINT
# ============================================================

def main():

    app = QApplication(sys.argv)

    window = RosterExtractorWindow()

    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()

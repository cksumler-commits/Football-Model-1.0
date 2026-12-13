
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

from roster_page_intelligence import RosterPageAnalyzer


from bs4 import BeautifulSoup

from roster_field_mapping import classify_player_fields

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
    QDialog,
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
    "major",
    "transfer_status",
    "social_links",
]


DISPLAY_FIELDS = [
    "name",
    "first_name",
    "last_name",
    "record_type",
    "staff_role",
    "jersey_number",
    "position",
    "height",
    "weight",
    "class_year",
    "experience",
    "hometown",
    "high_school",
    "previous_school",
    "major",
    "transfer_status",
    "social_links",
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
        "class", "year", "yr", "classification", "academicclass",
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
    "first_name": {"firstname", "first"},
    "last_name": {"lastname", "last"},
    "major": {"major", "academicmajor", "fieldofstudy"},
    "transfer_status": {"transferstatus", "transfer", "transferclassification"},
    "social_links": {"sociallinks", "socialmedia", "socialprofiles"},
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

# Navigation/action labels are not athlete identities. Roster pages commonly
# place "Full Bio" links inside every player card, which can otherwise become
# phantom records and duplicate profile warnings.
NON_PLAYER_NAME_LABELS = {
    "bio", "fullbio", "viewbio", "viewfullbio",
    "profile", "viewprofile", "fullprofile", "viewfullprofile",
    "readmore", "more", "details", "viewdetails",
    "roster", "footballroster", "staffdirectory",
}


def is_non_player_name_label(value):
    return normalize_header(value) in NON_PLAYER_NAME_LABELS


def empty_player():
    player = {field: "" for field in PLAYER_FIELDS}
    player.update({
        "raw_fields": {},
        "custom_fields": {},
        "source_evidence": [],
        "rejected_fields": [],
        "evidence_decisions": [],
        "central_evidence_ids": {},
        "source_conflicts": {},
        "warnings": [],
    })
    return player


def split_name(name):
    name = clean_text(name)

    if not name:
        return "", ""

    parts = name.split()

    if len(parts) < 2:
        return name, ""

    return parts[0], " ".join(parts[1:])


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
        "OFFENSIVE LINEMAN": "OL",
        "OL": "OL",
        "OFFENSIVE TACKLE": "OT",
        "OT": "OT",
        "OFFENSIVE GUARD": "OG",
        "OG": "OG",
        "CENTER": "C",
        "OC": "C",
        "C": "C",

        "DEFENSIVE LINE": "DL",
        "DEFENSIVE LINEMAN": "DL",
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

    if position in aliases:
        return aliases[position]

    # Some roster sources append abbreviations or measurements after
    # the descriptive position label. Prefer the longest known prefix.
    for label in sorted(aliases, key=len, reverse=True):
        if position.startswith(label + " "):
            return aliases[label]

    # Keep unfamiliar position labels rather than discarding them.
    return position
    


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

    player["first_name"] = clean_text(player.get("first_name")) or first
    player["last_name"] = clean_text(player.get("last_name")) or last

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


# Broad occupational signals, not a dictionary of team-specific job titles.
STAFF_TITLE_CUES = re.compile(
    r"\b(?:head|assistant|associate|director|analyst|coordinator|"
    r"manager|operations|personnel|recruiting|recruitment|trainer|"
    r"coach|graduate|quality control|strength|conditioning|scouting|"
    r"video|equipment|player development|academic|administrative|"
    r"sports medicine|athletic training|executive|chief|deputy|"
    r"communications|engagement|compliance|support|services|physician|doctor|medical)\b",
    re.IGNORECASE,
)


def looks_like_staff_title(value):
    value = clean_text(value)
    if (
        not value
        or len(value) > 180
        or re.search(r"@|https?://|www\.", value, re.IGNORECASE)
    ):
        return False
    return bool(STAFF_TITLE_CUES.search(value))



def source_field_type(label):
    raw = clean_text(label).casefold().strip()

    # "#" is a valid roster header, not an empty/numeric field name.
    if raw in {"#", "no.", "no", "number", "num"}:
        return "jersey_number"

    normalized = normalize_source_label(raw)

    for field, aliases in HEADER_ALIASES.items():
        if normalized in aliases:
            return field

    extra_aliases = {
        "name": {
            "studentathlete", "athletename", "playername",
            "fullname", "rostername",
        },
        "first_name": {"firstname", "first"},
        "last_name": {"lastname", "last"},
        "major": {"academicmajor", "fieldofstudy"},
        "transfer_status": {"transferstatus", "transfer", "transferclassification"},
        "social_links": {"sociallinks", "socialmedia", "socialprofiles"},
        "jersey_number": {
            "uniform", "uniformno", "uniformnumber",
            "squadnumber", "playernumber", "jerseyno",
            "jerseynum", "rosterjersey",
        },
        "position": {
            "playerposition", "rosterposition",
            "posn", "primaryposition",
        },
        "height": {
            "playerheight", "ht", "playerht",
        },
        "weight": {
            "playerweight", "wt", "playerwt",
        },
        "class_year": {
            "yr", "eligibilityyear", "rosterclass",
            "studentclass", "academicclass",
            "yearincollege", "collegiateyear",
        },
        "experience": {
            "yearsplayed", "collegiateexperience",
            "eligibilityexperience", "seasonsplayed",
        },
        "hometown": {
            "home", "hometownlocation", "citystate",
        },
        "high_school": {
            "highschoolname", "prep", "prepschool",
        },
        "previous_school": {
            "previousschoolname", "prevschool",
            "lastschool", "transferschool",
        },
    }

    for field, aliases in extra_aliases.items():
        if normalized in aliases:
            return field

    return ""

try:
    from session_store import load_session
    _roster_session = load_session() or {}
    ROSTER_ORGANIZATION_ID = _roster_session.get("organization_id")
except Exception:
    ROSTER_ORGANIZATION_ID = None

ROSTER_INTELLIGENCE = RosterIntelligence(
    local_field_resolver=source_field_type,
    hosted_provider=ServiceIntelligenceProvider(
        base_url="http://127.0.0.1:8000",
        timeout=2.0,
        organization_id=ROSTER_ORGANIZATION_ID,
    ),
)    


def is_composite_roster_header(label):
    """Accept meaningful multi-concept headers as custom fields."""
    label = clean_text(label)
    if not label or len(label) > 64 or not re.search(r"[/|&+]", label):
        return False
    tokens = set(re.findall(r"[a-z]+", label.casefold()))
    concepts = {
        "hometown", "home", "city", "state", "location",
        "previous", "prev", "school", "high", "college",
        "experience", "class", "year",
    }
    return len(tokens.intersection(concepts)) >= 2


def looks_like_person_name_label(label):
    """
    Reject likely personal names when an extracted value is mistaken for
    a source-field label. This is intentionally conservative: recognized
    roster vocabulary and acronym-led labels remain eligible.
    """
    label = clean_text(label)
    tokens = re.findall(r"[A-Za-z]+(?:['-][A-Za-z]+)*", label)

    if len(tokens) not in (2, 3):
        return False

    header_vocabulary = {
        "player", "athlete", "name", "position", "pos", "height", "ht",
        "weight", "wt", "class", "year", "hometown", "home", "city",
        "state", "school", "previous", "prev", "experience", "jersey",
        "number", "no", "major", "academic", "classification",
        "eligibility", "redshirt", "transfer", "status", "high",
        "college", "social", "media", "instagram", "twitter", "facebook",
        "email", "phone", "awards", "honors", "bio", "conference",
        "recruiting", "nil", "valuation", "gpa", "ncaa", "all", "american", "first", "second", "third", "team", "big", "ten", "twelve", "power", "five", "red", "zone", "bowl", "division", "championship",
    }

    if any(token.casefold() in header_vocabulary for token in tokens):
        return False

    # Capitalization alone is not enough: legitimate custom headers such as
    # "Athletic Training" are also title-cased. Require a common given-name
    # signal before treating a short label as a likely person's name.
    common_given_names = {
        "aaron", "adam", "adrian", "aiden", "alex", "alexander", "andrew",
        "anthony", "ashley", "austin", "benjamin", "blake", "brandon",
        "brian", "caleb", "cameron", "carlos", "charles", "christian",
        "christopher", "daniel", "david", "devin", "dominick", "dylan",
        "elijah", "ethan", "evan", "gabriel", "gavin", "george", "isaiah",
        "jack", "jackson", "jacob", "james", "jason", "jayden", "jeremiah",
        "john", "jonathan", "jordan", "joseph", "joshua", "julian", "justin",
        "kevin", "landon", "leo", "liam", "logan", "lucas", "luke", "marcus",
        "mason", "matthew", "michael", "miles", "nathan", "noah", "oliver",
        "owen", "parker", "patrick", "paul", "peter", "robert", "ryan",
        "samuel", "sean", "sebastian", "thomas", "tyler", "william", "xavier",
        "zachary", "amanda", "anna", "ashley", "brittany", "catherine",
        "elizabeth", "emily", "jennifer", "jessica", "lauren", "maria",
        "michelle", "nicole", "sarah", "stephanie",
    }
    if tokens[0].casefold() not in common_given_names:
        return False

    title_case = all(
        token[0].isupper() and token[1:].islower()
        for token in tokens
    )
    upper_case = all(token.isupper() for token in tokens)

    return title_case or upper_case


def is_credible_roster_header(label):
    """
    Decide whether an unfamiliar source label is worth preserving
    as a future mapping candidate.

    This deliberately accepts meaningful roster-specific labels
    without accepting arbitrary page text or numeric object keys.
    """

    label = clean_text(label)

    if not label or len(label) > 48:
        return False

    if looks_like_person_name_label(label):
        return False

    if label in {"#", "No.", "No"}:
        return True

    normalized = normalize_source_label(label)

    if not normalized or normalized.isdigit():
        return False

    if len(normalized) < 2:
        return False

    blocked = {
        "facebook", "instagram", "twitter", "youtube",
        "tiktok", "linkedin", "email", "phone",
        "website", "tickets", "schedule", "news",
        "staff", "coaches", "coachingstaff",
        "roster", "football", "menu", "search",
        "share", "print", "download", "watch",
        "listen", "directions", "copyright",
        "privacy", "accessibility", "navigation", "connect",
    }

    if normalized in blocked:
        return False

    if re.fullmatch(r"[\W\d_]+", label):
        return False

    if "http" in label.casefold() or "www." in label.casefold():
        return False

    if "@" in label or "/" in label or "\\" in label:
        return False

    if len(label.split()) > 5:
        return False

    # Avoid whole sentences being mistaken for column names.
    if re.search(r"[.!?]", label):
        return False

    return True



def record_source_evidence(
    player, label, value, *, stage, status, reason="",
    proposed_field=None, interpretation=None, context="college_roster",
):
    """Append immutable source evidence for every field decision."""
    source_url = str(player.get("retrieved_url") or player.get("source_url") or "")
    if not source_url:
        source_url = str(getattr(ROSTER_INTELLIGENCE, "_source_url", "") or "")
    parsed = urlparse(source_url)
    event = {
        "source_label": str(label or ""),
        "source_value": str(value or ""),
        "source_url": source_url,
        "source_domain": (parsed.hostname or "").lower().rstrip("."),
        "batch_id": getattr(ROSTER_INTELLIGENCE, "_batch_id", None),
        "stage": stage,
        "status": status,
        "reason": str(reason or ""),
        "proposed_field": proposed_field,
        "interpretation_status": getattr(interpretation, "status", None),
        "interpretation_source": getattr(interpretation, "source", None),
        "interpretation_explanation": getattr(interpretation, "explanation", None),
        "record_type": player.get("record_type", "player"),
        "context": context,
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    player.setdefault("source_evidence", []).append(event)
    if status in {"rejected", "unresolved", "ignored"}:
        player.setdefault("rejected_fields", []).append(dict(event))
    return event


def store_source_field(
    player, label, value, allow_custom=True, nearby_headers=None,
    surrounding_record=None, element_tag=None, element_classes=None,
    page_section=None, context="college_roster", structural_context=None,
):
    """Interpret a source field while preserving its exact original evidence."""
    original_label, original_value = str(label or ""), str(value or "")
    label = clean_text(label).rstrip(":")
    value = clean_text(value)

    def reject(status, reason, stage="source_field_validation", field=None, interpretation=None):
        record_source_evidence(
            player, original_label, original_value, stage=stage,
            status=status, reason=reason, proposed_field=field,
            interpretation=interpretation,
            context=context,
        )
        return False

    if not label or not value:
        return reject("ignored", "empty_source_label_or_value")
    if len(value) > 300:
        return reject("rejected", "value_exceeds_300_characters")
    if value.casefold() in {"n/a", "na", "none", "null", "unknown"}:
        return reject("ignored", "source_value_is_empty_placeholder")
    raw_fields = player.setdefault("raw_fields", {})
    custom_fields = player.setdefault("custom_fields", {})
    field = source_field_type(label)

    if value.startswith(("http://", "https://", "www.")) and field != "social_links":
        return reject("ignored", "value_is_url_not_roster_attribute")
    if "@" in value and re.search(r"\S+@\S+", value):
        return reject("ignored", "value_is_email_address")

    if not field and not allow_custom:
        return reject("unresolved", "custom_fields_not_allowed_for_this_extraction_path")
    if not field and not (is_credible_roster_header(label) or is_composite_roster_header(label)):
        return reject("rejected", "source_label_not_credible_roster_header")

    interpretation = ROSTER_INTELLIGENCE.interpret_field(
        label, sample_values=[value], nearby_headers=nearby_headers,
        surrounding_record=surrounding_record, element_tag=element_tag,
        element_classes=element_classes, page_section=page_section,
        context=context, structural_context=structural_context,
    )
    if getattr(interpretation, "status", "unrecognized") == "recognized":
        field = getattr(interpretation, "canonical_field", "") or field
    # A direct, built-in source label remains authoritative when the
    # contextual intelligence layer has no additional opinion. Only truly
    # unknown labels should fall through to custom-field handling.

    if field:
        # Website-approved custom destinations are stored in custom_fields,
        # not as undeclared top-level player attributes.
        if field.startswith("custom_field:"):
            custom_name = clean_text(field.split(":", 1)[1])
            if not custom_name:
                return reject(
                    "rejected", "saved_custom_field_mapping_has_no_destination_name",
                    "custom_field_mapping", interpretation=interpretation,
                )
            raw_fields[label] = original_value
            existing = custom_fields.get(custom_name)
            if existing is None or not clean_text(existing):
                custom_fields[custom_name] = value
            elif clean_text(existing).casefold() != value.casefold():
                alternatives = custom_fields.setdefault(
                    f"{custom_name} (additional values)", []
                )
                if not isinstance(alternatives, list):
                    alternatives = [alternatives]
                    custom_fields[f"{custom_name} (additional values)"] = alternatives
                if value not in alternatives:
                    alternatives.append(value)
            record_source_evidence(
                player, original_label, original_value,
                stage="website_custom_field_mapping",
                status="accepted",
                reason="applied_saved_website_custom_field_mapping",
                proposed_field=custom_name,
                interpretation=interpretation,
                context=context,
            )
            return True

        normalized_value = value
        if field == "jersey_number":
            normalized_value = value.lstrip("#").strip()
            if not re.fullmatch(r"\d{1,2}", normalized_value):
                return reject("rejected", "invalid_jersey_number_format", "canonical_field_validation", field, interpretation)
        elif field == "weight":
            normalized_value = re.sub(r"\s*(lbs?|pounds?)$", "", value, flags=re.IGNORECASE).strip()
            if not re.fullmatch(r"\d{2,3}", normalized_value):
                return reject("rejected", "invalid_weight_format", "canonical_field_validation", field, interpretation)
        elif field == "height":
            normalized_value = normalize_height(value)
            if not re.fullmatch(r"[4-7]'(?:[0-9]|1[01])\"", normalized_value):
                return reject("rejected", "invalid_height_format_after_normalization", "canonical_field_validation", field, interpretation)
        elif field in {"first_name", "last_name"}:
            normalized_value = clean_text(value)
        elif field == "class_year":
            normalized_value = normalize_class_year(value)
            class_match = re.match(
                r"^(?:R-?Fr\.?|R-?So\.?|R-?Jr\.?|R-?Sr\.?|Fr\.?|So\.?|Jr\.?|Sr\.?|Gr\.?|Graduate)(?:\s+|$)(.*)$",
                value,
                re.IGNORECASE,
            )
            if class_match and class_match.group(1).strip():
                raw_fields["Class Metadata Remainder"] = class_match.group(1).strip()
        elif field == "position":
            normalized_value = normalize_position(value)
            embedded_height = normalize_height(value)
            if embedded_height != value and not clean_text(player.get("height", "")):
                player["height"] = embedded_height
                raw_fields["Embedded Height from Position"] = value
            embedded_weight = re.search(
                r"\b(\d{2,3})\s*(?:lbs?|pounds)\b",
                value,
                re.IGNORECASE,
            )
            if embedded_weight and not clean_text(player.get("weight", "")):
                player["weight"] = embedded_weight.group(1)
                raw_fields["Embedded Weight from Position"] = value

        raw_fields[label] = original_value
        current = clean_text(player.get(field, ""))
        conflict = bool(current and current.casefold() != normalized_value.casefold())
        if not current:
            player[field] = normalized_value
        elif conflict:
            alternatives = player.setdefault("source_conflicts", {}).setdefault(field, [])
            if normalized_value not in alternatives:
                alternatives.append(normalized_value)
        record_source_evidence(
            player, original_label, original_value, stage="canonical_field_mapping",
            status="unresolved" if conflict else "accepted",
            reason="mapped_value_conflicts_with_existing_source" if conflict else "mapped_and_validated",
            proposed_field=field, interpretation=interpretation,
            context=context,
        )
        return True

    if re.fullmatch(r"[\W\d_]+", value):
        return reject("rejected", "unknown_field_value_is_numeric_or_punctuation_only", "custom_field_validation", interpretation=interpretation)
    if not allow_custom or not (is_credible_roster_header(label) or is_composite_roster_header(label)):
        return reject("unresolved", "no_canonical_mapping_or_custom_field_not_permitted", "custom_field_validation", interpretation=interpretation)

    existing = custom_fields.get(label)
    # Do not silently discard otherwise valid source fields because a record
    # happened to expose more than an arbitrary fixed number of attributes.
    raw_fields[label] = original_value
    if existing is None:
        custom_fields[label] = value
    elif clean_text(existing).casefold() != value.casefold():
        alternatives = custom_fields.setdefault(f"{label} (additional values)", [])
        if not isinstance(alternatives, list):
            alternatives = [alternatives]
            custom_fields[f"{label} (additional values)"] = alternatives
        if value not in alternatives:
            alternatives.append(value)

    record_source_evidence(
        player, original_label, original_value, stage="custom_field_capture",
        status="unresolved", reason="preserved_as_custom_field_pending_mapping",
        interpretation=interpretation,
        context=context,
    )
    return True


def extract_labeled_pairs(element, evidence_player=None, context="college_roster"):
    """
    Extract local label/value pairs from an individual record.

    This function does not treat every colon in page text as a
    field. It prefers explicit semantic markup and short labels.
    """

    pairs = {}

    if element is None:
        return pairs

    def add_pair(label, value):
        label = clean_text(label).rstrip(":")
        value = clean_text(value)

        if (
            label and value and len(label) <= 48 and len(value) <= 300
            and is_credible_roster_header(label)
        ):
            pairs.setdefault(label, value)
        elif evidence_player is not None and (label or value):
            reason = (
                "source_label_looks_like_person_name"
                if looks_like_person_name_label(label)
                else "source_label_not_credible_roster_header"
                if label and not is_credible_roster_header(label)
                else "label_or_value_exceeds_extraction_limit"
            )
            record_source_evidence(
                evidence_player, label, value,
                stage="labeled_pair_extraction",
                status="ignored" if reason == "source_label_looks_like_person_name" else "rejected",
                reason=reason,
                context=context,
            )

    # Definition lists: <dt>Height</dt><dd>6-2</dd>
    for dt in element.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd:
            add_pair(
                dt.get_text(" ", strip=True),
                dd.get_text(" ", strip=True),
            )

    # Explicit data-label markup.
    for node in element.find_all(True):
        label = node.get("data-label")
        if label:
            add_pair(label, node.get_text(" ", strip=True))

    # Explicit label/value class patterns.
    label_nodes = element.select(
        "[class*='label'], [class*='Label'], "
        "[class*='title'], [class*='Title']"
    )

    for label_node in label_nodes:
        label = clean_text(label_node.get_text(" ", strip=True))

        if not is_credible_roster_header(label):
            continue

        sibling = label_node.find_next_sibling()
        if sibling:
            add_pair(
                label,
                sibling.get_text(" ", strip=True),
            )

    # Plain "Label: Value" text is only accepted when the label
    # looks like a concise roster field.
    for line in element.get_text("\n", strip=True).splitlines():
        line = clean_text(line)

        if ":" not in line:
            continue

        label, value = line.split(":", 1)
        add_pair(label, value)

    for row in element.find_all("tr"):
        cells = row.find_all(
            ["th", "td"],
            recursive=False,
        )

        if len(cells) >= 2:
            label = clean_text(
                cells[0].get_text(" ", strip=True)
            )

            value = clean_text(
                " ".join(
                    cell.get_text(" ", strip=True)
                    for cell in cells[1:]
                )
            )

            add_pair(label, value)

    return pairs


def preserve_source_element(player, element):
    """
    Preserve fields from a defensible individual record only.

    Do not store the entire source element's text as a field:
    that behavior was one cause of page-level contamination.
    """

    if element is None:
        return
    
    try:
        if CardExtractor.contains_multiple_player_names(element):
            return
    except (NameError, AttributeError):
        pass


    context = (
        "staff_directory"
        if clean_text(player.get("record_type", "")).casefold() == "staff"
        else "college_roster"
    )
    pairs = extract_labeled_pairs(
        element, evidence_player=player, context=context
    )

    for label, value in pairs.items():
        store_source_field(
            player,
            label,
            value,
            allow_custom=True,
            nearby_headers=list(pairs.keys()),
            surrounding_record=pairs,
            element_tag=getattr(element, "name", None),
            element_classes=list(element.get("class", []) or []),
            page_section=(
                element.get("data-section")
                or element.get("id")
                or None
            ),
            context=context,
        )
        if (
            not source_field_type(label)
            and not is_composite_roster_header(label)
        ):
            ROSTER_INTELLIGENCE.record_unknown_header(label, context=context)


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


def split_roster_name_and_number(value):
    """Separate a leading jersey number from a player's displayed name."""
    value = clean_text(value)
    match = re.match(
        r"^#?(\d{1,2})\s+([A-Z][A-Za-zÀ-ÿ'’.-]+(?:\s+[A-Z][A-Za-zÀ-ÿ'’.-]+){1,4})$",
        value,
    )
    if match:
        return clean_text(match.group(2)), match.group(1)
    return value, ""


def is_plausible_player_name(value):
    """Reject table headings, navigation labels, and non-name row content."""
    value = clean_text(value)
    if not value or len(value) > 65 or any(char.isdigit() for char in value):
        return False
    if is_non_player_name_label(value):
        return False
    if normalize_source_label(value) in {
        "name", "player", "playername", "athlete", "roster",
        "footballroster", "football", "rostername", "teamroster",
        "number", "jersey", "position", "class", "height", "weight",
    }:
        return False
    if ":" in value or "@" in value:
        return False
    return bool(re.fullmatch(
        r"[A-Z][A-Za-zÀ-ÿ'’.-]+(?:\s+[A-Z][A-Za-zÀ-ÿ'’.-]+){1,4}",
        value,
    ))


def normalize_class_year(value):
    """Normalize common football class-year labels."""
    value = clean_text(value)
    if not value:
        return ""

    labels = {
        "fr": "Freshman", "fr.": "Freshman",
        "r-fr": "Redshirt Freshman", "r-fr.": "Redshirt Freshman",
        "rfr": "Redshirt Freshman", "rfr.": "Redshirt Freshman",
        "so": "Sophomore", "so.": "Sophomore",
        "r-so": "Redshirt Sophomore", "r-so.": "Redshirt Sophomore",
        "rso": "Redshirt Sophomore", "rso.": "Redshirt Sophomore",
        "jr": "Junior", "jr.": "Junior",
        "r-jr": "Redshirt Junior", "r-jr.": "Redshirt Junior",
        "rjr": "Redshirt Junior", "rjr.": "Redshirt Junior",
        "sr": "Senior", "sr.": "Senior",
        "r-sr": "Redshirt Senior", "r-sr.": "Redshirt Senior",
        "rsr": "Redshirt Senior", "rsr.": "Redshirt Senior",
        "gr": "Graduate", "gr.": "Graduate",
        "graduate": "Graduate",
        "5th": "Fifth Year", "5th year": "Fifth Year",
        "fifth year": "Fifth Year",
        "freshman": "Freshman", "sophomore": "Sophomore",
        "junior": "Junior", "senior": "Senior",
        "redshirt freshman": "Redshirt Freshman",
        "redshirt sophomore": "Redshirt Sophomore",
        "redshirt junior": "Redshirt Junior",
        "redshirt senior": "Redshirt Senior",
    }
    normalized = value.casefold()
    if normalized in labels:
        return labels[normalized]

    match = re.match(
        r"^(R-?Fr\.?|R-?So\.?|R-?Jr\.?|R-?Sr\.?|Fr\.?|So\.?|Jr\.?|Sr\.?|Gr\.?|Graduate)(?=\s|$)",
        value,
        re.IGNORECASE,
    )
    if match:
        key = match.group(1).casefold()
        return labels.get(key, labels.get(key.rstrip("."), match.group(1)))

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

    player["record_type"] = "player"
    player["staff_role"] = ""


    return player





def finalize_extracted_player(player):
    complete_player(player)

    player.setdefault("raw_fields", {})
    player.setdefault("custom_fields", {})
    player.setdefault("archived_fields", {})
    player.setdefault("field_mappings", {})
    player.setdefault("source_headers", [])
    player.setdefault("raw_source_row", [])
    player.setdefault("warnings", [])
    player.setdefault("extraction_methods", [])
    player.setdefault("source_candidates", [])
    player.setdefault("source_conflicts", {})

    classify_player_fields(player)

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
    def _header_cells(row):
        return row.find_all(
            ["th", "td"],
            recursive=False,
        )

    @staticmethod
    def _valid_name(value):
        value = clean_text(value)

        if not value:
            return False

        return PatternExtractor.is_likely_name(value)

    @staticmethod
    def extract_candidates(soup):
        candidates = []

        for table_index, table in enumerate(soup.find_all("table")):
            rows = table.find_all("tr")

            if len(rows) < 2:
                continue

            # Prefer explicit thead rows, but support websites that
            # put their header row directly inside the table.
            header_rows = []

            thead = table.find("thead")
            if thead:
                header_rows.extend(thead.find_all("tr"))

            for row in rows[:15]:
                if row not in header_rows:
                    header_rows.append(row)

            for header_row in header_rows:
                header_cells = TableExtractor._header_cells(
                    header_row
                )

                headers = [
                    clean_text(cell.get_text(" ", strip=True))
                    for cell in header_cells
                ]

                if len(headers) < 2:
                    continue

                mapping = TableExtractor.identify_columns(headers)

                # A player roster needs a recognizable name column.
                if "name" not in mapping:
                    continue


                normalized_headers = {
                    normalize_source_label(header)
                    for header in headers
                }

                staff_role_headers = {
                    "title",
                    "role",
                    "jobtitle",
                    "responsibility",
                    "stafftitle",
                    "staffrole",
                    "jobfunction",
                    "department",
                }

                table_identity_parts = [
                    " ".join(table.get("class", []) or []),
                    str(table.get("id", "") or ""),
                    str(table.get("aria-label", "") or ""),
                ]
                ancestor = table.parent
                for _ in range(4):
                    if ancestor is None:
                        break
                    table_identity_parts.extend(
                        ancestor.get("class", []) or []
                    )
                    table_identity_parts.append(
                        str(ancestor.get("id", "") or "")
                    )
                    ancestor = ancestor.parent
                staff_structure = bool(
                    re.search(
                        r"staff|coach|personnel|directory",
                        " ".join(table_identity_parts),
                        re.IGNORECASE,
                    )
                )

                player_support_headers = {
                    "jerseynumber",
                    "number",
                    "jersey",
                    "height",
                    "ht",
                    "weight",
                    "wt",
                    "class",
                    "classyear",
                    "experience",
                    "hometown",
                    "highschool",
                    "previousschool",
                }

                looks_like_staff_table = staff_structure or (
                    bool(
                        normalized_headers.intersection(
                            staff_role_headers
                        )
                    ) and not bool(
                        normalized_headers.intersection(
                            player_support_headers
                        )
                    )
                )

                if looks_like_staff_table:
                    continue


                position_index = next(
                    (
                        index for index, header in enumerate(headers)
                        if normalize_source_label(header) in {
                            "position",
                            "title",
                            "role",
                            "jobtitle",
                            "responsibility",
                        }
                    ),
                    None,
                )

                has_player_specific_header = bool(
                    normalized_headers.intersection({
                        "jerseynumber",
                        "number",
                        "jersey",
                        "height",
                        "ht",
                        "weight",
                        "wt",
                        "class",
                        "classyear",
                    })
                )

                if position_index is not None and not has_player_specific_header:
                    staff_role_values = 0

                    for sample_row in rows[
                        rows.index(header_row) + 1:
                        rows.index(header_row) + 6
                    ]:
                        sample_cells = sample_row.find_all(
                            ["td", "th"],
                            recursive=False,
                        )

                        if position_index >= len(sample_cells):
                            continue

                        sample_value = clean_text(
                            sample_cells[position_index].get_text(
                                " ", strip=True
                            )
                        )

                        if looks_like_staff_title(sample_value):
                            staff_role_values += 1

                    sample_count = max(
                        1,
                        min(
                            5,
                            len(rows[rows.index(header_row) + 1:]),
                        ),
                    )
                    if staff_role_values >= max(1, (sample_count + 1) // 2):
                        continue



                players = []
                header_row_index = rows.index(header_row)

                for row_index, row in enumerate(
                    rows[header_row_index + 1:],
                    start=header_row_index + 1,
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

                    name_cell = cells[name_index]
                    anchor = name_cell.find("a", href=True)

                    name = (
                        clean_text(anchor.get_text(" ", strip=True))
                        if anchor
                        else values[name_index]
                    )

                    name, leading_number = split_roster_name_and_number(name)
                    if not TableExtractor._valid_name(name):
                        continue

                    # Ignore repeated header rows inside the table.
                    if normalize_source_label(name) in {
                        normalize_source_label(header)
                        for header in headers
                        if header
                    }:
                        continue

                    player = initialize_extracted_player(name)
                    player["record_type"] = "player"

                    if anchor and anchor.get("href"):
                        player["profile_url"] = anchor["href"]

                    player["source_headers"] = list(headers)
                    player["raw_source_row"] = list(values)
                    player["source_row_index"] = row_index

                    # Header/value association is the authoritative
                    # source for this row. Preserve original labels.
                    for column_index, header in enumerate(headers):
                        if column_index >= len(values):
                            continue

                        value = values[column_index]

                        if not value:
                            continue

                        store_source_field(
                            player,
                            header,
                            value,
                            allow_custom=True,
                            nearby_headers=headers,
                            surrounding_record=dict(zip(headers, values)),
                            element_tag=getattr(row, "name", None),
                            element_classes=list(row.get("class", []) or []),
                            page_section=(
                                table.get("id")
                                or " ".join(table.get("class", []) or [])
                                or None
                            ),
                        )

                    # A jersey number may be embedded in the displayed
                    # name by some roster layouts. Preserve the raw source row,
                    # but keep the player-facing name and number separate.
                    if leading_number:
                        player["name"] = name
                        first_name, last_name = split_name(name)
                        player["first_name"] = first_name
                        player["last_name"] = last_name
                        if not clean_text(player.get("jersey_number", "")):
                            player["jersey_number"] = leading_number

                    # Use a link in the row only if the name cell
                    # did not contain a profile link.
                    if not player.get("profile_url"):
                        link = row.find("a", href=True)
                        if link:
                            player["profile_url"] = link["href"]

                    player["raw_fields"]["Table Index"] = table_index
                    player["raw_fields"]["Table Row"] = row_index

                    finalize_extracted_player(player)

                    # A name alone is not enough evidence that this
                    # is a roster row. Require at least one other
                    # populated roster field.
                    supporting_fields = [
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

                    has_custom_data = bool(
                        player.get("custom_fields")
                    )

                    if not any(
                        clean_text(player.get(field, ""))
                        for field in supporting_fields
                    ) and not has_custom_data:
                        continue

                    players.append(player)

                if players:
                    # Learn only from headers in a table that
                    # produced plausible player records.
                    for header in headers:
                        if (
                            header
                            and not source_field_type(header)
                            and is_credible_roster_header(header)
                        ):
                            ROSTER_INTELLIGENCE.record_unknown_header(
                                header
                            )

                    candidates.append({
                        "method": "HTML Table",
                        "players": players,
                        "headers": headers,
                        "table_index": table_index,
                        "score": TableExtractor.score(players),
                    })

                    # One header row per table is sufficient.
                    break

        return candidates

    @staticmethod
    def remove_duplicates(players):
        # Keep duplicate review separate from extraction.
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

            populated += len(
                player.get("custom_fields") or {}
            )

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
        Detect containers that contain more than one distinct
        player identity. Checks configured name elements and
        individual text fragments inside links.
        """

        player_names = set()

        def add_name(value):
            name = clean_text(value)

            if not PatternExtractor.is_likely_name(name):
                return False

            normalized = " ".join(name.casefold().split())
            player_names.add(normalized)

            return len(player_names) > 1

        # Check explicit roster name elements first.
        for selector in cls.NAME_SELECTORS:
            try:
                elements = card.select(selector)
            except Exception:
                elements = []

            for element in elements:
                if add_name(element.get_text(" ", strip=True)):
                    return True

                # Some sites append class year or other text to
                # the name element. Inspect its separate text nodes.
                for fragment in element.stripped_strings:
                    if add_name(fragment):
                        return True

        # Player names are often anchors without semantic classes.
        for anchor in card.find_all("a", href=True):
            if add_name(anchor.get_text(" ", strip=True)):
                return True

            for fragment in anchor.stripped_strings:
                if add_name(fragment):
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

            # Extract raw field observations first, then let the shared
            # contextual interpreter decide which canonical fields they fit.
            observed_fields = {}
            for field, keywords in cls.FIELD_KEYWORDS.items():
                value = cls.find_field(card, keywords)
                if value:
                    observed_fields[field] = value

            nearby_field_labels = list(observed_fields.keys())
            for field, value in observed_fields.items():
                store_source_field(
                    player,
                    field,
                    value,
                    allow_custom=False,
                    nearby_headers=nearby_field_labels,
                    surrounding_record=observed_fields,
                    element_tag=getattr(card, "name", None),
                    element_classes=list(card.get("class", []) or []),
                    page_section=(
                        card.get("data-section")
                        or card.get("id")
                        or None
                    ),
                )

            # Resolve the profile link before classifying the card. Some
            # schools expose personnel through roster-card markup and /staff/
            # profile URLs, so card CSS alone is not a reliable player signal.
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

            profile_path = urlparse(
                player.get("profile_url", "")
            ).path.casefold()
            staff_profile_path = bool(
                re.search(r"/(?:staff|coaches|personnel)(?:/|$)", profile_path)
            )

            # Staff directories sometimes reuse player-card markup.
            # URL semantics and explicit title evidence outrank generic card
            # layout; retain the original role text even when unfamiliar.
            staff_role = StaffExtractor._role_from_text(
                player.get("position", "")
            )
            if not staff_role:
                for role_node in card.find_all(True):
                    classes = " ".join(role_node.get("class", []) or [])
                    if re.search(r"(?:staff|coach|title|role)", classes, re.IGNORECASE):
                        staff_role = StaffExtractor._role_from_text(
                            role_node.get_text(" ", strip=True)
                        )
                        if staff_role:
                            break

            if not staff_role:
                role, _role_label = StaffExtractor._explicit_role_from_container(card)
                if role and looks_like_staff_title(role):
                    staff_role = role

            has_player_specific_evidence = any(
                clean_text(player.get(field, ""))
                for field in ("jersey_number", "height", "weight", "class_year")
            )
            if staff_profile_path or (staff_role and not has_player_specific_evidence):
                player["record_type"] = "staff"
                if staff_role:
                    player["staff_role"] = staff_role
                elif clean_text(player.get("position", "")) and looks_like_staff_title(player.get("position", "")):
                    player["staff_role"] = clean_text(player.get("position", ""))
                else:
                    role, _role_label = StaffExtractor._explicit_role_from_container(card)
                    player["staff_role"] = role or "Staff"
                record_source_evidence(
                    player, "Profile URL", player.get("profile_url", ""),
                    stage="record_classification", status="accepted",
                    reason="staff_profile_path_or_explicit_staff_role",
                    proposed_field="record_type",
                    context="staff_directory",
                )
                # Re-interpret a staff card's title/position using staff
                # semantics so a domain-specific Position -> Staff Role rule
                # can be learned and reused without contaminating player rules.
                for source_label, source_value in list((player.get("raw_fields") or {}).items()):
                    if (
                        normalize_source_label(source_label) in {"position", "title", "role", "jobtitle", "stafftitle"}
                        and looks_like_staff_title(source_value)
                    ):
                        store_source_field(
                            player, source_label, source_value,
                            allow_custom=True,
                            context="staff_directory",
                            structural_context={
                                "record_type": "staff_record",
                                "source_kind": "staff_directory",
                            },
                        )

            # Preserve source evidence.
            preserve_source_element(player, card)

            player["raw_fields"]["Card Index"] = card_index

            finalize_extracted_player(player)

            # Do not accept empty or obviously incomplete cards.
            if player.get("record_type") != "staff" and not any(
                clean_text(player.get(field, ""))
                for field in (
                    "jersey_number", "position", "height", "weight", "class_year",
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

    STAFF_ROLE_TERMS = (
        "coach",
        "coordinator",
        "director",
        "assistant",
        "trainer",
        "recruiting",
        "strength",
        "conditioning",
        "operations",
        "analyst",
    )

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
                or ""
            )

        return ""

    @classmethod
    def _record_type(cls, item):
        job_title = cls._scalar(
            item.get("jobTitle")
            or item.get("hasOccupation")
            or item.get("description")
        ).casefold()

        if any(term in job_title for term in cls.STAFF_ROLE_TERMS):
            return "staff"

        return "player"

    @classmethod
    def extract(cls, soup):
        records = []
        seen = set()

        for script in soup.find_all(
            "script",
            type="application/ld+json",
        ):
            try:
                data = json.loads(
                    script.string or script.get_text()
                )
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

                if not PatternExtractor.is_likely_name(name):
                    continue

                record_type = cls._record_type(item)

                profile = cls._scalar(
                    item.get("url") or item.get("@id")
                )

                identity = (
                    record_type,
                    name.casefold(),
                    profile.casefold(),
                )

                if identity in seen:
                    continue

                seen.add(identity)

                record = initialize_extracted_player(name)
                record["record_type"] = record_type

                for key, value in item.items():
                    if key.startswith("@"):
                        continue

                    # Nested objects such as address, image,
                    # sameAs, and affiliation are not roster columns.
                    if isinstance(value, (dict, list)):
                        continue

                    scalar = cls._scalar(value)

                    if not scalar:
                        continue

                    # Keep meaningful scalar attributes only.
                    store_source_field(
                        record,
                        key,
                        scalar,
                        allow_custom=True,
                        context=(
                            "staff_directory"
                            if record_type == "staff"
                            else "college_roster"
                        ),
                    )

                if profile:
                    record["profile_url"] = profile

                if record_type == "staff":
                    record["staff_role"] = (
                        cls._scalar(item.get("jobTitle"))
                        or cls._scalar(item.get("description"))
                    )

                finalize_extracted_player(record)

                if record_type == "player":
                    roster_evidence_fields = [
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

                    has_roster_evidence = any(
                        clean_text(record.get(field, ""))
                        for field in roster_evidence_fields
                    )

                    if not has_roster_evidence:
                        continue

                records.append(record)

        return records

    



class StaffExtractor:

    STAFF_ROLE_PATTERN = re.compile(
        r"\b("
        r"head coach|assistant coach|associate head coach|"
        r"co-offensive coordinator|co-defensive coordinator|"
        r"offensive coordinator|defensive coordinator|"
        r"special teams coordinator|"
        r"quarterbacks coach|running backs coach|"
        r"wide receivers coach|tight ends coach|"
        r"offensive line coach|defensive line coach|"
        r"linebackers coach|defensive backs coach|"
        r"secondary coach|cornerbacks coach|safeties coach|"
        r"strength and conditioning|"
        r"director of football operations|"
        r"director of player personnel|"
        r"recruiting coordinator|"
        r"graduate assistant|"
        r"quality control|"
        r"football analyst|"
        r"special teams coach|"
        r"position coach|"
        r"coach|coordinator|"
        r"director of recruiting|"
        r"director of scouting|"
        r"director of player development"
        r")\b",
        re.IGNORECASE,
    )

    NAME_SELECTORS = [
        ".sidearm-roster-player-name",
        ".roster-player-name",
        ".player-name",
        ".staff-name",
        ".coach-name",
        "[class*='staff-name']",
        "[class*='coach-name']",
        "[class*='name']",
        "h2",
        "h3",
        "h4",
    ]

    CARD_SELECTORS = [
        ".sidearm-roster-player",
        ".roster-player",
        ".roster-item",
        ".staff-card",
        ".coach-card",
        "[class*='staff-member']",
        "[class*='coach-card']",
        "[class*='staff-card']",
    ]

    @classmethod
    def _role_from_text(cls, text):
        text = clean_text(text)
        match = cls.STAFF_ROLE_PATTERN.search(text)
        return match.group(0) if match else ""

    @classmethod
    def _explicit_role_from_container(cls, container):
        """Read a role/title from explicit semantic markup, not a role dictionary."""
        selectors = (
            "[data-label*='title' i]",
            "[data-label*='role' i]",
            "[class*='job-title' i]",
            "[class*='staff-title' i]",
            "[class*='position' i]",
            "[class*='role' i]",
            "[class*='title' i]",
        )
        for selector in selectors:
            try:
                elements = container.select(selector)
            except Exception:
                elements = []

            for element in elements:
                value = clean_text(element.get_text(" ", strip=True))
                label = clean_text(
                    element.get("data-label")
                    or " ".join(element.get("class", []) or [])
                ).casefold()
                if value and len(value) <= 180:
                    # A semantic title node is evidence; the text is retained
                    # verbatim even when its wording is unfamiliar.
                    return value, label

        for term in container.find_all("dt"):
            label = clean_text(term.get_text(" ", strip=True)).casefold()
            if re.search(r"\b(title|role|position|responsibility)\b", label):
                value_node = term.find_next_sibling("dd")
                value = (
                    clean_text(value_node.get_text(" ", strip=True))
                    if value_node else ""
                )
                if value and len(value) <= 180:
                    return value, label

        return "", ""

    @classmethod
    def _record_staff_role_evidence(
        cls, record, role, label="Title", element=None, nearby_headers=None
    ):
        role = clean_text(role)
        if not role:
            return

        classes = list(element.get("class", []) or []) if element else []
        tag = element.name if element else None
        section = None
        if element:
            section = (
                element.get("data-section")
                or element.get("id")
                or "staff-directory"
            )

        ROSTER_INTELLIGENCE.interpret_field(
            label,
            sample_values=[role],
            nearby_headers=nearby_headers or [label],
            surrounding_record={"staff_role": role, "name": record.get("name", "")},
            element_tag=tag,
            element_classes=classes,
            page_section=section,
            context="staff_directory",
            structural_context={
                "record_type": "staff_record",
                "source_kind": "staff_directory",
                "role_evidence": "explicit_title_markup" if element else "staff_directory_table",
            },
        )
        ROSTER_INTELLIGENCE.record_unknown_header(
            label, context="staff_directory"
        )

        # Keep the exact source wording regardless of whether the service
        # recognizes the field label or has a trusted role concept.
        record["staff_role"] = role
        record.setdefault("raw_fields", {})[label] = role

    @classmethod
    def _name_from_container(cls, container):
        for selector in cls.NAME_SELECTORS:
            try:
                elements = container.select(selector)
            except Exception:
                elements = []

            for element in elements:
                name = clean_text(
                    element.get_text(" ", strip=True)
                )

                if PatternExtractor.is_likely_name(name):
                    return element, name

        # Fall back to a link only when its visible text is a
        # plausible person's name.
        for anchor in container.find_all("a", href=True):
            name = clean_text(
                anchor.get_text(" ", strip=True)
            )

            if PatternExtractor.is_likely_name(name):
                return anchor, name

        return None, ""

    @classmethod
    def _build_record(cls, container):
        text = clean_text(
            container.get_text(" ", strip=True)
        )

        classes = " ".join(container.get("class", []) or [])
        ancestor_classes = []
        ancestor = container.parent
        for _ in range(4):
            if ancestor is None:
                break
            ancestor_classes.extend(ancestor.get("class", []) or [])
            ancestor_classes.append(str(ancestor.get("id", "") or ""))
            ancestor = ancestor.parent

        structural_classes = " ".join([classes] + ancestor_classes)
        is_staff_container = bool(
            re.search(
                r"staff|coach|personnel|directory",
                structural_classes,
                re.IGNORECASE,
            )
        )
        is_player_container = bool(
            re.search(
                r"sidearm-roster-player|roster-player|player-card|roster-item",
                classes,
                re.IGNORECASE,
            )
        )

        # A player card's "position" or a bio mentioning a coach is not
        # evidence that the person represented by the card is staff.
        if is_player_container and not is_staff_container:
            return None

        role, role_label = cls._explicit_role_from_container(container)

        if not role and is_staff_container:
            # On a structurally identified staff card, the remaining concise
            # non-name line can be retained as an unfamiliar job title.
            name_element, name = cls._name_from_container(container)
            if name:
                text_lines = [
                    clean_text(value)
                    for value in container.stripped_strings
                    if clean_text(value)
                ]
                role = next(
                    (
                        value for value in text_lines
                        if value != name
                        and len(value) <= 180
                        and looks_like_staff_title(value)
                        and not re.search(r"@|https?://", value, re.I)
                    ),
                    "",
                )
                role_label = "staff-card-text"
        else:
            name_element, name = cls._name_from_container(container)

        if not role:
            role = cls._role_from_text(text)
            role_label = "recognized-role-text" if role else ""

        if not role:
            return None

        if not name:
            name_element, name = cls._name_from_container(container)

        if not name:
            return None

        record = initialize_extracted_player(name)
        record["record_type"] = "staff"
        record["staff_role"] = role

        if name_element:
            anchor = (
                name_element
                if name_element.name == "a"
                else name_element.find("a", href=True)
            )

            if anchor and anchor.get("href"):
                record["profile_url"] = anchor["href"]

        if not record.get("profile_url"):
            link = container.find("a", href=True)
            if link:
                record["profile_url"] = link["href"]

        cls._record_staff_role_evidence(
            record,
            role,
            label=role_label or "Title",
            element=container,
        )

        finalize_extracted_player(record)
        return record

    @classmethod
    def extract(cls, soup):
        staff = []
        seen = set()

        # Staff directory cards.
        containers = []

        for selector in cls.CARD_SELECTORS:
            try:
                matches = soup.select(selector)
            except Exception:
                matches = []

            for container in matches:
                if container not in containers:
                    containers.append(container)

        for container in containers:
            # Avoid extracting a large parent that contains
            # smaller staff cards.
            nested = False

            for selector in cls.CARD_SELECTORS:
                try:
                    if container.select_one(selector):
                        nested = True
                        break
                except Exception:
                    continue

            if nested:
                continue

            record = cls._build_record(container)

            if record:
                identity = (
                    record["name"].casefold(),
                    record.get("profile_url", "").casefold(),
                )

                if identity not in seen:
                    seen.add(identity)
                    staff.append(record)

        # Staff tables commonly use headers such as Name, Title,
        # Position, or Responsibility instead of player fields.
        for table in soup.find_all("table"):
            rows = table.find_all("tr")

            if len(rows) < 2:
                continue

            header_row = None
            headers = []

            for candidate in rows[:10]:
                cells = candidate.find_all(
                    ["th", "td"],
                    recursive=False,
                )

                candidate_headers = [
                    clean_text(cell.get_text(" ", strip=True))
                    for cell in cells
                ]

                normalized = {
                    normalize_source_label(value)
                    for value in candidate_headers
                }

                has_name = bool(
                    normalized.intersection({
                        "name", "staffname", "staff", "staffmember",
                        "employee", "person", "coach", "coachname", "fullname",
                    })
                )

                table_identity_parts = [
                    " ".join(table.get("class", []) or []),
                    str(table.get("id", "") or ""),
                ]
                ancestor = table.parent
                for _ in range(4):
                    if ancestor is None:
                        break
                    table_identity_parts.extend(
                        ancestor.get("class", []) or []
                    )
                    table_identity_parts.append(
                        str(ancestor.get("id", "") or "")
                    )
                    ancestor = ancestor.parent

                staff_structure = bool(
                    re.search(
                        r"staff|coach|personnel|directory",
                        " ".join(table_identity_parts),
                        re.IGNORECASE,
                    )
                )
                explicit_role_header = bool(
                    normalized.intersection({
                        "title", "role", "responsibility", "jobtitle",
                        "stafftitle", "staffrole", "jobfunction", "department",
                    })
                )
                position_index = next(
                    (
                        index for index, value in enumerate(candidate_headers)
                        if normalize_source_label(value) == "position"
                    ),
                    None,
                )
                staff_title_values = 0
                sample_rows = rows[rows.index(candidate) + 1:rows.index(candidate) + 6]
                if position_index is not None and not explicit_role_header:
                    for sample_row in sample_rows:
                        sample_cells = sample_row.find_all(
                            ["td", "th"], recursive=False
                        )
                        if position_index < len(sample_cells) and looks_like_staff_title(
                            sample_cells[position_index].get_text(" ", strip=True)
                        ):
                            staff_title_values += 1

                staff_title_threshold = max(
                    1, (len(sample_rows) + 1) // 2
                )
                has_role = explicit_role_header or (
                    staff_structure and "position" in normalized
                ) or (
                    position_index is not None
                    and staff_title_values >= staff_title_threshold
                )

                if has_name and has_role:
                    header_row = candidate
                    headers = candidate_headers
                    break

            if header_row is None:
                continue

            name_index = next(
                (
                    index for index, value in enumerate(headers)
                    if normalize_source_label(value) in {
                        "name", "staffname", "staff", "staffmember",
                        "employee", "person", "coach", "coachname", "fullname",
                    }
                ),
                None,
            )

            role_header_priority = (
                "title", "jobtitle", "stafftitle", "staffrole",
                "role", "jobfunction", "responsibility",
                "department", "position",
            )
            normalized_table_headers = [
                normalize_source_label(value)
                for value in headers
            ]
            role_index = next(
                (
                    normalized_table_headers.index(header)
                    for header in role_header_priority
                    if header in normalized_table_headers
                ),
                None,
            )

            if name_index is None or role_index is None:
                continue

            for row in rows[rows.index(header_row) + 1:]:
                cells = row.find_all(
                    ["td", "th"],
                    recursive=False,
                )

                if max(name_index, role_index) >= len(cells):
                    continue

                name_cell = cells[name_index]
                role_cell = cells[role_index]

                name_anchor = name_cell.find("a", href=True)

                name = (
                    clean_text(name_anchor.get_text(" ", strip=True))
                    if name_anchor
                    else clean_text(name_cell.get_text(" ", strip=True))
                )

                role_text = clean_text(
                    role_cell.get_text(" ", strip=True)
                )

                # The explicit staff-directory table header is stronger
                # evidence than a fixed list of known job-title phrases.
                role = role_text

                if (
                    not PatternExtractor.is_likely_name(name)
                    or not role
                    or len(role) > 180
                ):
                    continue

                record = initialize_extracted_player(name)
                record["record_type"] = "staff"
                cls._record_staff_role_evidence(
                    record,
                    role,
                    label=headers[role_index] or "Title",
                    element=table,
                    nearby_headers=headers,
                )

                if name_anchor and name_anchor.get("href"):
                    record["profile_url"] = name_anchor["href"]

                finalize_extracted_player(record)

                identity = (
                    name.casefold(),
                    record.get("profile_url", "").casefold(),
                )

                if identity not in seen:
                    seen.add(identity)
                    staff.append(record)

        return staff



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
            "eligibility"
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

        if is_non_player_name_label(value):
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
        name, leading_number = split_roster_name_and_number(name)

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
        elif leading_number:
            player["jersey_number"] = leading_number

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
            name, _leading_number = split_roster_name_and_number(name)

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
    def validate(records):
        player_records = []
        staff_records = []

        def normalize_warnings(raw):
            if raw is None:
                return []
            if isinstance(raw, str):
                text = raw.strip()
                if not text:
                    return []
                try:
                    decoded = json.loads(text)
                    if isinstance(decoded, list):
                        raw = decoded
                    else:
                        raw = [text]
                except (json.JSONDecodeError, TypeError):
                    raw = text.split(";")
            if not isinstance(raw, (list, tuple, set)):
                raw = [raw]

            normalized = []
            pending = list(raw)
            while pending:
                item = pending.pop(0)
                if isinstance(item, (list, tuple, set)):
                    pending[0:0] = list(item)
                    continue
                text = clean_text(item)
                if not text:
                    continue
                if text.startswith("[") and text.endswith("]"):
                    try:
                        decoded = json.loads(text)
                        if isinstance(decoded, list):
                            pending[0:0] = decoded
                            continue
                    except (json.JSONDecodeError, TypeError):
                        pass
                normalized.append(text)
            return list(dict.fromkeys(normalized))

        for record in records:
            finalize_extracted_player(record)
            warnings = normalize_warnings(record.get("warnings"))
            record_type = clean_text(
                record.get("record_type", "player")
            ).casefold()

            if record_type == "staff":
                warnings = [
                    warning for warning in warnings
                    if warning not in {
                        "Missing player name", "Missing position",
                        "Missing jersey number", "Missing class year",
                    }
                ]
                if not record.get("name"):
                    warnings.append("Missing staff name")
                if not record.get("staff_role"):
                    warnings.append("Staff role not identified")
                record["warnings"] = list(dict.fromkeys(warnings))
                staff_records.append(record)
                continue

            record["record_type"] = "player"
            warnings = [
                warning for warning in warnings
                if warning not in {
                    "Missing player name", "Missing position",
                    "Missing jersey number", "Missing class year",
                }
            ]
            if not record.get("name"):
                warnings.append("Missing player name")
            if not record.get("position"):
                warnings.append("Missing position")
            if not record.get("jersey_number"):
                warnings.append("Missing jersey number")
            if not record.get("class_year"):
                warnings.append("Missing class year")
            record["warnings"] = list(dict.fromkeys(warnings))
            player_records.append(record)

        PlayerValidator.flag_duplicates(player_records)

        return player_records + staff_records



# ============================================================
# MAIN EXTRACTION ENGINE
# ============================================================

class RosterEngine:

    
    STRATEGIES = [
    ("HTML Table", TableExtractor.extract_candidates),
    ("Roster Cards", CardExtractor.extract),
    ("Structured JSON-LD", StructuredDataExtractor.extract),
    ("Staff Directory", StaffExtractor.extract),
    ("Pattern-Based Roster", PatternExtractor.extract),
    ]


    @staticmethod
    def build_url_variants(url):
        """
        Try common roster presentation modes without discarding the
        caller's original URL or its existing query parameters.
        """
        variants = [url]
        parsed = urlparse(url)
        original_query = parse_qs(parsed.query)
        current_view = (
            original_query.get("view", [""])[0].casefold()
        )

        for view in ("table", "list", "card"):
            if view == current_view:
                continue

            query = {
                key: list(values)
                for key, values in original_query.items()
            }
            query["view"] = [view]

            variant_url = urlunparse((
                parsed.scheme,
                parsed.netloc,
                parsed.path,
                parsed.params,
                urlencode(query, doseq=True),
                parsed.fragment,
            ))

            if variant_url not in variants:
                variants.append(variant_url)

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
    def needs_browser_fallback(page, candidates):
        """
        Identify a likely partial HTTP render using independent page
        structure counts. The threshold is relative to the page's own
        repeated roster structures, not a school-specific roster size.
        """
        structure = page.get("page_structure") or {}
        expected_counts = []

        for evidence in structure.get("evidence", []):
            if evidence.get("type") == "card_collection":
                expected_counts.append(
                    int(evidence.get("card_count", 0) or 0)
                )
            elif evidence.get("type") == "roster_table":
                expected_counts.append(
                    int(evidence.get("row_count", 0) or 0)
                )

        expected = max(expected_counts, default=0)
        if expected < 4:
            return False

        actual = max(
            (len(candidate.get("players", [])) for candidate in candidates),
            default=0,
        )

        # Retry only when extraction recovered less than half of the
        # repeated player structures visible in the HTTP response.
        return actual * 2 < expected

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
    def _source_page_key(url):
        """Normalize presentation variants while retaining real page identity."""
        parsed = urlparse(clean_text(url))
        query = parse_qs(parsed.query)
        query.pop("view", None)

        return urlunparse((
            parsed.scheme.casefold(),
            parsed.netloc.casefold(),
            parsed.path.rstrip("/") or "/",
            parsed.params,
            urlencode(sorted(query.items()), doseq=True),
            "",
        )).rstrip("/")

    @staticmethod
    def _name_only_identity_key(player):
        """Name-level key used only for unique, incomplete cross-strategy matches."""
        name = clean_text(player.get("name")).casefold()
        name_key = re.sub(r"[^a-z0-9]", "", name)
        record_type = clean_text(
            player.get("record_type", "player")
        ).casefold() or "player"
        if not name_key:
            return ""
        return f"{record_type}|{name_key}"

    @staticmethod
    def _no_profile_identity_key(player):
        """
        Conservative fallback identity for cross-strategy observations.

        A name alone or jersey number alone is not sufficient. Both must
        be present, and callers must also confirm the same source page.
        """
        name = clean_text(player.get("name")).casefold()
        name_key = re.sub(r"[^a-z0-9]", "", name)
        jersey = clean_text(player.get("jersey_number")).lstrip("#").casefold()
        record_type = clean_text(
            player.get("record_type", "player")
        ).casefold() or "player"

        if not name_key or not jersey:
            return ""

        return f"{record_type}|{name_key}|{jersey}"

    @staticmethod
    def _merge_observation(primary, secondary):
        """
        Merge observations already matched by profile URL or by the
        conservative same-page name-and-jersey fallback.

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
            "source_evidence",
            "rejected_fields",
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

        Cross-strategy enrichment uses matching profile URLs, or when
        those are unavailable, an exact name-and-jersey match from the
        same source page. Same-candidate repeated entries are never merged.
        """

        records = []
        profile_index = {}
        identity_index = {}
        name_index = {}

        for candidate in candidates:
            method = candidate.get("method", "Unknown")
            candidate_id = candidate.get("candidate_id")
            page_index = candidate.get("page_index")

            for incoming in candidate.get("players", []):
                incoming = dict(incoming)
                incoming.setdefault("_page_index", page_index)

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
                identity = RosterEngine._no_profile_identity_key(incoming)
                name_identity = RosterEngine._name_only_identity_key(incoming)

                match_index = None

                if profile:
                    for existing_index in profile_index.get(profile, []):
                        existing = records[existing_index]

                        if (
                            clean_text(existing.get("record_type", "player")).casefold()
                            != clean_text(incoming.get("record_type", "player")).casefold()
                        ):
                            continue

                        if existing.get("_candidate_id") != candidate_id:
                            match_index = existing_index
                            break

                # Without a profile URL, only merge an exact name + jersey
                # match from another strategy on the same source page.
                identity_scope = (
                    incoming.get("_source_page_key")
                    or f"page-index:{page_index}"
                    if page_index is not None
                    else incoming.get("_source_page_key", "")
                )

                if match_index is None and identity and identity_scope:
                    identity_key = f"{identity_scope}|{identity}"
                    for existing_index in identity_index.get(identity_key, []):
                        existing = records[existing_index]

                        if existing.get("_candidate_id") != candidate_id:
                            match_index = existing_index
                            break

                # Name-only matching is permitted only when the name is
                # unique on this source page across all existing candidates
                # and at least one observation omitted its jersey number.
                # Ambiguous duplicate names and conflicting jersey numbers
                # remain separate records for manual review.
                if (
                    match_index is None
                    and name_identity
                    and identity_scope
                ):
                    name_key = f"{identity_scope}|{name_identity}"
                    same_name_indexes = name_index.get(name_key, [])
                    if len(same_name_indexes) == 1:
                        existing_index = same_name_indexes[0]
                        existing = records[existing_index]
                        existing_jersey = clean_text(
                            existing.get("jersey_number", "")
                        ).lstrip("#")
                        incoming_jersey = clean_text(
                            incoming.get("jersey_number", "")
                        ).lstrip("#")
                        if (
                            existing.get("_candidate_id") != candidate_id
                            and (not existing_jersey or not incoming_jersey)
                        ):
                            match_index = existing_index

                if match_index is None:
                    incoming["_candidate_id"] = candidate_id
                    records.append(incoming)
                    record_index = len(records) - 1

                    if profile:
                        profile_index.setdefault(profile, []).append(record_index)

                    if identity and identity_scope:
                        identity_key = f"{identity_scope}|{identity}"
                        identity_index.setdefault(identity_key, []).append(
                            record_index
                        )

                    if name_identity and identity_scope:
                        name_key = f"{identity_scope}|{name_identity}"
                        name_index.setdefault(name_key, []).append(record_index)
                else:
                    RosterEngine._merge_observation(
                        records[match_index],
                        incoming,
                    )
                    merged_record = records[match_index]
                    merged_profile = RosterEngine._profile_key(merged_record)
                    merged_identity = RosterEngine._no_profile_identity_key(
                        merged_record
                    )
                    if merged_profile:
                        profile_indexes = profile_index.setdefault(
                            merged_profile, []
                        )
                        if match_index not in profile_indexes:
                            profile_indexes.append(match_index)
                    if merged_identity and identity_scope:
                        merged_key = f"{identity_scope}|{merged_identity}"
                        identity_indexes = identity_index.setdefault(
                            merged_key, []
                        )
                        if match_index not in identity_indexes:
                            identity_indexes.append(match_index)

        return records

    @staticmethod
    def collect_candidates(soup, page_url, page_index):
        candidates = []
        errors = []
        page_structure = RosterPageAnalyzer.analyze(soup)

        # Prioritize strategies that match the detected layout, but
        # retain all strategies for hybrid and previously unseen pages.
        priority = {
            name: index
            for index, name in enumerate(
                page_structure.get("recommended_strategy_order", [])
            )
        }
        ordered_strategies = sorted(
            RosterEngine.STRATEGIES,
            key=lambda item: priority.get(item[0], len(priority)),
        )

        for method, extractor in ordered_strategies:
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
                    candidate["page_structure"] = page_structure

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
                        player["_source_page_key"] = (
                            RosterEngine._source_page_key(page_url)
                        )
                        player["page_structure"] = page_structure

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
        try:
            from session_store import load_session
            active_session = load_session() or {}
            ROSTER_INTELLIGENCE.hosted_provider.organization_id = (
                str(active_session.get("organization_id"))
                if active_session.get("organization_id") is not None
                else None
            )
        except Exception:
            pass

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

        if page_results:
            # Mapping lookup must use the same final host that is recorded
            # with source evidence when the source redirects.
            ROSTER_INTELLIGENCE.update_source_url(page_results[0]["final_url"])

        def process_page(page, page_index):
            # Keep page-scoped mappings tied to the page currently being parsed.
            ROSTER_INTELLIGENCE.update_source_url(page["final_url"])
            page["page_structure"] = RosterPageAnalyzer.analyze(page["soup"])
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

        # Browser fallback when HTTP extraction is empty or appears
        # materially incomplete relative to repeated roster structures.
        if not all_candidates:
            browser_targets = [
                (None, candidate_url)
                for candidate_url in variants
            ]
        else:
            browser_targets = []

            for page_index, page in enumerate(page_results):
                page_candidates = [
                    candidate
                    for candidate in all_candidates
                    if candidate.get("page_index") == page_index
                ]

                if RosterEngine.needs_browser_fallback(
                    page,
                    page_candidates,
                ):
                    browser_targets.append((
                        page_index,
                        page.get("final_url") or variants[0],
                    ))

        for target_page_index, candidate_url in browser_targets:
            try:
                soup, final_url, retrieval_method = (
                    WebsiteRetriever.retrieve_browser(candidate_url)
                )

                browser_page = {
                    "soup": soup,
                    "final_url": final_url,
                    "retrieval_method": retrieval_method,
                }

                if target_page_index is None:
                    page_index = len(page_results)
                    page_results.append(browser_page)
                    process_page(browser_page, page_index)
                    if all_candidates:
                        break
                    continue

                # Replace the HTTP observations for this same page only
                # when the browser produces candidates. This prevents
                # duplicate records from the two retrieval modes.
                previous_page = page_results[target_page_index]
                previous_candidates = [
                    candidate
                    for candidate in all_candidates
                    if candidate.get("page_index") == target_page_index
                ]
                all_candidates = [
                    candidate
                    for candidate in all_candidates
                    if candidate.get("page_index") != target_page_index
                ]
                page_results[target_page_index] = browser_page

                before_count = len(all_candidates)
                process_page(browser_page, target_page_index)

                if len(all_candidates) == before_count:
                    all_candidates.extend(previous_candidates)
                    page_results[target_page_index] = previous_page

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

        evidence_result = ROSTER_INTELLIGENCE.submit_import_evidence(players)
        if evidence_result.get("status") == "failed":
            for player in players:
                player.setdefault("warnings", []).append(
                    "Central evidence sync failed; local source evidence remains available. "
                    + evidence_result.get("error", "")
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
        "field_mappings",
        "archived_fields",
        "source_headers",
        "raw_source_row",
        "extraction_methods",
        "source_candidates",
        "source_conflicts",
        "source_evidence",
        "rejected_fields",
        "evidence_decisions",
        "central_evidence_ids",
    }

    JSON_DEFAULTS = {
        "warnings": [],
        "raw_fields": {},
        "custom_fields": {},
        "field_mappings": {},
        "archived_fields": {},
        "source_headers": [],
        "raw_source_row": [],
        "extraction_methods": [],
        "source_candidates": [],
        "source_conflicts": {},
        "source_evidence": [],
        "rejected_fields": [],
        "evidence_decisions": [],
        "central_evidence_ids": {},
    }

    RECORD_COLUMNS = [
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
        "major",
        "transfer_status",
        "social_links",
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
        "field_mappings",
        "archived_fields",
        "source_headers",
        "raw_source_row",
        "extraction_methods",
        "source_candidates",
        "source_conflicts",
        "source_evidence",
        "rejected_fields",
        "evidence_decisions",
        "central_evidence_ids",
        "duplicate_status",
        "duplicate_group",
        "duplicate_reason",
        "record_type",
        "staff_role",
    ]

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
                player_count INTEGER DEFAULT 0,
                staff_count INTEGER DEFAULT 0
            )
        """)

        roster_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(rosters)"
            ).fetchall()
        }

        if "staff_count" not in roster_columns:
            cursor.execute(
                "ALTER TABLE rosters ADD COLUMN staff_count INTEGER DEFAULT 0"
            )

        base_schema = """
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
            major TEXT,
            transfer_status TEXT,
            social_links TEXT,
            school TEXT,
            season TEXT,
            source_url TEXT,
            source_title TEXT,
            extraction_method TEXT,
            warnings TEXT,
            retrieved_url TEXT,
            retrieval_method TEXT,
            profile_url TEXT,
            source_row_index INTEGER,
            raw_fields TEXT,
            custom_fields TEXT,
            field_mappings TEXT,
            archived_fields TEXT,
            source_headers TEXT,
            raw_source_row TEXT,
            extraction_methods TEXT,
            source_candidates TEXT,
            source_conflicts TEXT,
            source_evidence TEXT,
            rejected_fields TEXT,
            evidence_decisions TEXT,
            central_evidence_ids TEXT,
            duplicate_status TEXT,
            duplicate_group TEXT,
            duplicate_reason TEXT,
            record_type TEXT,
            staff_role TEXT,
            FOREIGN KEY(roster_id)
                REFERENCES rosters(id)
                ON DELETE CASCADE
        """

        cursor.execute(
            f"CREATE TABLE IF NOT EXISTS players ({base_schema})"
        )

        cursor.execute(
            f"CREATE TABLE IF NOT EXISTS staff ({base_schema})"
        )

        # Migrate existing player databases without deleting data.
        for table_name in ("players", "staff"):
            existing_columns = {
                row["name"]
                for row in cursor.execute(
                    f"PRAGMA table_info({table_name})"
                ).fetchall()
            }

            new_columns = {
                "retrieved_url": "TEXT",
                "retrieval_method": "TEXT",
                "profile_url": "TEXT",
                "source_row_index": "INTEGER",
                "raw_fields": "TEXT",
                "custom_fields": "TEXT",
                "field_mappings": "TEXT",
                "archived_fields": "TEXT",
                "source_headers": "TEXT",
                "raw_source_row": "TEXT",
                "extraction_methods": "TEXT",
                "source_candidates": "TEXT",
                "source_conflicts": "TEXT",
                "major": "TEXT",
                "transfer_status": "TEXT",
                "social_links": "TEXT",
                "source_evidence": "TEXT",
                "rejected_fields": "TEXT",
                "evidence_decisions": "TEXT",
                "central_evidence_ids": "TEXT",
                "duplicate_status": "TEXT",
                "duplicate_group": "TEXT",
                "duplicate_reason": "TEXT",
                "record_type": "TEXT",
                "staff_role": "TEXT",
            }

            for column, column_type in new_columns.items():
                if column not in existing_columns:
                    cursor.execute(
                        f"ALTER TABLE {table_name} "
                        f"ADD COLUMN {column} {column_type}"
                    )

        # Existing records predate record classification.
        cursor.execute("""
            UPDATE players
            SET record_type = 'player'
            WHERE record_type IS NULL OR record_type = ''
        """)

        cursor.execute("""
            UPDATE staff
            SET record_type = 'staff'
            WHERE record_type IS NULL OR record_type = ''
        """)

        self.connection.commit()

    @staticmethod
    def _json_value(value, default):
        if value is None:
            value = default

        return json.dumps(
            value,
            ensure_ascii=False,
        )

    def _insert_records(self, cursor, table_name, roster_id, records):
        if not records:
            return

        columns = list(self.RECORD_COLUMNS)
        placeholders = ", ".join("?" for _ in columns)

        sql = (
            f"INSERT INTO {table_name} "
            f"({', '.join(columns)}) "
            f"VALUES ({placeholders})"
        )

        for record in records:
            values = []

            for column in columns:
                if column == "roster_id":
                    values.append(roster_id)

                elif column in self.JSON_FIELDS:
                    values.append(
                        self._json_value(
                            record.get(column),
                            self.JSON_DEFAULTS[column],
                        )
                    )

                elif column == "record_type":
                    values.append(
                        record.get("record_type")
                        or (
                            "staff"
                            if table_name == "staff"
                            else "player"
                        )
                    )

                else:
                    values.append(record.get(column, ""))

            cursor.execute(sql, values)

    def save_roster(self, records):
        if not records:
            raise ValueError("No roster records to save.")

        players = [
            record for record in records
            if clean_text(record.get("record_type", "player")).casefold()
            not in {"staff", "coach", "coaching_staff"}
        ]

        staff_records = [
            record for record in records
            if clean_text(record.get("record_type", "")).casefold()
            in {"staff", "coach", "coaching_staff"}
        ]

        first = records[0]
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
                    player_count,
                    staff_count
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                first.get("school", ""),
                first.get("season", ""),
                first.get("source_url", ""),
                first.get("source_title", ""),
                first.get("extraction_method", ""),
                datetime.now(timezone.utc).isoformat(),
                len(players),
                len(staff_records),
            ))

            roster_id = cursor.lastrowid

            self._insert_records(
                cursor,
                "players",
                roster_id,
                players,
            )

            self._insert_records(
                cursor,
                "staff",
                roster_id,
                staff_records,
            )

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

    def get_staff(self, roster_id):
        cursor = self.connection.cursor()

        cursor.execute("""
            SELECT *
            FROM staff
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
            "source_evidence",
            "rejected_fields",
            "evidence_decisions",
            "central_evidence_ids",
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
                    "source_evidence",
                    "rejected_fields",
                    "evidence_decisions",
                    "central_evidence_ids",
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
        self.library_table.setColumnCount(7)

        self.library_table.setHorizontalHeaderLabels([
    "ID",
    "School",
    "Season",
    "Players",
    "Staff",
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

        player_records = [
         record for record in players
            if clean_text(record.get("record_type", "player")).casefold()
            == "player"
        ]

        staff_records = [
            record for record in players
            if clean_text(record.get("record_type", "")).casefold()
            == "staff"
        ]

        successful = len({
            record.get("source_url")
            for record in players
        })

        summary = (
            f"Completed: {successful} successful rosters, "
            f"{len(player_records)} players, "
            f"{len(staff_records)} staff, "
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

                if field == "warnings" and isinstance(value, list):
                    value = "; ".join(str(item) for item in value)
                elif isinstance(value, (list, dict)):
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
                        try:
                            decoded = json.loads(value)
                            if isinstance(decoded, list):
                                value = decoded
                            else:
                                value = [str(decoded)]
                        except (json.JSONDecodeError, TypeError):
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

            player["first_name"] = clean_text(player.get("first_name")) or first
            player["last_name"] = clean_text(player.get("last_name")) or last

            records.append(player)

        # Recalculate repeated-name flags from the current preview.
        # This never merges or removes any record.
        
        player_records = [
            record for record in records
            if clean_text(record.get("record_type", "player")).casefold()
                == "player"
            ]

        PlayerValidator.flag_duplicates(player_records)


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

            
            player_count = sum(
                1 for record in records
                if clean_text(record.get("record_type", "player")).casefold()
                == "player"
                    )

            staff_count = sum(
                1 for record in records
                if clean_text(record.get("record_type", "")).casefold()
                == "staff"
        )

            QMessageBox.information(
                self,
            "Saved",
    f"Saved {player_count} players and {staff_count} staff "
    f"across {saved} roster records."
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
            roster["staff_count"],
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

        database_records = []

        for record_type, source_records in (
            ("player", self.database.get_players(roster_id)),
            ("staff", self.database.get_staff(roster_id)),
        ):
            for source_record in source_records:
                record = dict(source_record)

                record.pop("id", None)
                record.pop("roster_id", None)

                for field in RosterDatabase.JSON_FIELDS:
                    raw_value = record.get(field)
                    default = RosterDatabase.JSON_DEFAULTS[field]

                    try:
                        if raw_value:
                            record[field] = json.loads(raw_value)
                        else:
                            record[field] = default.copy()

                    except (json.JSONDecodeError, TypeError):
                        record[field] = default.copy()

                record["record_type"] = record_type
                record.setdefault("archived_fields", {})
                record.setdefault("field_mappings", {})
                classify_player_fields(record)
                record.setdefault("staff_role", "")
                record.setdefault("profile_url", "")
                record.setdefault("source_row_index", None)
                record.setdefault("duplicate_status", "")
                record.setdefault("duplicate_group", "")
                record.setdefault("duplicate_reason", "")
                record.setdefault("source_conflicts", {})

                database_records.append(record)

        player_records = [
            record for record in database_records
            if record.get("record_type") == "player"
        ]

        PlayerValidator.flag_duplicates(player_records)

        self.current_players = database_records
        self.display_players(database_records)

        self.tabs.setCurrentIndex(0)

        staff_count = sum(
            1 for record in database_records
            if record.get("record_type") == "staff"
        )

        self.status_label.setText(
            f"Loaded {len(player_records)} players and "
            f"{staff_count} staff records."
        )

        self.set_actions_enabled(bool(database_records))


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

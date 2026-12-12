"""Automatic roster-field classification and recovery."""
import re


CORE_ALIASES = {
    "name": {"name", "player", "playername", "athlete", "studentathlete", "fullname"},
    "jersey_number": {"number", "jersey", "jerseynumber", "uniformnumber", "uniform", "uniformno", "squadnumber", "playernumber", "num"},
    "position": {"position", "pos", "primaryposition"},
    "height": {"height", "ht", "playerheight"},
    "weight": {"weight", "wt", "playerweight"},
    "class_year": {"class", "classyear", "academicyear", "eligibilityyear", "rosterclass", "studentclass"},
    "experience": {"experience", "yearsplayed", "collegiateexperience", "seasonsplayed"},
    "hometown": {"hometown", "hometownlocation"},
    "high_school": {"highschool", "prepschool"},
    "previous_school": {"previousschool", "prevschool", "lastschool", "collegetransfer"},
}

NOISE_LABELS = {
    "share", "print", "email", "facebook", "twitter", "instagram", "youtube",
    "tiktok", "linkedin", "menu", "navigation", "search", "filter", "filters",
    "sort", "sortby", "viewall", "loadmore", "readmore", "back", "next",
    "previous", "copyright", "privacy", "privacypolicy", "termsofuse",
    "accessibility", "tickets", "donate", "shop", "schedule", "news",
    "relatedstories", "relatedcontent", "sponsor", "advertisement", "cookie",
    "cookies", "close", "skiptonavigation", "sourcerecordtext",
    "pattern sourcetext", "cardindex", "tableindex", "tablerow",
}

NOISE_WORDS = (
    "social", "followus", "sharethis", "navigation", "breadcrumb",
    "advert", "sponsor", "cookie", "privacy", "copyright", "ticket",
    "schedule", "rosterfilter", "searchroster", "viewroster",
)

def _norm(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())

def _is_noise(label):
    normalized = _norm(label)
    spaced = str(label or "").lower()
    return normalized in {_norm(x) for x in NOISE_LABELS} or any(word in spaced for word in NOISE_WORDS)

def _valid_core_value(field, value):
    value = str(value or "").strip()
    if not value:
        return False
    if field == "jersey_number":
        return bool(re.fullmatch(r"#?\d{1,2}[A-Za-z]?", value))
    if field == "height":
        return bool(re.search(r"\b[4-7]\s*['′-]\s*\d{1,2}", value) or re.fullmatch(r"\d{2,3}\s*(?:cm)?", value, re.I))
    if field == "weight":
        return bool(re.fullmatch(r"\d{2,3}\s*(?:lbs?|pounds?)?", value, re.I))
    if field == "position":
        return len(value) <= 18 and bool(re.fullmatch(r"[A-Za-z/ -]+", value))
    return len(value) <= 180

def classify_player_fields(player):
    """
    Rebuild the player-facing fields from preserved source evidence.
    Unknown player-specific labels stay custom; obvious page chrome is archived.
    """
    raw = player.setdefault("raw_fields", {})
    archived = player.setdefault("archived_fields", {})
    custom = player.setdefault("custom_fields", {})
    # Preserve user-edited custom values even when the original source value
    # is also retained in raw_fields. Source evidence must not overwrite a
    # coach's saved correction during a classification refresh.
    existing_custom = dict(custom)
    for label, value in existing_custom.items():
        raw.setdefault(label, value)
    # Re-evaluate automatic classifications from source evidence.
    archived.clear()
    custom.clear()

    for label, value in raw.items():
        if value in (None, ""):
            continue
        normalized = _norm(label)
        target = next((field for field, aliases in CORE_ALIASES.items() if normalized in aliases), None)

        if target and _valid_core_value(target, value):
            current = str(player.get(target) or "").strip()
            incoming = str(value).strip()
            if target == "class_year":
                class_match = re.match(
                    r"^(5th(?:\s+year)?|R-?Fr\.?|R-?So\.?|R-?Jr\.?|R-?Sr\.?|Fr\.?|So\.?|Jr\.?|Sr\.?|Gr\.?|Graduate)(?:\s+|$)",
                    incoming,
                    re.IGNORECASE,
                )
                if class_match:
                    token = class_match.group(1).casefold().replace(".", "")
                    class_labels = {
                        "fr": "Freshman", "r-fr": "Redshirt Freshman",
                        "rfr": "Redshirt Freshman",
                        "so": "Sophomore", "r-so": "Redshirt Sophomore",
                        "rso": "Redshirt Sophomore",
                        "jr": "Junior", "r-jr": "Redshirt Junior",
                        "rjr": "Redshirt Junior",
                        "sr": "Senior", "r-sr": "Redshirt Senior",
                        "rsr": "Redshirt Senior",
                        "gr": "Graduate", "graduate": "Graduate",
                        "5th": "Fifth Year", "5th year": "Fifth Year",
                    }
                    incoming = class_labels.get(token, incoming)
            if target == "name":
                prefixed_number = re.match(
                    r"^#?(\d{1,2})\s+(.+)$",
                    incoming,
                )
                if prefixed_number:
                    if not str(player.get("jersey_number") or "").strip():
                        player["jersey_number"] = prefixed_number.group(1)
                    incoming = prefixed_number.group(2).strip()
            if not current:
                player[target] = incoming
            elif target == "position" and re.search(
                r"\b" + re.escape(current.upper()) + r"\b",
                incoming.upper(),
            ):
                # The source may append measurements after the same known
                # position; that is enrichment, not a conflicting position.
                continue
            elif current.casefold() != incoming.casefold():
                conflicts = player.setdefault("source_conflicts", {}).setdefault(target, [])
                if incoming not in conflicts:
                    conflicts.append(incoming)
            continue

        if _is_noise(label):
            archived[label] = value
            continue

        # Player facts not part of the standard schema become custom columns.
        # Keep a saved user value when it differs from the original source.
        saved_value = existing_custom.get(label)
        custom[label] = (
            saved_value
            if saved_value not in (None, "")
            else value
        )

    # Recover number/position/measurements from clearly labeled values that
    # may have been stored under an unfamiliar but explicit source label.
    fallback_patterns = {
        "jersey_number": (r"(?:jersey|uniform|squad|player)\s*(?:no\.?|number|#)\s*[:#-]?\s*(\d{1,2})\b",),
        "position": (r"\b(QB|RB|FB|WR|TE|OL|OT|OG|DL|DE|DT|NT|LB|ILB|MLB|OLB|EDGE|CB|DB|FS|SS|PK|LS|ATH)\b",),
        "height": (r"\b([4-7]\s*['′-]\s*\d{1,2}\s*(?:[\"″])?)\b",),
        "weight": (r"\b(\d{2,3})\s*(?:lbs?|pounds?)\b",),
    }
    for field, patterns in fallback_patterns.items():
        if str(player.get(field) or "").strip():
            continue
        for label, value in raw.items():
            text = f"{label}: {value}"
            match = next((re.search(pattern, text, re.I) for pattern in patterns if re.search(pattern, text, re.I)), None)
            if match:
                candidate = match.group(1).strip()
                if _valid_core_value(field, candidate):
                    player[field] = candidate
                    break

    return player

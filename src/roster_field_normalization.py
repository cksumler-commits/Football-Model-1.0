"""Canonical normalization for roster fields arriving from different sources."""

import re


def _label_key(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


FIELD_ALIASES = {
    "jersey_number": {"jersey", "jerseynumber", "number", "no", "uniformnumber"},
    "full_name": {"name", "player", "playername", "fullname", "athlete"},
    "first_name": {"firstname", "first"},
    "last_name": {"lastname", "last"},
    "position": {"position", "pos", "positions", "playerposition", "primaryposition"},
    "height": {"height", "ht", "hgt", "heightin", "heightinch", "heightinches", "heightft", "heightfeet", "playerheight"},
    "weight": {"weight", "wt", "weightlb", "weightlbs", "weightpounds", "playerweight"},
    "classification": {"class", "cl", "classification", "year", "yr", "classyear", "academicclass", "eligibility"},
    "hometown": {"hometown", "home", "citystate", "hometownlocation", "hometownstate"},
    "high_school": {"highschool", "highschools", "hs", "secondaryschool"},
    "previous_school": {
        "previousschool", "previousschools", "prevschool", "previouscollege", "previousinstitution",
        "lastschool", "college", "transferfrom",
    },
    "major": {"major", "academicmajor", "fieldofstudy"},
    "transfer_status": {"transferstatus", "transfer"},
    "experience": {"experience", "years"},
    "social_links": {"sociallinks", "socialmedia"},
}

ROSTER_CUSTOM_FIELD_TYPE_ALIASES = {
    "text": "text", "string": "text", "str": "text", "varchar": "text",
    "char": "text", "short_text": "text",
    "memo": "long_text", "long_text": "long_text", "textarea": "long_text",
    "number": "number", "int": "integer", "integer": "integer",
    "whole_number": "integer", "numeric": "decimal", "float": "decimal",
    "decimal": "decimal", "double": "decimal", "real": "decimal",
    "date": "date", "calendar": "date",
    "boolean": "boolean", "bool": "boolean", "yes_no": "boolean",
    "yes/no": "boolean", "checkbox": "boolean",
    "dropdown": "dropdown", "choice": "dropdown", "select": "dropdown",
    "single_select": "dropdown",
    "multi_select": "multi_select", "multiselect": "multi_select",
    "multi": "multi_select", "multiple": "multi_select",
    "multiple_values": "multi_select", "tags": "multi_select",
    "url": "url", "link": "url", "uri": "url",
}


def normalize_custom_field_data_type(value):
    """Normalize imported and legacy custom-field types to supported values."""
    key = re.sub(r"[\s-]+", "_", str(value or "text").strip().casefold())
    return ROSTER_CUSTOM_FIELD_TYPE_ALIASES.get(key, "text")

def standard_roster_field_for_label(label):
    """Return the canonical standard field for a recognized display label."""
    key = _label_key(label)
    for field_name, aliases in FIELD_ALIASES.items():
        if key in aliases:
            return field_name
    return None


def parse_height_inches(value):
    """Convert common roster height formats to total inches."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        inches = int(value)
        return inches if 48 <= inches <= 96 and float(value).is_integer() else None

    text = (
        str(value).strip().lower()
        .replace("′", "'").replace("’", "'")
        .replace("″", '"').replace("”", '"')
        .replace("feet", "ft").replace("foot", "ft")
        .replace("inches", "in").replace("inch", "in")
    )
    if text.isdigit():
        inches = int(text)
        return inches if 48 <= inches <= 96 else None

    patterns = (
        r"^\s*([4-8])\s*(?:ft|')\s*(\d{1,2})?\s*(?:in|\")?\s*$",
        r"^\s*([4-8])\s*-\s*(\d{1,2})\s*$",
    )
    for pattern in patterns:
        match = re.match(pattern, text)
        if match:
            feet = int(match.group(1))
            inches = int(match.group(2) or 0)
            return feet * 12 + inches if inches <= 11 else None

    match = re.match(r'^\s*(\d{2})\s*(?:in|\")\s*$', text)
    if match:
        inches = int(match.group(1))
        return inches if 48 <= inches <= 96 else None
    return None


def parse_weight_lbs(value):
    """Convert a roster weight such as '215 lbs' to an integer."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        weight = int(value)
        return weight if float(value).is_integer() and 50 <= weight <= 500 else None
    match = re.search(r"(?<!\d)(\d{2,3})(?!\d)", str(value).replace(",", ""))
    if not match:
        return None
    weight = int(match.group(1))
    return weight if 50 <= weight <= 500 else None


def normalize_roster_import_record(source_record):
    """Promote recognized mapped/source labels to canonical roster fields."""
    record = dict(source_record or {})
    mapped_custom = record.get("mapped_custom_fields")
    mapped_custom = mapped_custom if isinstance(mapped_custom, dict) else {}

    sources = [mapped_custom]
    for key in ("custom_fields", "source_values", "raw_fields"):
        value = record.get(key)
        if isinstance(value, dict):
            sources.append(value)

    forced_custom_labels = {
        _label_key(label)
        for label in (record.get("force_custom_fields") or [])
        if _label_key(label)
    }
    normalized_sources = []
    for source_index, source in enumerate(sources):
        normalized_source = {}
        for label, value in source.items():
            key = _label_key(label)
            if not key:
                continue
            if key in forced_custom_labels:
                continue
            normalized_source[key] = value
        normalized_sources.append(normalized_source)

    for field_name, aliases in FIELD_ALIASES.items():
        current = record.get(field_name)
        mapped_value = next(
            (
                source[alias]
                for source in normalized_sources[:1]
                for alias in aliases
                if source.get(alias) is not None and str(source[alias]).strip()
            ),
            None,
        )
        if mapped_value is not None:
            record[field_name] = str(mapped_value).strip()
        elif current is None or not str(current).strip():
            for source in normalized_sources[1:]:
                candidate = next(
                    (
                        source[alias] for alias in aliases
                        if source.get(alias) is not None and str(source[alias]).strip()
                    ),
                    None,
                )
                if candidate is not None:
                    record[field_name] = str(candidate).strip()
                    break

    if not str(record.get("full_name") or "").strip():
        first = str(record.get("first_name") or "").strip()
        last = str(record.get("last_name") or "").strip()
        if first or last:
            record["full_name"] = " ".join(part for part in (first, last) if part)

    parsed_height = parse_height_inches(record.get("height"))
    if parsed_height is None and record.get("height_inches") is not None:
        parsed_height = parse_height_inches(record.get("height_inches"))
    if parsed_height is not None:
        record["height_inches"] = parsed_height

    parsed_weight = parse_weight_lbs(record.get("weight"))
    if parsed_weight is None and record.get("weight_lbs") is not None:
        parsed_weight = parse_weight_lbs(record.get("weight_lbs"))
    if parsed_weight is not None:
        record["weight_lbs"] = parsed_weight

    return record

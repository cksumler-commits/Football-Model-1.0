"""Shared player identity formatting and exact-duplicate detection.

Imported names are not parsed here. Structured identity fields are populated
only when explicitly supplied or confirmed by a user.
"""
import re


def clean_name_part(value):
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    return value or None


def build_full_name(first_name=None, middle_name=None, last_name=None, suffix=None):
    return " ".join(
        part for part in map(clean_name_part, (
            first_name, middle_name, last_name, suffix
        )) if part
    )


def _initial(value):
    value = clean_name_part(value)
    return f"{value[0].upper()}." if value else None


def format_player_name(
    full_name, first_name=None, middle_name=None, last_name=None,
    suffix=None, preferred_name=None, style="full",
):
    """Format a display name; never overwrites the legal full_name.

    full: Preferred Last Suffix, otherwise stored full_name.
    middle_initial: First M. Last Suffix.
    initials: F. M. Last Suffix.
    """
    first = clean_name_part(first_name)
    middle = clean_name_part(middle_name)
    last = clean_name_part(last_name)
    suffix = clean_name_part(suffix)
    preferred = clean_name_part(preferred_name)

    if style == "full":
        if preferred:
            return " ".join(p for p in (preferred, last, suffix) if p)
        return clean_name_part(full_name) or ""

    leading = []
    if style == "initials":
        if first:
            leading.append(_initial(first))
    elif first:
        leading.append(first)

    if middle:
        leading.append(_initial(middle))
    if last:
        leading.append(last)
    if suffix:
        leading.append(suffix)
    return " ".join(p for p in leading if p) or clean_name_part(full_name) or ""


def find_exact_player_duplicates(cursor, organization_id, identity, exclude_player_id=None):
    """Find same-organization records matching every identity field.

    Matching normalizes case and surrounding/internal whitespace only.
    This is a review signal, never a uniqueness rule or automatic merge.
    """
    fields = (
        "full_name", "first_name", "middle_name",
        "last_name", "suffix", "preferred_name",
    )
    clauses = ["organization_id = %s"]
    params = [organization_id]
    for field in fields:
        clauses.append(
            "LOWER(REGEXP_REPLACE(BTRIM(COALESCE(" + field +
            ", '')), '[[:space:]]+', ' ', 'g')) = "
            "LOWER(REGEXP_REPLACE(BTRIM(COALESCE(%s, '')), '[[:space:]]+', ' ', 'g'))"
        )
        params.append(identity.get(field))
    if exclude_player_id is not None:
        clauses.append("id <> %s")
        params.append(exclude_player_id)

    cursor.execute(
        """
        SELECT id, full_name, preferred_name
        FROM players
        WHERE """ + " AND ".join(clauses) + """
        ORDER BY id
        LIMIT 6
        """,
        params,
    )
    return cursor.fetchall()


def confirm_exact_duplicate(parent, duplicates):
    if not duplicates:
        return True

    from PySide6.QtWidgets import QMessageBox
    examples = "\n".join(
        f"Player ID {pid}: {preferred or full}"
        for pid, full, preferred in duplicates
    )
    answer = QMessageBox.question(
        parent,
        "Possible Exact Duplicate",
        "An existing player has the exact same identity information.\n\n"
        f"{examples}\n\n"
        "Duplicate names are allowed. Continue to create a separate player "
        "record anyway?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes

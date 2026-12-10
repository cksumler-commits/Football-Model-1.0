"""Organization-scoped canonical team identity and alternate-name resolution."""

import re
import unicodedata


def normalize_team_name(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    return "".join(character for character in text if character.isalnum())


def resolve_team(cur, organization_id, value, allowed_team_ids=None, include_archived=False):
    """Resolve a canonical name, abbreviation, or verified alias without guessing."""
    key = normalize_team_name(value)
    if not key:
        return {"status": "missing", "team_id": None, "candidates": []}

    restrict_to_allowed = allowed_team_ids is not None
    allowed = list(dict.fromkeys(int(item) for item in (allowed_team_ids or []) if item is not None))
    if restrict_to_allowed and not allowed:
        return {"status": "unmatched", "team_id": None, "candidates": []}
    cur.execute(
        """
        SELECT id
        FROM teams
        WHERE organization_id = %s
          AND (%s OR archived_at IS NULL)
          AND (
              REGEXP_REPLACE(LOWER(name), '[^a-z0-9]', '', 'g') = %s
              OR REGEXP_REPLACE(LOWER(COALESCE(abbreviation, '')), '[^a-z0-9]', '', 'g') = %s
          )
          AND (%s = FALSE OR id = ANY(%s))
        UNION
        SELECT a.team_id
        FROM team_identity_aliases a
        JOIN teams t
          ON t.id = a.team_id
         AND t.organization_id = a.organization_id
        WHERE a.organization_id = %s
          AND a.normalized_value = %s
          AND a.verification_status = 'verified'
          AND (%s OR t.archived_at IS NULL)
          AND (%s = FALSE OR a.team_id = ANY(%s))
        ORDER BY id
        """,
        (
            organization_id, include_archived, key, key,
            restrict_to_allowed, allowed,
            organization_id, key, include_archived,
            restrict_to_allowed, allowed,
        ),
    )
    matches = [row[0] for row in cur.fetchall()]
    if len(matches) == 1:
        return {"status": "matched", "team_id": matches[0], "candidates": matches}
    if len(matches) > 1:
        return {"status": "ambiguous", "team_id": None, "candidates": matches}
    return {"status": "unmatched", "team_id": None, "candidates": []}


def save_team_alias(cur, organization_id, team_id, alias_value, alias_type="nickname"):
    value = str(alias_value or "").strip()
    key = normalize_team_name(value)
    if not key:
        return None
    if alias_type not in {"name", "abbreviation", "nickname", "mascot", "external_id"}:
        raise ValueError("Unsupported team alias type.")

    cur.execute(
        """
        SELECT id
        FROM teams
        WHERE id = %s AND organization_id = %s
        """,
        (team_id, organization_id),
    )
    if cur.fetchone() is None:
        raise ValueError("The selected team does not belong to this organization.")

    cur.execute(
        """
        SELECT id
        FROM teams
        WHERE organization_id = %s
          AND id <> %s
          AND (
              REGEXP_REPLACE(LOWER(name), '[^a-z0-9]', '', 'g') = %s
              OR REGEXP_REPLACE(LOWER(COALESCE(abbreviation, '')), '[^a-z0-9]', '', 'g') = %s
          )
        LIMIT 1
        """,
        (organization_id, team_id, key, key),
    )
    canonical_conflict = cur.fetchone()
    if canonical_conflict:
        raise ValueError(
            f"Team alias '{value}' is already the canonical name or abbreviation of another team."
        )

    cur.execute(
        """
        SELECT team_id
        FROM team_identity_aliases
        WHERE organization_id = %s AND normalized_value = %s
        """,
        (organization_id, key),
    )
    existing = cur.fetchone()
    if existing and existing[0] != team_id:
        raise ValueError(
            f"Team alias '{value}' is already assigned to a different team."
        )

    cur.execute(
        """
        INSERT INTO team_identity_aliases (
            organization_id, team_id, alias_type, alias_value,
            normalized_value, verification_status
        )
        VALUES (%s, %s, %s, %s, %s, 'verified')
        ON CONFLICT (organization_id, normalized_value)
        DO UPDATE SET
            team_id = EXCLUDED.team_id,
            alias_type = EXCLUDED.alias_type,
            alias_value = EXCLUDED.alias_value,
            verification_status = 'verified'
        WHERE team_identity_aliases.team_id = EXCLUDED.team_id
        RETURNING id
        """,
        (organization_id, team_id, alias_type, value, key),
    )
    row = cur.fetchone()
    if row is None:
        raise ValueError(f"Team alias '{value}' conflicts with another team.")
    return row[0]


def detect_team_mentions(text, teams):
    """Return unique teams explicitly named in a source heading/record."""
    source = normalize_team_name(text)
    if not source:
        return []
    matches = set()
    for team in teams:
        for value in (team.get("name"), team.get("abbreviation"), *(team.get("aliases") or [])):
            key = normalize_team_name(value)
            if key and key in source:
                matches.add(team["id"])
                break
    return sorted(matches)

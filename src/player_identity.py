"""
Organization-scoped player identity resolution.

Use this service anywhere source data or a user action needs to associate
a name with an existing player. It intentionally avoids fuzzy auto-merging.
The caller owns the connection/transaction.
"""

import unicodedata


def normalize_player_name(value):
    """Return a punctuation/spacing-insensitive comparison key."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    return "".join(char for char in text if char.isalnum())


def normalize_external_id(value):
    """External identifiers are opaque: trim whitespace, preserve case."""
    return str(value or "").strip()


def _get_player(cur, organization_id, player_id):
    cur.execute(
        """
        SELECT id, full_name, first_name, last_name, archived_at
        FROM players
        WHERE id = %s AND organization_id = %s
        """,
        (player_id, organization_id),
    )
    return cur.fetchone()


def _insert_alias(
    cur,
    organization_id,
    player_id,
    alias_type,
    alias_value,
    verification_status="pending",
    data_source_id=None,
    import_batch_id=None,
    source_record_id=None,
    notes=None,
):
    alias_value = str(alias_value or "").strip()
    normalized_value = (
        normalize_player_name(alias_value)
        if alias_type == "name"
        else normalize_external_id(alias_value)
    )
    if not normalized_value:
        return None

    cur.execute(
        """
        SELECT id
        FROM player_identity_aliases
        WHERE organization_id = %s
          AND player_id = %s
          AND alias_type = %s
          AND normalized_value = %s
          AND data_source_id IS NOT DISTINCT FROM %s
        ORDER BY id
        LIMIT 1
        """,
        (
            organization_id,
            player_id,
            alias_type,
            normalized_value,
            data_source_id,
        ),
    )
    existing = cur.fetchone()
    if existing:
        return existing[0]

    cur.execute(
        """
        INSERT INTO player_identity_aliases (
            organization_id,
            player_id,
            alias_type,
            alias_value,
            normalized_value,
            data_source_id,
            import_batch_id,
            source_record_id,
            verification_status,
            notes
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            organization_id,
            player_id,
            alias_type,
            alias_value,
            normalized_value,
            data_source_id,
            import_batch_id,
            source_record_id,
            verification_status,
            notes,
        ),
    )
    return cur.fetchone()[0]


def record_player_alias(
    cur,
    organization_id,
    player_id,
    alias_value,
    alias_type="name",
    verification_status="pending",
    data_source_id=None,
    import_batch_id=None,
    source_record_id=None,
    notes=None,
):
    """Attach identity evidence to a known player."""
    if alias_type not in {"name", "external_id"}:
        raise ValueError("alias_type must be 'name' or 'external_id'.")
    if verification_status not in {"pending", "verified", "rejected"}:
        raise ValueError("Invalid alias verification status.")
    if alias_type == "external_id" and data_source_id is None:
        raise ValueError("External IDs require a data_source_id.")
    if import_batch_id is not None and data_source_id is None:
        raise ValueError("Import batches require a data_source_id.")
    if source_record_id is not None and data_source_id is None:
        raise ValueError("Source records require a data_source_id.")

    player = _get_player(cur, organization_id, player_id)
    if player is None:
        raise ValueError("Player does not belong to this organization.")

    return _insert_alias(
        cur,
        organization_id,
        player_id,
        alias_type,
        alias_value,
        verification_status,
        data_source_id,
        import_batch_id,
        source_record_id,
        notes,
    )


def resolve_player(
    cur,
    organization_id,
    full_name,
    first_name=None,
    last_name=None,
    external_id=None,
    data_source_id=None,
    import_batch_id=None,
    source_record_id=None,
    create_if_missing=True,
    create_aliases=True,
):
    """
    Resolve an incoming player identity.

    Status values:
      matched, created, ambiguous, archived_review,
      external_id_conflict, missing_name

    Jersey number is intentionally not an identity key.
    Pending aliases are never used to auto-match.
    source_record_id must be an actual database source_records.id.
    """
    source_name = str(full_name or "").strip()
    name_key = normalize_player_name(source_name)
    external_key = normalize_external_id(external_id)

    if import_batch_id is not None and data_source_id is None:
        raise ValueError("Import batches require a data_source_id.")
    if source_record_id is not None and data_source_id is None:
        raise ValueError("Source records require a data_source_id.")
    if external_key and data_source_id is None:
        raise ValueError("External IDs require a data_source_id.")

    if not name_key and not external_key:
        return {
            "status": "missing_name",
            "player_id": None,
            "player": None,
            "candidates": [],
            "reason": "No usable player name or external ID was supplied.",
        }

    # Serialize same-name resolution within one organization. The transaction
    # lock is released automatically when the caller commits or rolls back.
    if name_key:
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
            (f"player-identity-org-{organization_id}", name_key),
        )

    # 1. Verified source-specific external ID.
    if external_key:
        cur.execute(
            """
            SELECT DISTINCT
                p.id, p.full_name, p.first_name, p.last_name, p.archived_at
            FROM player_identity_aliases a
            JOIN players p
              ON p.id = a.player_id
             AND p.organization_id = a.organization_id
            WHERE a.organization_id = %s
              AND a.data_source_id = %s
              AND a.alias_type = 'external_id'
              AND a.normalized_value = %s
              AND a.verification_status = 'verified'
            ORDER BY p.id
            LIMIT 3
            """,
            (organization_id, data_source_id, external_key),
        )
        matches = cur.fetchall()

        if len(matches) > 1:
            return {
                "status": "external_id_conflict",
                "player_id": None,
                "player": None,
                "candidates": matches,
                "reason": "This verified external ID is linked to multiple players.",
            }

        if len(matches) == 1:
            player = matches[0]
            if player[4] is not None:
                return {
                    "status": "archived_review",
                    "player_id": player[0],
                    "player": player,
                    "candidates": [player],
                    "reason": "Verified external ID points to an archived player.",
                }

            if (
                name_key
                and normalize_player_name(player[1]) != name_key
                and create_aliases
            ):
                _insert_alias(
                    cur,
                    organization_id,
                    player[0],
                    "name",
                    source_name,
                    "pending",
                    data_source_id,
                    import_batch_id,
                    source_record_id,
                    "Name received with verified external ID; review spelling.",
                )

            return {
                "status": "matched",
                "player_id": player[0],
                "player": player,
                "candidates": [player],
                "reason": "Matched verified source-specific external ID.",
            }

    # 2. Canonical name match. Include archived records so they cannot be
    # silently duplicated by an import.
    canonical_matches = []
    if name_key:
        cur.execute(
            """
            SELECT id, full_name, first_name, last_name, archived_at
            FROM players
            WHERE organization_id = %s
            ORDER BY id
            """,
            (organization_id,),
        )
        canonical_matches = [
            player for player in cur.fetchall()
            if normalize_player_name(player[1]) == name_key
        ]

    if len(canonical_matches) > 1:
        return {
            "status": "ambiguous",
            "player_id": None,
            "player": None,
            "candidates": canonical_matches,
            "reason": "Multiple player records have the same normalized name.",
        }

    if len(canonical_matches) == 1:
        player = canonical_matches[0]
        if player[4] is not None:
            return {
                "status": "archived_review",
                "player_id": player[0],
                "player": player,
                "candidates": [player],
                "reason": "Exact canonical name match is archived.",
            }

        if external_key and create_aliases:
            _insert_alias(
                cur,
                organization_id,
                player[0],
                "external_id",
                external_key,
                "pending",
                data_source_id,
                import_batch_id,
                source_record_id,
                "External ID observed during import; verify before trusting.",
            )

        return {
            "status": "matched",
            "player_id": player[0],
            "player": player,
            "candidates": [player],
            "reason": "Matched exact normalized canonical name.",
        }

    # 3. Verified name alias. Pending aliases are evidence only, not authority.
    if name_key:
        cur.execute(
            """
            SELECT DISTINCT
                p.id, p.full_name, p.first_name, p.last_name, p.archived_at
            FROM player_identity_aliases a
            JOIN players p
              ON p.id = a.player_id
             AND p.organization_id = a.organization_id
            WHERE a.organization_id = %s
              AND a.alias_type = 'name'
              AND a.normalized_value = %s
              AND a.verification_status = 'verified'
            ORDER BY p.id
            LIMIT 3
            """,
            (organization_id, name_key),
        )
        alias_matches = cur.fetchall()

        if len(alias_matches) > 1:
            return {
                "status": "ambiguous",
                "player_id": None,
                "player": None,
                "candidates": alias_matches,
                "reason": "Verified name alias is linked to multiple players.",
            }

        if len(alias_matches) == 1:
            player = alias_matches[0]
            if player[4] is not None:
                return {
                    "status": "archived_review",
                    "player_id": player[0],
                    "player": player,
                    "candidates": [player],
                    "reason": "Verified name alias points to an archived player.",
                }

            if external_key and create_aliases:
                _insert_alias(
                    cur,
                    organization_id,
                    player[0],
                    "external_id",
                    external_key,
                    "pending",
                    data_source_id,
                    import_batch_id,
                    source_record_id,
                    "External ID observed during import; verify before trusting.",
                )

            return {
                "status": "matched",
                "player_id": player[0],
                "player": player,
                "candidates": [player],
                "reason": "Matched verified player name alias.",
            }

    if not create_if_missing or not source_name:
        return {
            "status": "missing_name",
            "player_id": None,
            "player": None,
            "candidates": [],
            "reason": "No credible existing player identity was found.",
        }

    cur.execute(
        """
        INSERT INTO players (
            organization_id, full_name, first_name, last_name
        )
        VALUES (%s, %s, %s, %s)
        RETURNING id, full_name, first_name, last_name, archived_at
        """,
        (
            organization_id,
            source_name,
            str(first_name or "").strip() or None,
            str(last_name or "").strip() or None,
        ),
    )
    player = cur.fetchone()

    if external_key and create_aliases:
        _insert_alias(
            cur,
            organization_id,
            player[0],
            "external_id",
            external_key,
            "pending",
            data_source_id,
            import_batch_id,
            source_record_id,
            "External ID first observed during player creation; verify.",
        )

    return {
        "status": "created",
        "player_id": player[0],
        "player": player,
        "candidates": [],
        "reason": "Created a new organization-level player identity.",
    }

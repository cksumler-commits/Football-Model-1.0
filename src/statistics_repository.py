"""Database access for global and organization-specific football stat definitions.

Stat values remain in player_stat_credits and team_game_stat_records. This
module deliberately does not create one physical SQL column per statistic.
"""

import re

from football_stat_catalog import ALL_STATS


_STAT_CODE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_ALLOWED_SCOPES = {"player", "team"}
_ALLOWED_AGGREGATIONS = {"sum", "max", "min", "average", "ratio", "weighted"}


def _definition_values(stat, display_order):
    return (
        stat.code,
        stat.label,
        stat.category,
        stat.scope,
        stat.unit,
        stat.aggregation,
        bool(stat.derived),
        int(display_order),
        stat.description or None,
    )


def seed_global_stat_catalog(connection):
    """Idempotently insert/update the built-in catalog as shared definitions.

    This function expects the additive stat_definitions metadata migration to
    have been applied. It never modifies statistical credit/record tables.
    """
    sql = """
        INSERT INTO stat_definitions (
            organization_id, stat_code, stat_name, category, scope, unit,
            aggregation_method, is_derived, display_order, description,
            is_active
        )
        VALUES (NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)
        ON CONFLICT (stat_code) WHERE organization_id IS NULL
        DO UPDATE SET
            stat_name = EXCLUDED.stat_name,
            category = EXCLUDED.category,
            scope = EXCLUDED.scope,
            unit = EXCLUDED.unit,
            aggregation_method = EXCLUDED.aggregation_method,
            is_derived = EXCLUDED.is_derived,
            display_order = EXCLUDED.display_order,
            description = EXCLUDED.description,
            is_active = TRUE,
            updated_at = CURRENT_TIMESTAMP
    """
    rows = [
        _definition_values(stat, position)
        for position, stat in enumerate(ALL_STATS, start=1)
    ]
    with connection.cursor() as cursor:
        cursor.executemany(sql, rows)
    return len(rows)


def create_custom_stat_definition(
    connection,
    organization_id,
    stat_code,
    stat_name,
    category,
    scope,
    unit="count",
    aggregation_method="sum",
    is_derived=False,
    description=None,
    display_order=0,
):
    """Create or update one organization's custom definition.

    Custom codes are organization-scoped. A custom definition never overwrites
    a global definition or another organization's definition.
    """
    code = str(stat_code or "").strip().lower()
    name = str(stat_name or "").strip()
    category = str(category or "").strip()
    scope = str(scope or "").strip().lower()
    aggregation = str(aggregation_method or "").strip().lower()

    if not _STAT_CODE.fullmatch(code):
        raise ValueError(
            "Stat code must start with a letter and contain only lowercase "
            "letters, numbers, and underscores (2-64 characters)."
        )
    if not name or not category:
        raise ValueError("Stat name and category are required.")
    if scope not in _ALLOWED_SCOPES:
        raise ValueError("Stat scope must be 'player' or 'team'.")
    if aggregation not in _ALLOWED_AGGREGATIONS:
        raise ValueError("Unsupported aggregation method.")

    sql = """
        INSERT INTO stat_definitions (
            organization_id, stat_code, stat_name, category, scope, unit,
            aggregation_method, is_derived, display_order, description,
            is_active
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)
        ON CONFLICT (organization_id, stat_code)
            WHERE organization_id IS NOT NULL
        DO UPDATE SET
            stat_name = EXCLUDED.stat_name,
            category = EXCLUDED.category,
            scope = EXCLUDED.scope,
            unit = EXCLUDED.unit,
            aggregation_method = EXCLUDED.aggregation_method,
            is_derived = EXCLUDED.is_derived,
            display_order = EXCLUDED.display_order,
            description = EXCLUDED.description,
            is_active = TRUE,
            updated_at = CURRENT_TIMESTAMP
        RETURNING id
    """
    with connection.cursor() as cursor:
        cursor.execute(
            sql,
            (
                organization_id,
                code,
                name,
                category,
                scope,
                unit,
                aggregation,
                bool(is_derived),
                int(display_order),
                description,
            ),
        )
        return cursor.fetchone()[0]


def set_custom_stat_active(
    connection,
    organization_id,
    stat_code,
    is_active,
):
    """Activate or deactivate one organization-owned custom stat definition."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE stat_definitions
            SET is_active = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE organization_id = %s
              AND stat_code = %s
            """,
            (bool(is_active), organization_id, str(stat_code).strip().lower()),
        )
        if cursor.rowcount != 1:
            raise ValueError("The organization-specific statistic was not found.")
    return True


def load_stat_definitions(
    connection,
    organization_id,
    scope,
    include_derived=False,
    include_inactive=False,
):
    """Load shared definitions plus the selected organization's custom stats."""
    if scope not in _ALLOWED_SCOPES:
        raise ValueError("Stat scope must be 'player' or 'team'.")

    sql = """
        WITH candidates AS (
            SELECT
                id, organization_id, stat_code, stat_name, category, scope,
                unit, aggregation_method, is_derived, display_order,
                description,
                ROW_NUMBER() OVER (
                    PARTITION BY stat_code
                    ORDER BY
                        CASE WHEN organization_id = %s THEN 0 ELSE 1 END,
                        id
                ) AS preference
            FROM stat_definitions
            WHERE (organization_id IS NULL OR organization_id = %s)
              AND scope = %s
    """
    params = [organization_id, organization_id, scope]
    if not include_derived:
        sql += " AND is_derived = FALSE"
    if not include_inactive:
        sql += " AND is_active = TRUE"
    sql += """
        )
        SELECT
            id, organization_id, stat_code, stat_name, category, scope,
            unit, aggregation_method, is_derived, display_order, description
        FROM candidates
        WHERE preference = 1
        ORDER BY display_order, category, stat_name
    """
    with connection.cursor() as cursor:
        cursor.execute(sql, tuple(params))
        return cursor.fetchall()

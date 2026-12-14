"""Shared validation and persistence for organization custom-field definitions.

Roster membership values retain their existing, provenance-aware tables. This
module establishes one definition contract that can be consumed by roster,
team, game, and play workflows without mixing custom fields with statistics.
"""

import hashlib
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit


FIELD_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
INTEGER_PATTERN = re.compile(r"^[+-]?\d+$")

ALLOWED_SCOPES = {
    "player",          # Seasonal player roster membership (legacy scope).
    "staff",           # Seasonal staff roster membership (legacy scope).
    "both",            # Both seasonal roster membership types (legacy scope).
    "player_identity",
    "staff_identity",
    "team",
    "game",
    "play",
}

DATA_TYPE_ALIASES = {
    "text": "text",
    "string": "text",
    "str": "text",
    "varchar": "text",
    "char": "text",
    "short_text": "text",
    "long_text": "long_text",
    "memo": "long_text",
    "textarea": "long_text",
    "number": "number",       # Retained for compatibility with existing fields.
    "numeric": "decimal",
    "float": "decimal",
    "double": "decimal",
    "real": "decimal",
    "decimal": "decimal",
    "integer": "integer",
    "int": "integer",
    "whole_number": "integer",
    "boolean": "boolean",
    "bool": "boolean",
    "yes_no": "boolean",
    "yes/no": "boolean",
    "checkbox": "boolean",
    "dropdown": "dropdown",
    "choice": "dropdown",
    "select": "dropdown",
    "single_select": "dropdown",
    "multi_select": "multi_select",
    "multiselect": "multi_select",
    "multi": "multi_select",
    "multiple": "multi_select",
    "multiple_values": "multi_select",
    "tags": "multi_select",
    "date": "date",
    "calendar": "date",
    "url": "url",
    "link": "url",
    "uri": "url",
}

SUPPORTED_DATA_TYPES = {
    "text", "long_text", "number", "integer", "decimal",
    "boolean", "dropdown", "multi_select", "date", "url",
}


def normalize_custom_field_data_type(value):
    """Return a canonical supported type; reject unknown types instead of guessing."""
    key = re.sub(r"[\s-]+", "_", str(value or "text").strip().casefold())
    try:
        return DATA_TYPE_ALIASES[key]
    except KeyError as error:
        raise ValueError(f"Unsupported custom-field data type: {value!r}") from error


def make_custom_field_key(display_name):
    """Create a stable, readable field key from a display name."""
    label = str(display_name or "").strip().casefold()
    key = re.sub(r"[^a-z0-9]+", "_", label).strip("_")
    if not key:
        raise ValueError("A custom field needs a display name containing letters or numbers.")
    if not key[0].isalpha():
        key = f"field_{key}"
    return key[:64].rstrip("_")


def normalize_custom_field_options(options):
    """Normalize option strings/objects and reject blank or duplicate values."""
    if options is None:
        options = []
    if not isinstance(options, (list, tuple)):
        raise ValueError("Custom-field options must be a list.")

    normalized = []
    seen = set()
    for option in options:
        if isinstance(option, str):
            value = option.strip()
            label = value
            active = True
        elif isinstance(option, dict):
            value = str(option.get("value", option.get("label", "")) or "").strip()
            label = str(option.get("label", value) or "").strip()
            active = bool(option.get("is_active", True))
        else:
            raise ValueError("Each custom-field option must be text or an option object.")

        if not value or not label:
            raise ValueError("Custom-field option values and labels cannot be blank.")
        key = value.casefold()
        if key in seen:
            raise ValueError(f"Duplicate custom-field option value: {value}")
        seen.add(key)
        normalized.append({
            "value": value,
            "label": label,
            "is_active": active,
        })
    return normalized


def validate_custom_field_value(field, value):
    """Validate and serialize one value according to its field definition."""
    field = field or {}
    data_type = normalize_custom_field_data_type(field.get("data_type", "text"))
    required = bool(field.get("is_required", False))

    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValueError(f"{field.get('display_name', 'This field')} is required.")
        return None

    options = normalize_custom_field_options(field.get("options") or [])
    if data_type in {"text", "long_text"}:
        return str(value).strip()

    if data_type == "integer":
        candidate = str(value).strip()
        if not INTEGER_PATTERN.fullmatch(candidate):
            raise ValueError("Enter a whole number.")
        return str(int(candidate))

    if data_type in {"number", "decimal"}:
        try:
            number = Decimal(str(value).strip())
        except (InvalidOperation, ValueError):
            raise ValueError("Enter a valid number.") from None
        if not number.is_finite():
            raise ValueError("Enter a finite number.")
        return format(number.normalize(), "f")

    if data_type == "boolean":
        if isinstance(value, bool):
            return "true" if value else "false"
        normalized = str(value).strip().casefold()
        if normalized in {"true", "yes", "1"}:
            return "true"
        if normalized in {"false", "no", "0"}:
            return "false"
        raise ValueError("Choose yes or no.")

    if data_type == "date":
        try:
            return date.fromisoformat(str(value).strip()).isoformat()
        except ValueError:
            raise ValueError("Enter a date in YYYY-MM-DD format.") from None

    if data_type == "url":
        candidate = str(value).strip()
        parsed = urlsplit(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Enter a valid http:// or https:// URL.")
        return candidate

    option_values = {
        option["value"]
        for option in options
        if option["is_active"]
    }
    if data_type == "dropdown":
        candidate = str(value).strip()
        if candidate not in option_values:
            raise ValueError("Choose an active option from this field's list.")
        return candidate

    if data_type == "multi_select":
        if isinstance(value, str):
            try:
                selected = json.loads(value)
            except json.JSONDecodeError:
                selected = [part.strip() for part in value.split(",") if part.strip()]
        else:
            selected = list(value)
        if not isinstance(selected, list):
            raise ValueError("Choose one or more valid options.")
        if not selected:
            if required:
                raise ValueError(
                    f"{field.get('display_name', 'This field')} is required."
                )
            return None
        selected = [str(item).strip() for item in selected]
        if len(selected) != len(set(selected)):
            raise ValueError("A multi-select value cannot contain duplicates.")
        invalid = [item for item in selected if item not in option_values]
        if invalid:
            raise ValueError(f"Unknown or inactive option: {invalid[0]}")
        return json.dumps(selected, ensure_ascii=False)

    raise ValueError(f"Unsupported custom-field data type: {data_type}")


def _normalize_definition(
    field_key,
    display_name,
    applies_to,
    data_type,
    description=None,
    is_required=False,
    default_value=None,
    options=None,
    section_name="General",
    display_order=0,
):
    key = str(field_key or "").strip().casefold()
    name = str(display_name or "").strip()
    scope = str(applies_to or "").strip().casefold()
    if not FIELD_KEY_PATTERN.fullmatch(key):
        raise ValueError("Field key must start with a letter and contain only lowercase letters, numbers, and underscores.")
    if not name:
        raise ValueError("Custom field display name is required.")
    if len(name) > 120:
        raise ValueError("Custom field display name cannot exceed 120 characters.")
    if scope not in ALLOWED_SCOPES:
        raise ValueError(f"Unsupported custom-field record scope: {applies_to!r}")
    normalized_type = normalize_custom_field_data_type(data_type)
    normalized_options = normalize_custom_field_options(options)
    if normalized_type not in {"dropdown", "multi_select"} and normalized_options:
        raise ValueError("Only dropdown and multi-select fields can define options.")
    order = int(display_order)
    if order < 0:
        raise ValueError("Display order cannot be negative.")

    definition = {
        "field_key": key,
        "display_name": name,
        "applies_to": scope,
        "data_type": normalized_type,
        "description": str(description or "").strip() or None,
        "is_required": bool(is_required),
        "default_value": None if default_value is None else str(default_value),
        "options": normalized_options,
        "section_name": str(section_name or "General").strip() or "General",
        "display_order": order,
    }
    if definition["default_value"] is not None:
        # Validate defaults using the same rules as entered values.
        validate_custom_field_value(
            {**definition, "is_required": False},
            definition["default_value"],
        )
    return definition


def create_custom_field_definition(
    connection,
    organization_id,
    field_key,
    display_name,
    applies_to,
    data_type="text",
    description=None,
    is_required=False,
    default_value=None,
    options=None,
    section_name="General",
    display_order=0,
):
    """Create one organization-owned definition without overwriting an existing field."""
    try:
        org_id = int(organization_id)
    except (TypeError, ValueError):
        raise ValueError("A valid organization is required.") from None
    if org_id <= 0:
        raise ValueError("A valid organization is required.")

    definition = _normalize_definition(
        field_key, display_name, applies_to, data_type, description,
        is_required, default_value, options, section_name, display_order,
    )
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO organization_roster_custom_fields (
                organization_id, field_key, display_name, data_type, applies_to,
                description, is_required, default_value, options, section_name,
                display_order
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
            ON CONFLICT (organization_id, field_key) DO NOTHING
            RETURNING id
            """,
            (
                org_id,
                definition["field_key"],
                definition["display_name"],
                definition["data_type"],
                definition["applies_to"],
                definition["description"],
                definition["is_required"],
                definition["default_value"],
                json.dumps(definition["options"], ensure_ascii=False),
                definition["section_name"],
                definition["display_order"],
            ),
        )
        row = cursor.fetchone()
    if row is None:
        raise ValueError(
            "A custom field with this key already exists in this organization. "
            "Load the existing field instead of replacing its definition."
        )
    return row[0]


def load_custom_field_definitions(
    connection,
    organization_id,
    applies_to=None,
    include_inactive=False,
):
    """Load definitions for one organization, optionally including shared roster fields."""
    if applies_to is not None and applies_to not in ALLOWED_SCOPES:
        raise ValueError(f"Unsupported custom-field record scope: {applies_to!r}")

    sql = """
        SELECT
            id, field_key, display_name, data_type, applies_to,
            description, is_required, default_value, options,
            section_name, display_order, is_active
        FROM organization_roster_custom_fields
        WHERE organization_id = %s
    """
    params = [int(organization_id)]
    if applies_to in {"player", "staff"}:
        sql += " AND applies_to IN (%s, 'both')"
        params.append(applies_to)
    elif applies_to is not None:
        sql += " AND applies_to = %s"
        params.append(applies_to)
    if not include_inactive:
        sql += " AND is_active = TRUE"
    sql += " ORDER BY display_order, section_name, display_name, id"

    with connection.cursor() as cursor:
        cursor.execute(sql, tuple(params))
        rows = cursor.fetchall()

    fields = []
    for row in rows:
        values = list(row)
        options = values[8]
        if isinstance(options, str):
            options = json.loads(options)
        values[8] = normalize_custom_field_options(options or [])
        fields.append({
            "id": values[0],
            "field_key": values[1],
            "display_name": values[2],
            "data_type": values[3],
            "applies_to": values[4],
            "description": values[5],
            "is_required": values[6],
            "default_value": values[7],
            "options": values[8],
            "section_name": values[9],
            "display_order": values[10],
            "is_active": values[11],
        })
    return fields


def set_custom_field_active(connection, organization_id, field_id, is_active):
    """Deactivate/reactivate a field without deleting its stored values."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE organization_roster_custom_fields
            SET is_active = %s, updated_at = CURRENT_TIMESTAMP
            WHERE organization_id = %s AND id = %s
            """,
            (bool(is_active), int(organization_id), int(field_id)),
        )
        if cursor.rowcount != 1:
            raise ValueError("The organization custom field was not found.")
    return True


def ensure_import_custom_field_definition(
    cursor,
    organization_id,
    display_name,
    data_type="text",
    applies_to="both",
    record_scope=None,
):
    """Create an imported field once; never let a later import redefine it."""
    name = str(display_name or "").strip()
    if not name:
        raise ValueError("Imported custom-field display name cannot be blank.")
    normalized_type = normalize_custom_field_data_type(data_type)
    base_key = make_custom_field_key(name)
    key = base_key

    cursor.execute(
        """
        SELECT id, display_name, applies_to
        FROM organization_roster_custom_fields
        WHERE organization_id = %s AND field_key = %s
        """,
        (organization_id, key),
    )
    existing = cursor.fetchone()
    if existing and str(existing[1]).casefold() != name.casefold():
        suffix = hashlib.sha256(name.casefold().encode("utf-8")).hexdigest()[:8]
        key = f"{base_key[:55].rstrip('_')}_{suffix}"
        cursor.execute(
            """
            SELECT id, display_name, applies_to
            FROM organization_roster_custom_fields
            WHERE organization_id = %s AND field_key = %s
            """,
            (organization_id, key),
        )
        existing = cursor.fetchone()

    if existing:
        field_id, existing_name, existing_scope = existing
        if str(existing_name).casefold() != name.casefold():
            raise ValueError("Could not create a unique key for this custom field.")
        expected_scope = str(record_scope or applies_to).strip().casefold()
        compatible = (
            existing_scope in {expected_scope, "both"}
            if expected_scope in {"player", "staff"}
            else existing_scope in {applies_to, "both"}
        )
        if not compatible:
            raise ValueError(
                f"Custom field {name!r} already exists for a different record type."
            )
        return field_id

    cursor.execute(
        """
        INSERT INTO organization_roster_custom_fields (
            organization_id, field_key, display_name, data_type, applies_to
        )
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (organization_id, field_key) DO NOTHING
        RETURNING id
        """,
        (organization_id, key, name, normalized_type, applies_to),
    )
    inserted = cursor.fetchone()
    if inserted:
        return inserted[0]

    # A concurrent import may have inserted the same definition after our
    # initial lookup. Read it back, but never update its configured metadata.
    cursor.execute(
        """
        SELECT id, display_name, applies_to
        FROM organization_roster_custom_fields
        WHERE organization_id = %s AND field_key = %s
        """,
        (organization_id, key),
    )
    existing = cursor.fetchone()
    if not existing or str(existing[1]).casefold() != name.casefold():
        raise ValueError("The imported custom field conflicts with an existing field.")
    expected_scope = str(record_scope or applies_to).strip().casefold()
    compatible = (
        existing[2] in {expected_scope, "both"}
        if expected_scope in {"player", "staff"}
        else existing[2] in {applies_to, "both"}
    )
    if not compatible:
        raise ValueError("The imported custom field belongs to a different record type.")
    return existing[0]


ENTITY_VALUE_TABLES = {
    "player_identity": ("organization_player_custom_field_values", "player_id"),
    "staff_identity": ("organization_staff_custom_field_values", "staff_id"),
    "team": ("organization_team_custom_field_values", "team_id"),
    "game": ("organization_game_custom_field_values", "game_id"),
    "play": ("organization_play_custom_field_values", "play_id"),
}

ENTITY_TABLES = {
    "player_identity": ("players", "id"),
    "staff_identity": ("staff", "id"),
    "team": ("teams", "id"),
    "game": ("games", "id"),
    "play": ("plays", "id"),
}

ROSTER_VALUE_TABLES = {
    "player": (
        "roster_membership_custom_field_values",
        "membership_id",
        "roster_memberships",
    ),
    "staff": (
        "roster_staff_custom_field_values",
        "staff_membership_id",
        "roster_staff_memberships",
    ),
}


def _deserialize_custom_field_value(data_type, value):
    """Return a useful Python value while tolerating legacy malformed values."""
    if value is None:
        return None
    try:
        normalized_type = normalize_custom_field_data_type(data_type)
        if normalized_type == "integer":
            return int(value)
        if normalized_type in {"number", "decimal"}:
            return Decimal(str(value))
        if normalized_type == "boolean":
            normalized = str(value).strip().casefold()
            if normalized in {"true", "yes", "1"}:
                return True
            if normalized in {"false", "no", "0"}:
                return False
            return value
        if normalized_type == "multi_select":
            decoded = json.loads(value) if isinstance(value, str) else value
            return decoded if isinstance(decoded, list) else value
    except (ValueError, TypeError, InvalidOperation, json.JSONDecodeError):
        return value
    return value


def _field_applies_to_record(field_scope, record_type):
    if record_type in {"player", "staff"}:
        return field_scope in {record_type, "both"}
    return field_scope == record_type


def save_custom_field_value(
    connection,
    organization_id,
    record_type,
    record_id,
    field_id,
    value,
    source_type="manual",
    source_reference=None,
):
    """Validate and save a field value against its correctly scoped record."""
    record_type = str(record_type or "").strip().casefold()
    if record_type not in set(ENTITY_VALUE_TABLES) | set(ROSTER_VALUE_TABLES):
        raise ValueError(f"Unsupported custom-field record type: {record_type!r}")

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT
                id, display_name, data_type, applies_to, is_required,
                default_value, options, is_active
            FROM organization_roster_custom_fields
            WHERE organization_id = %s AND id = %s
            """,
            (int(organization_id), int(field_id)),
        )
        row = cursor.fetchone()
        if row is None:
            raise ValueError("The custom field does not belong to this organization.")

        field = {
            "id": row[0],
            "display_name": row[1],
            "data_type": row[2],
            "applies_to": row[3],
            "is_required": row[4],
            "default_value": row[5],
            "options": row[6] if row[6] is not None else [],
        }
        if isinstance(field["options"], str):
            field["options"] = json.loads(field["options"])
        if not row[7]:
            raise ValueError("This custom field is inactive and cannot be edited.")
        if not _field_applies_to_record(field["applies_to"], record_type):
            raise ValueError(
                f"This field applies to {field['applies_to']}, not {record_type} records."
            )

        stored_value = validate_custom_field_value(field, value)

        if record_type in ENTITY_TABLES:
            entity_table, entity_id_column = ENTITY_TABLES[record_type]
            cursor.execute(
                f"SELECT 1 FROM {entity_table} "
                f"WHERE organization_id = %s AND {entity_id_column} = %s",
                (int(organization_id), int(record_id)),
            )
            if cursor.fetchone() is None:
                raise ValueError(f"The {record_type} record was not found.")

        if record_type in ROSTER_VALUE_TABLES:
            value_table, entity_column, parent_table = ROSTER_VALUE_TABLES[record_type]
            cursor.execute(
                f"""
                SELECT roster_id
                FROM {parent_table}
                WHERE organization_id = %s AND id = %s
                """,
                (int(organization_id), int(record_id)),
            )
            parent = cursor.fetchone()
            if parent is None:
                raise ValueError(f"The {record_type} roster record was not found.")
            roster_id = parent[0]
            if stored_value is None:
                cursor.execute(
                    f"""
                    DELETE FROM {value_table}
                    WHERE organization_id = %s AND {entity_column} = %s
                      AND field_id = %s
                    """,
                    (int(organization_id), int(record_id), int(field_id)),
                )
                return None
            cursor.execute(
                f"""
                INSERT INTO {value_table} (
                    organization_id, roster_id, {entity_column}, field_id,
                    field_value, source_type, source_reference
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT ({entity_column}, field_id)
                DO UPDATE SET
                    field_value = EXCLUDED.field_value,
                    source_type = EXCLUDED.source_type,
                    source_reference = EXCLUDED.source_reference,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    int(organization_id), roster_id, int(record_id), int(field_id),
                    stored_value, str(source_type or "manual"), source_reference,
                ),
            )
            return stored_value

        value_table, entity_column = ENTITY_VALUE_TABLES[record_type]
        if stored_value is None:
            cursor.execute(
                f"""
                DELETE FROM {value_table}
                WHERE organization_id = %s AND {entity_column} = %s
                  AND field_id = %s
                """,
                (int(organization_id), int(record_id), int(field_id)),
            )
            return None
        cursor.execute(
            f"""
            INSERT INTO {value_table} (
                organization_id, {entity_column}, field_id, field_value,
                source_type, source_reference
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (organization_id, {entity_column}, field_id)
            DO UPDATE SET
                field_value = EXCLUDED.field_value,
                source_type = EXCLUDED.source_type,
                source_reference = EXCLUDED.source_reference,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                int(organization_id), int(record_id), int(field_id), stored_value,
                str(source_type or "manual"), source_reference,
            ),
        )
        return stored_value


def load_custom_field_values(connection, organization_id, record_type, record_id):
    """Load typed custom values, including values for fields later deactivated."""
    record_type = str(record_type or "").strip().casefold()
    if record_type in ROSTER_VALUE_TABLES:
        value_table, entity_column, _parent_table = ROSTER_VALUE_TABLES[record_type]
    elif record_type in ENTITY_VALUE_TABLES:
        value_table, entity_column = ENTITY_VALUE_TABLES[record_type]
    else:
        raise ValueError(f"Unsupported custom-field record type: {record_type!r}")

    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT v.field_id, v.field_value, d.data_type
            FROM {value_table} v
            JOIN organization_roster_custom_fields d
              ON d.id = v.field_id
             AND d.organization_id = v.organization_id
            WHERE v.organization_id = %s AND v.{entity_column} = %s
            """,
            (int(organization_id), int(record_id)),
        )
        rows = cursor.fetchall()

    return {
        field_id: _deserialize_custom_field_value(data_type, value)
        for field_id, value, data_type in rows
    }


def merge_custom_field_options(existing_options, proposed_options):
    """Retain removed options as inactive so saved historical values stay readable."""
    existing = normalize_custom_field_options(existing_options or [])
    proposed = normalize_custom_field_options(proposed_options or [])
    proposed_by_key = {item["value"].casefold(): item for item in proposed}
    existing_keys = set()
    merged = []

    for previous in existing:
        key = previous["value"].casefold()
        existing_keys.add(key)
        replacement = proposed_by_key.get(key)
        if replacement is not None:
            merged.append(replacement)
        else:
            merged.append({
                **previous,
                "is_active": False,
            })

    for option in proposed:
        if option["value"].casefold() not in existing_keys:
            merged.append(option)
    return merged


def update_custom_field_definition(
    connection,
    organization_id,
    field_id,
    display_name,
    description=None,
    is_required=False,
    default_value=None,
    options=None,
    section_name="General",
    display_order=0,
):
    """Update editable metadata while keeping field identity, scope, and type stable.

    Field keys, record scopes, and data types are deliberately immutable here.
    Type changes need a separate conversion workflow once stored values exist.
    Removed choice options are retained as inactive instead of being deleted.
    """
    name = str(display_name or "").strip()
    if not name:
        raise ValueError("Custom field display name is required.")
    if len(name) > 120:
        raise ValueError("Custom field display name cannot exceed 120 characters.")
    order = int(display_order)
    if order < 0:
        raise ValueError("Display order cannot be negative.")

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT data_type, options
            FROM organization_roster_custom_fields
            WHERE organization_id = %s AND id = %s
            """,
            (int(organization_id), int(field_id)),
        )
        row = cursor.fetchone()
        if row is None:
            raise ValueError("The organization custom field was not found.")

        data_type, existing_options = row
        if isinstance(existing_options, str):
            existing_options = json.loads(existing_options)
        if data_type in {"dropdown", "multi_select"}:
            merged_options = merge_custom_field_options(
                existing_options or [],
                existing_options if options is None else options,
            )
        else:
            if options:
                raise ValueError("Only dropdown and multi-select fields can define options.")
            merged_options = []

        normalized_default = (
            None if default_value is None else str(default_value)
        )
        if normalized_default is not None:
            validate_custom_field_value(
                {
                    "display_name": name,
                    "data_type": data_type,
                    "is_required": False,
                    "options": merged_options,
                },
                normalized_default,
            )

        cursor.execute(
            """
            UPDATE organization_roster_custom_fields
            SET display_name = %s,
                description = %s,
                is_required = %s,
                default_value = %s,
                options = %s::jsonb,
                section_name = %s,
                display_order = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE organization_id = %s AND id = %s
            """,
            (
                name,
                str(description or "").strip() or None,
                bool(is_required),
                normalized_default,
                json.dumps(merged_options, ensure_ascii=False),
                str(section_name or "General").strip() or "General",
                order,
                int(organization_id),
                int(field_id),
            ),
        )
    return int(field_id)

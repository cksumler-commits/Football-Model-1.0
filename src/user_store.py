try:
    from .auth import hash_password, verify_password
    from .database import get_connection
except ImportError:
    from auth import hash_password, verify_password
    from database import get_connection


def create_user(username, password):
    username = username.strip()

    if not username:
        raise ValueError("Username cannot be empty.")

    if len(username) > 50:
        raise ValueError("Username cannot exceed 50 characters.")

    if not password or len(password) < 12:
        raise ValueError("Password must be at least 12 characters.")

    password_hash = hash_password(password)
    organization_name = f"{username}'s Private Organization"

    try:
        # All three inserts belong to one transaction.
        with get_connection() as conn:
            with conn.cursor() as cur:
                # 1. Create the account.
                cur.execute(
                    """
                    INSERT INTO app_users (username, password_hash)
                    VALUES (%s, %s)
                    RETURNING id
                    """,
                    (username, password_hash),
                )
                user_id = cur.fetchone()[0]

                # 2. Create this user's private organization.
                cur.execute(
                    """
                    INSERT INTO organizations (name)
                    VALUES (%s)
                    RETURNING id
                    """,
                    (organization_name,),
                )
                organization_id = cur.fetchone()[0]

                # 3. Make the user the owner of that organization.
                cur.execute(
                    """
                    INSERT INTO organization_members
                        (organization_id, user_id, role, membership_status)
                    VALUES (%s, %s, %s, 'active')
                    """,
                    (organization_id, user_id, "owner"),
                )
                cur.execute(
                    """
                    INSERT INTO organization_membership_events (
                        organization_id, user_id, actor_user_id,
                        event_type, previous_role, new_role, notes
                    )
                    VALUES (%s, %s, %s, 'joined', NULL, 'owner', %s)
                    """,
                    (organization_id, user_id, user_id, "Private organization created with its owner."),
                )

        return user_id

    except Exception as error:
        # PostgreSQL unique-constraint violation.
        if getattr(error, "sqlstate", None) == "23505":
            constraint = getattr(error, "diag", None)
            constraint_name = (
                getattr(constraint, "constraint_name", None)
                if constraint is not None
                else None
            )

            if constraint_name == "app_users_username_lower_unique":
                raise ValueError(
                    "That username already exists."
                ) from error

        raise


def authenticate_user(username, password):
    username = username.strip()

    if not username or not password:
        return None

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    u.id,
                    u.username,
                    u.password_hash,
                    m.organization_id
                FROM app_users AS u
                JOIN organization_members AS m
                    ON m.user_id = u.id
                WHERE LOWER(u.username) = LOWER(%s)
                  AND m.membership_status = 'active'
                """,
                (username,),
            )
            user = cur.fetchone()

    if user is None:
        return None

    user_id, stored_username, stored_hash, organization_id = user

    if not verify_password(password, stored_hash):
        return None

    return {
        "id": user_id,
        "username": stored_username,
        "organization_id": organization_id,
    }


def _require_organization_manager(cur, organization_id, actor_user_id):
    if actor_user_id is None:
        raise ValueError("An authenticated organization manager is required.")
    cur.execute(
        """
        SELECT role
        FROM organization_members
        WHERE organization_id = %s
          AND user_id = %s
          AND membership_status = 'active'
        FOR UPDATE
        """,
        (organization_id, actor_user_id),
    )
    row = cur.fetchone()
    if row is None or row[0] not in {"owner", "admin"}:
        raise PermissionError(
            "Only an active organization owner or admin can manage membership."
        )
    return row[0]


def list_active_organization_members(organization_id):
    """Return active members without exposing password or account secrets."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    m.user_id,
                    u.username,
                    m.role,
                    m.joined_at
                FROM organization_members m
                JOIN app_users u ON u.id = m.user_id
                WHERE m.organization_id = %s
                  AND m.membership_status = 'active'
                ORDER BY
                    CASE m.role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END,
                    LOWER(u.username)
                """,
                (organization_id,),
            )
            return cur.fetchall()


def add_organization_member(
    organization_id,
    user_id,
    role="member",
    actor_user_id=None,
):
    """Add or reinstate an account without creating/deleting the account itself."""
    if role not in {"admin", "member"}:
        raise ValueError(
            "New memberships must be member or admin. Ownership changes "
            "must use the ownership-transfer operation."
        )

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                _require_organization_manager(cur, organization_id, actor_user_id)
                cur.execute(
                    """
                    SELECT role, membership_status
                    FROM organization_members
                    WHERE organization_id = %s AND user_id = %s
                    FOR UPDATE
                    """,
                    (organization_id, user_id),
                )
                previous = cur.fetchone()
                previous_role = previous[0] if previous else None
                previous_status = previous[1] if previous else None
                if previous_status == "active" and previous_role == role:
                    return

                cur.execute(
                    """
                    INSERT INTO organization_members (
                        organization_id, user_id, role, membership_status,
                        joined_at, ended_at, status_notes
                    )
                    VALUES (%s, %s, %s, 'active', CURRENT_TIMESTAMP, NULL, NULL)
                    ON CONFLICT (organization_id, user_id)
                    DO UPDATE SET
                        role = EXCLUDED.role,
                        membership_status = 'active',
                        joined_at = CURRENT_TIMESTAMP,
                        ended_at = NULL,
                        status_notes = NULL
                    """,
                    (organization_id, user_id, role),
                )
                if previous_status == "active":
                    event_type = "role_changed"
                elif previous_status in {"removed", "suspended"}:
                    event_type = "reinstated"
                else:
                    event_type = "joined"
                cur.execute(
                    """
                    INSERT INTO organization_membership_events (
                        organization_id, user_id, actor_user_id,
                        event_type, previous_role, new_role
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        organization_id, user_id, actor_user_id,
                        event_type, previous_role, role,
                    ),
                )
    except Exception as error:
        if getattr(error, "sqlstate", None) == "23505":
            raise ValueError(
                "This account already has an active organization membership. "
                "End its current membership before adding it here."
            ) from error
        raise


def remove_organization_member(
    organization_id,
    user_id,
    actor_user_id=None,
    notes=None,
):
    """End membership while preserving the user account and audit history."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            actor_role = _require_organization_manager(
                cur, organization_id, actor_user_id
            )
            cur.execute(
                """
                SELECT role, membership_status
                FROM organization_members
                WHERE organization_id = %s AND user_id = %s
                FOR UPDATE
                """,
                (organization_id, user_id),
            )
            member = cur.fetchone()
            if member is None or member[1] != "active":
                raise ValueError("The selected account is not an active member.")

            role = member[0]
            if role == "owner":
                if actor_role != "owner":
                    raise PermissionError("Only an owner can remove another owner.")
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM organization_members
                    WHERE organization_id = %s
                      AND membership_status = 'active'
                      AND role = 'owner'
                    """,
                    (organization_id,),
                )
                if cur.fetchone()[0] <= 1:
                    raise ValueError(
                        "The sole organization owner cannot be removed. "
                        "Transfer ownership first."
                    )

            cur.execute(
                """
                UPDATE organization_members
                SET membership_status = 'removed',
                    ended_at = CURRENT_TIMESTAMP,
                    status_notes = %s
                WHERE organization_id = %s AND user_id = %s
                """,
                (notes, organization_id, user_id),
            )
            cur.execute(
                """
                INSERT INTO organization_membership_events (
                    organization_id, user_id, actor_user_id,
                    event_type, previous_role, new_role, notes
                )
                VALUES (%s, %s, %s, 'removed', %s, NULL, %s)
                """,
                (organization_id, user_id, actor_user_id, role, notes),
            )


def transfer_organization_ownership(
    organization_id,
    current_owner_user_id,
    new_owner_user_id,
    actor_user_id=None,
):
    """Transfer ownership atomically; never leave an organization ownerless."""
    if current_owner_user_id == new_owner_user_id:
        raise ValueError("Choose a different member to receive ownership.")

    with get_connection() as conn:
        with conn.cursor() as cur:
            actor_role = _require_organization_manager(
                cur, organization_id, actor_user_id
            )
            if actor_role != "owner" or actor_user_id != current_owner_user_id:
                raise PermissionError("Only the current owner can transfer ownership.")
            cur.execute(
                """
                SELECT user_id, role, membership_status
                FROM organization_members
                WHERE organization_id = %s
                  AND user_id IN (%s, %s)
                ORDER BY user_id
                FOR UPDATE
                """,
                (organization_id, current_owner_user_id, new_owner_user_id),
            )
            members = {row[0]: row[1:] for row in cur.fetchall()}
            current = members.get(current_owner_user_id)
            target = members.get(new_owner_user_id)
            if current is None or current != ("owner", "active"):
                raise ValueError("The current account is not an active owner.")
            if target is None or target[1] != "active":
                raise ValueError("The new owner must already be an active member.")

            cur.execute(
                """
                UPDATE organization_members
                SET role = 'admin'
                WHERE organization_id = %s AND user_id = %s
                """,
                (organization_id, current_owner_user_id),
            )
            cur.execute(
                """
                UPDATE organization_members
                SET role = 'owner'
                WHERE organization_id = %s AND user_id = %s
                """,
                (organization_id, new_owner_user_id),
            )
            cur.execute(
                """
                INSERT INTO organization_membership_events (
                    organization_id, user_id, actor_user_id,
                    event_type, previous_role, new_role, notes
                )
                VALUES
                    (%s, %s, %s, 'owner_transferred', %s, 'owner', %s),
                    (%s, %s, %s, 'role_changed', 'owner', 'admin', %s)
                """,
                (
                    organization_id, new_owner_user_id, actor_user_id,
                    target[0], "Organization ownership transferred.",
                    organization_id, current_owner_user_id, actor_user_id,
                    "Ownership transferred to another active member.",
                ),
            )

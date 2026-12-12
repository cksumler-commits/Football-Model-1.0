"""Canonical play-participant role vocabulary and persistence helpers.

A player's roster position is separate from the role they perform on a play.
For example, a quarterback can be a passer on one play and a ball carrier on
another. Roles are stored in the existing play_participants table.
"""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class ParticipantRole:
    code: str
    label: str
    side_of_ball: str
    description: str = ""


ROLE_DEFINITIONS = (
    ParticipantRole("passer", "Passer / Quarterback", "offense"),
    ParticipantRole("ball_carrier", "Ball Carrier", "offense"),
    ParticipantRole("receiver", "Receiver", "offense"),
    ParticipantRole("target", "Target", "offense"),
    ParticipantRole("target_candidate", "Possible Intended Target", "offense"),
    ParticipantRole("post_catch_carrier", "Post-Catch Ball Carrier", "offense"),
    ParticipantRole("lateral_passer", "Lateral Passer", "offense"),
    ParticipantRole("lateral_receiver", "Lateral Receiver", "offense"),
    ParticipantRole("blocker", "Blocker", "offense"),
    ParticipantRole("pass_blocker", "Pass Blocker", "offense"),
    ParticipantRole("run_blocker", "Run Blocker", "offense"),
    ParticipantRole("tackler", "Tackler", "defense"),
    ParticipantRole("assisted_tackler", "Assisted Tackler", "defense"),
    ParticipantRole("sack_player", "Sack Player", "defense"),
    ParticipantRole("blitzer", "Blitzer", "defense"),
    ParticipantRole("pass_defender", "Pass Defender", "defense"),
    ParticipantRole("interceptor", "Interceptor", "defense"),
    ParticipantRole("forced_fumble", "Forced Fumble", "defense"),
    ParticipantRole("fumble_recovery", "Fumble Recovery", "defense"),
    ParticipantRole("defensive_returner", "Defensive Returner", "defense"),
    ParticipantRole("penalty_committer", "Penalty Committed", "unknown"),
    ParticipantRole("penalty_drawn", "Penalty Drawn", "unknown"),
    ParticipantRole("returner", "Returner", "special_teams"),
    ParticipantRole("kick_returner", "Kick Returner", "special_teams"),
    ParticipantRole("punt_returner", "Punt Returner", "special_teams"),
    ParticipantRole("kicker", "Kicker", "special_teams"),
    ParticipantRole("kickoff_kicker", "Kickoff Kicker", "special_teams"),
    ParticipantRole("punter", "Punter", "special_teams"),
    ParticipantRole("kick_blocker", "Kick Blocker", "defense"),
    ParticipantRole("kick_recovery", "Blocked Kick Recovery", "special_teams"),
    ParticipantRole("holder", "Holder", "special_teams"),
    ParticipantRole("long_snapper", "Long Snapper", "special_teams"),
    ParticipantRole("gunner", "Gunner", "special_teams"),
    ParticipantRole("coverage_player", "Coverage Player", "special_teams"),
)

ROLE_BY_CODE = {role.code: role for role in ROLE_DEFINITIONS}
ROLE_BY_LABEL = {role.label.casefold(): role.code for role in ROLE_DEFINITIONS}

ROLE_ALIASES = {
    "qb": "passer",
    "quarterback": "passer",
    "pass": "passer",
    "carrier": "ball_carrier",
    "runner": "ball_carrier",
    "rusher": "ball_carrier",
    "ballcarrier": "ball_carrier",
    "tackle": "tackler",
    "assisted_tackle": "assisted_tackler",
    "assist_tackle": "assisted_tackler",
    "forced_fumble_player": "forced_fumble",
    "recovery": "fumble_recovery",
    "kick_return": "kick_returner",
    "punt_return": "punt_returner",
}


def participant_role_options(side_of_ball=None):
    """Return (label, code) pairs, optionally filtered by unit."""
    return [
        (role.label, role.code)
        for role in ROLE_DEFINITIONS
        if side_of_ball is None or role.side_of_ball == side_of_ball
    ]


def normalize_participation_role(value, allow_custom=True):
    """Normalize common role labels while preserving explicitly custom roles."""
    raw = str(value or "").strip().casefold()
    if not raw:
        raise ValueError("A play participant role is required.")

    if raw in ROLE_BY_LABEL:
        return ROLE_BY_LABEL[raw]

    normalized = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    normalized = ROLE_ALIASES.get(normalized, normalized)
    if normalized in ROLE_BY_CODE:
        return normalized

    if not allow_custom:
        raise ValueError(f"Unsupported play participant role: {value}")

    if not normalized or len(normalized) > 64:
        raise ValueError("Custom participant roles must be 1-64 characters.")
    return normalized


def role_side_of_ball(role_code):
    role = ROLE_BY_CODE.get(role_code)
    return role.side_of_ball if role else "unknown"


def save_play_participant(
    cur,
    organization_id,
    game_id,
    play_id,
    game_player_participation_id,
    participation_role,
    side_of_ball=None,
    notes=None,
    data_origin="manual",
):
    """Insert or update one player-role assignment for a play."""
    role_code = normalize_participation_role(participation_role)
    side = side_of_ball or role_side_of_ball(role_code)

    if side not in {"offense", "defense", "special_teams", "unknown"}:
        raise ValueError("Side of ball must be offense, defense, special_teams, or unknown.")
    if data_origin not in {"manual", "play_by_play_import", "coach_adjusted"}:
        raise ValueError("Unsupported play participant data origin.")

    cur.execute(
        """
        SELECT 1
        FROM game_player_participation
        WHERE id = %s
          AND organization_id = %s
          AND game_id = %s
        """,
        (
            game_player_participation_id,
            organization_id,
            game_id,
        ),
    )
    if cur.fetchone() is None:
        raise ValueError(
            "The selected player participation does not belong to this game."
        )

    cur.execute(
        """
        SELECT 1
        FROM plays
        WHERE id = %s
          AND organization_id = %s
          AND game_id = %s
        """,
        (play_id, organization_id, game_id),
    )
    if cur.fetchone() is None:
        raise ValueError("The selected play does not belong to this game.")

    cur.execute(
        """
        INSERT INTO play_participants (
            organization_id,
            game_id,
            play_id,
            game_player_participation_id,
            participation_role,
            side_of_ball,
            data_origin,
            notes
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (
            play_id,
            game_player_participation_id,
            participation_role
        )
        DO UPDATE SET
            side_of_ball = EXCLUDED.side_of_ball,
            data_origin = EXCLUDED.data_origin,
            notes = COALESCE(EXCLUDED.notes, play_participants.notes)
        WHERE CASE EXCLUDED.data_origin
            WHEN 'manual' THEN TRUE
            WHEN 'coach_adjusted'
                THEN play_participants.data_origin IN (
                    'play_by_play_import', 'coach_adjusted'
                )
            ELSE play_participants.data_origin = 'play_by_play_import'
        END
        RETURNING id
        """,
        (
            organization_id,
            game_id,
            play_id,
            game_player_participation_id,
            role_code,
            side,
            data_origin,
            notes,
        ),
    )
    saved = cur.fetchone()
    if saved is not None:
        return saved[0]
    cur.execute(
        """
        SELECT id
        FROM play_participants
        WHERE play_id = %s
          AND game_player_participation_id = %s
          AND participation_role = %s
        """,
        (play_id, game_player_participation_id, role_code),
    )
    existing = cur.fetchone()
    if existing is None:
        raise RuntimeError("The play participant role could not be saved.")
    return existing[0]

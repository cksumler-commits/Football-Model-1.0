"""Conservative automatic calculations for the manual football Play Log.

Yardlines use the existing signed convention: -1..-49 are the offense's own
1..49 yard lines; +1..+49 are the opponent's 1..49 yard lines; +50 denotes
midfield. Values are converted to a continuous offense-relative 1..99
coordinate before calculating a gain. Unknown/invalid coordinates stay
unknown rather than being guessed.
"""

from __future__ import annotations

from typing import Any, Mapping


def yardline_progress(yardline: Any) -> int | None:
    """Return yards advanced from the offense's own goal line, or None."""
    if yardline is None or isinstance(yardline, bool):
        return None
    try:
        value = int(yardline)
    except (TypeError, ValueError):
        return None
    if value == 0 or not -49 <= value <= 50:
        return None
    if value < 0:
        return -value
    if value == 50:
        return 50
    return 100 - value


def calculate_yards_gained(start_yardline: Any, next_yardline: Any) -> int | None:
    """Calculate offense-relative gain between two signed field positions."""
    start = yardline_progress(start_yardline)
    end = yardline_progress(next_yardline)
    if start is None or end is None:
        return None
    return end - start


def calculate_next_down_distance(
    down: Any,
    distance: Any,
    yards_gained: Any,
    next_yardline: Any = None,
) -> tuple[int, int] | None:
    """Calculate the next situation; failed fourth downs remain unassigned."""
    try:
        down_value = int(down)
        distance_value = int(distance)
        gain_value = int(yards_gained)
    except (TypeError, ValueError):
        return None
    if down_value not in (1, 2, 3, 4) or distance_value < 0:
        return None

    remaining = distance_value - gain_value
    if remaining <= 0:
        progress = yardline_progress(next_yardline)
        yards_to_goal = 100 - progress if progress is not None else 10
        return 1, max(1, min(10, yards_to_goal))

    if down_value == 4:
        return None
    return down_value + 1, remaining


def _is_calculable_scrimmage(play: Mapping[str, Any]) -> bool:
    event_type = play.get("event_type")
    if event_type not in (None, "", "scrimmage"):
        return False
    if str(play.get("rpn") or "").strip().upper() in {
        "N", "NO PLAY", "NO-PLAY", "NOPLAY"
    }:
        return False

    result = str(play.get("result_reason") or "").casefold()
    if any(term in result for term in (
        "penalty", "flag", "fumble", "intercept", "turnover",
        "touchdown", "safety", "no play",
    )):
        return False
    return True


def calculate_play_log_updates(
    plays: list[Mapping[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Return field updates keyed by play ID without touching manual/source data.

    Yardage is derived from the current and following play's yardlines only
    within the same series. Explicitly different possession teams prevent a
    cross-possession calculation. Down/distance are derived onto the following
    play from the current play's known situation and gain.
    """
    updates: dict[int, dict[str, Any]] = {}

    for index, current in enumerate(plays):
        current_id = current.get("id")
        if current_id is None:
            continue

        current_origin = current.get("yards_gained_origin") or "unset"
        next_play = plays[index + 1] if index + 1 < len(plays) else None
        eligible_pair = (
            next_play is not None
            and not bool(current.get("drive_ended"))
            and current.get("series_number") is not None
            and current.get("series_number") == next_play.get("series_number")
            and _is_calculable_scrimmage(current)
            and _is_calculable_scrimmage(next_play)
            and not (
                current.get("possession_team_id") is not None
                and next_play.get("possession_team_id") is not None
                and current.get("possession_team_id")
                    != next_play.get("possession_team_id")
            )
        )

        calculated_gain = None
        if eligible_pair:
            calculated_gain = calculate_yards_gained(
                current.get("yardline"), next_play.get("yardline")
            )

        if current_origin == "auto":
            gain = calculated_gain
            if current.get("yards_gained") != gain:
                updates.setdefault(int(current_id), {})["yards_gained"] = gain
                updates[int(current_id)]["yards_gained_origin"] = "auto"
        elif current_origin == "unset" and current.get("yards_gained") is None:
            gain = calculated_gain
            if gain is not None:
                updates.setdefault(int(current_id), {})["yards_gained"] = gain
                updates[int(current_id)]["yards_gained_origin"] = "auto"
        else:
            gain = current.get("yards_gained")

        if next_play is None:
            continue

        next_id = next_play.get("id")
        if next_id is None:
            continue

        next_down_origin = next_play.get("down_origin") or "unset"
        next_distance_origin = next_play.get("distance_origin") or "unset"

        if not eligible_pair:
            # If a boundary or event correction invalidates a previous
            # calculation, remove only values owned by the auto-calculator.
            if next_down_origin == "auto" and next_play.get("down") is not None:
                updates.setdefault(int(next_id), {})["down"] = None
                updates[int(next_id)]["down_origin"] = "auto"
            if (
                next_distance_origin == "auto"
                and next_play.get("distance") is not None
            ):
                updates.setdefault(int(next_id), {})["distance"] = None
                updates[int(next_id)]["distance_origin"] = "auto"
            continue

        situation = None
        if (
            _is_calculable_scrimmage(current)
            and current.get("down") is not None
            and current.get("distance") is not None
            and gain is not None
        ):
            situation = calculate_next_down_distance(
                current.get("down"),
                current.get("distance"),
                gain,
                next_play.get("yardline"),
            )

        if next_down_origin == "auto":
            value = situation[0] if situation is not None else None
            if next_play.get("down") != value:
                updates.setdefault(int(next_id), {})["down"] = value
                updates[int(next_id)]["down_origin"] = "auto"
        elif (
            next_down_origin == "unset"
            and next_play.get("down") is None
            and situation is not None
        ):
            updates.setdefault(int(next_id), {})["down"] = situation[0]
            updates[int(next_id)]["down_origin"] = "auto"

        if next_distance_origin == "auto":
            value = situation[1] if situation is not None else None
            if next_play.get("distance") != value:
                updates.setdefault(int(next_id), {})["distance"] = value
                updates[int(next_id)]["distance_origin"] = "auto"
        elif (
            next_distance_origin == "unset"
            and next_play.get("distance") is None
            and situation is not None
        ):
            updates.setdefault(int(next_id), {})["distance"] = situation[1]
            updates[int(next_id)]["distance_origin"] = "auto"

    return updates

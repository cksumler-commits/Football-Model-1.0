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



def yardline_from_progress(progress: Any) -> int | None:
    """Convert offense-relative progress (1..99) to the signed yardline."""
    if progress is None or isinstance(progress, bool):
        return None
    try:
        value = int(progress)
    except (TypeError, ValueError):
        return None
    if value < 1 or value > 99:
        return None
    if value <= 49:
        return -value
    if value == 50:
        return 50
    return 100 - value


def advance_yardline(start_yardline: Any, yards_gained: Any) -> int | None:
    """Move a signed yardline by an offense-relative gain or loss."""
    start = yardline_progress(start_yardline)
    if start is None or yards_gained is None or isinstance(yards_gained, bool):
        return None
    try:
        gain = int(yards_gained)
    except (TypeError, ValueError):
        return None
    return yardline_from_progress(start + gain)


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


def _field_origin(play: Mapping[str, Any], field: str) -> str:
    """Infer legacy populated values as manual until migration provenance exists."""
    origin = play.get(f"{field}_origin")
    if origin:
        return str(origin)
    return "manual" if play.get(field) is not None else "unset"


def calculate_play_log_updates(
    plays: list[Mapping[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Reconcile adjacent play yardlines, gains, and down/distance.

    Manual and source values are authoritative. Values owned by the
    auto-calculator are recalculated or cleared when the preceding play,
    sequence boundary, or event changes.
    """
    updates: dict[int, dict[str, Any]] = {}

    for index, current in enumerate(plays):
        current_id = current.get("id")
        if current_id is None:
            continue

        current_gain_origin = _field_origin(current, "yards_gained")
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

        if current_gain_origin == "auto":
            gain = calculated_gain
            if current.get("yards_gained") != gain:
                updates.setdefault(int(current_id), {})["yards_gained"] = gain
                updates[int(current_id)]["yards_gained_origin"] = "auto"
        elif (
            current_gain_origin == "unset"
            and current.get("yards_gained") is None
        ):
            gain = calculated_gain
            if gain is not None:
                updates.setdefault(int(current_id), {})["yards_gained"] = gain
                updates[int(current_id)]["yards_gained_origin"] = "auto"
        else:
            gain = current.get("yards_gained")

        if next_play is None or next_play.get("id") is None:
            continue

        next_id = int(next_play["id"])
        next_yardline_origin = _field_origin(next_play, "yardline")
        next_down_origin = _field_origin(next_play, "down")
        next_distance_origin = _field_origin(next_play, "distance")

        predicted_yardline = None
        if (
            eligible_pair
            and _is_calculable_scrimmage(current)
            and gain is not None
        ):
            predicted_yardline = advance_yardline(
                current.get("yardline"), gain
            )

        if next_yardline_origin == "auto":
            if next_play.get("yardline") != predicted_yardline:
                updates.setdefault(next_id, {})["yardline"] = predicted_yardline
                updates[next_id]["yardline_origin"] = "auto"
        elif (
            next_yardline_origin == "unset"
            and next_play.get("yardline") is None
            and predicted_yardline is not None
        ):
            updates.setdefault(next_id, {})["yardline"] = predicted_yardline
            updates[next_id]["yardline_origin"] = "auto"

        if not eligible_pair:
            if next_down_origin == "auto" and next_play.get("down") is not None:
                updates.setdefault(next_id, {})["down"] = None
                updates[next_id]["down_origin"] = "auto"
            if (
                next_distance_origin == "auto"
                and next_play.get("distance") is not None
            ):
                updates.setdefault(next_id, {})["distance"] = None
                updates[next_id]["distance_origin"] = "auto"
            continue

        next_yardline_for_situation = (
            predicted_yardline
            if predicted_yardline is not None
            else next_play.get("yardline")
        )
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
                next_yardline_for_situation,
            )

        if next_down_origin == "auto":
            value = situation[0] if situation is not None else None
            if next_play.get("down") != value:
                updates.setdefault(next_id, {})["down"] = value
                updates[next_id]["down_origin"] = "auto"
        elif (
            next_down_origin == "unset"
            and next_play.get("down") is None
            and situation is not None
        ):
            updates.setdefault(next_id, {})["down"] = situation[0]
            updates[next_id]["down_origin"] = "auto"

        if next_distance_origin == "auto":
            value = situation[1] if situation is not None else None
            if next_play.get("distance") != value:
                updates.setdefault(next_id, {})["distance"] = value
                updates[next_id]["distance_origin"] = "auto"
        elif (
            next_distance_origin == "unset"
            and next_play.get("distance") is None
            and situation is not None
        ):
            updates.setdefault(next_id, {})["distance"] = situation[1]
            updates[next_id]["distance_origin"] = "auto"

    return updates

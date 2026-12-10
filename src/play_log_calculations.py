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



def find_yardline_gain_conflicts(
    plays: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Find adjacent manual/source gains that disagree with fixed yardlines."""
    conflicts = []
    for index, current in enumerate(plays):
        if index + 1 >= len(plays):
            continue
        next_play = plays[index + 1]
        if (
            current.get("id") is None
            or next_play.get("id") is None
            or bool(current.get("drive_ended"))
            or current.get("series_number") is None
            or current.get("series_number") != next_play.get("series_number")
            or not _is_calculable_scrimmage(current)
            or not _is_calculable_scrimmage(next_play)
            or (
                current.get("possession_team_id") is not None
                and next_play.get("possession_team_id") is not None
                and current.get("possession_team_id")
                    != next_play.get("possession_team_id")
            )
        ):
            continue
        gain_origin = _field_origin(current, "yards_gained")
        yardline_origin = _field_origin(next_play, "yardline")
        if gain_origin not in {"manual", "source"} or yardline_origin not in {"manual", "source"}:
            continue
        if current.get("yards_gained") is None:
            continue
        actual_gain = calculate_yards_gained(
            current.get("yardline"), next_play.get("yardline")
        )
        try:
            entered_gain = int(current.get("yards_gained"))
        except (TypeError, ValueError):
            continue
        if actual_gain is not None and actual_gain != entered_gain:
            conflicts.append({
                "play_id": int(current["id"]),
                "next_play_id": int(next_play["id"]),
                "entered_gain": entered_gain,
                "yardline_gain": actual_gain,
            })
    return conflicts


def calculate_play_log_updates(
    plays: list[Mapping[str, Any]],
    edited_fields_by_play: Mapping[int, set[str]] | None = None,
) -> dict[int, dict[str, Any]]:
    """Reconcile adjacent play yardlines, gains, and down/distance.

    Manual and source values are normally authoritative. When the caller
    identifies a field the coach just edited, that field becomes authoritative
    for the adjacent derived field: an edited gain recalculates the next
    yardline; an edited yardline recalculates the preceding gain. A working
    copy allows corrections to propagate through consecutive plays.
    """
    updates: dict[int, dict[str, Any]] = {}
    working = [dict(play) for play in plays]

    def write_auto(play: dict[str, Any], field: str, value: Any) -> None:
        play_id = play.get("id")
        if play_id is None:
            return
        if play.get(field) == value and _field_origin(play, field) == "auto":
            return
        play[field] = value
        play[f"{field}_origin"] = "auto"
        updates.setdefault(int(play_id), {})[field] = value
        updates[int(play_id)][f"{field}_origin"] = "auto"

    # Explicit edits establish which side of the sequence is authoritative.
    # First, an edited starting yardline recalculates the preceding play's gain.
    # Then any edited gain/yardline propagates forward through the rest of the
    # same drive, updating derived yardlines and situations as one sequence.
    explicit_edits = edited_fields_by_play or {}
    propagation_starts = set()
    for index, current in enumerate(working):
        current_id = current.get("id")
        if current_id is None:
            continue
        current_edits = set(explicit_edits.get(int(current_id), set()))
        if "yards_gained" in current_edits or "yardline" in current_edits:
            propagation_starts.add(index)

        if "yardline" not in current_edits or index == 0:
            continue
        previous = working[index - 1]
        if (
            previous.get("id") is None
            or bool(previous.get("drive_ended"))
            or previous.get("series_number") is None
            or previous.get("series_number") != current.get("series_number")
            or not _is_calculable_scrimmage(previous)
            or not _is_calculable_scrimmage(current)
            or (
                previous.get("possession_team_id") is not None
                and current.get("possession_team_id") is not None
                and previous.get("possession_team_id") != current.get("possession_team_id")
            )
        ):
            continue
        derived_gain = calculate_yards_gained(
            previous.get("yardline"), current.get("yardline")
        )
        if derived_gain is not None:
            write_auto(previous, "yards_gained", derived_gain)
            if "down" not in current_edits:
                current["down_origin"] = "auto"
            if "distance" not in current_edits:
                current["distance_origin"] = "auto"

    for start_index in sorted(propagation_starts):
        for index in range(start_index, len(working) - 1):
            current = working[index]
            next_play = working[index + 1]
            if (
                current.get("id") is None
                or next_play.get("id") is None
                or bool(current.get("drive_ended"))
                or current.get("series_number") is None
                or current.get("series_number") != next_play.get("series_number")
                or not _is_calculable_scrimmage(current)
                or not _is_calculable_scrimmage(next_play)
                or (
                    current.get("possession_team_id") is not None
                    and next_play.get("possession_team_id") is not None
                    and current.get("possession_team_id") != next_play.get("possession_team_id")
                )
            ):
                break
            gain = current.get("yards_gained")
            if gain is None:
                continue
            derived_yardline = advance_yardline(
                current.get("yardline"), gain
            )
            if derived_yardline is None:
                continue
            write_auto(next_play, "yardline", derived_yardline)
            next_edits = set(
                explicit_edits.get(int(next_play["id"]), set())
            )
            if "down" not in next_edits:
                next_play["down_origin"] = "auto"
            if "distance" not in next_edits:
                next_play["distance_origin"] = "auto"

    for index, current in enumerate(working):
        if index + 1 >= len(working):
            continue
        next_play = working[index + 1]
        if current.get("id") is None or next_play.get("id") is None:
            continue
        same_sequence = (
            current.get("series_number") is not None
            and current.get("series_number") == next_play.get("series_number")
            and not bool(current.get("drive_ended"))
            and _is_calculable_scrimmage(current)
            and _is_calculable_scrimmage(next_play)
            and not (
                current.get("possession_team_id") is not None
                and next_play.get("possession_team_id") is not None
                and current.get("possession_team_id") != next_play.get("possession_team_id")
            )
        )
        if not same_sequence:
            continue
        current_id = int(current["id"])
        next_id = int(next_play["id"])
        current_edits = set(explicit_edits.get(current_id, set()))
        next_edits = set(explicit_edits.get(next_id, set()))

        # If both are edited in the same save, the explicitly entered gain
        # wins and the following yardline is recalculated from it.
        if "yards_gained" in current_edits and current.get("yards_gained") is not None:
            derived_yardline = advance_yardline(
                current.get("yardline"), current.get("yards_gained")
            )
            if derived_yardline is not None:
                write_auto(next_play, "yardline", derived_yardline)
                if "down" not in next_edits:
                    next_play["down_origin"] = "auto"
                if "distance" not in next_edits:
                    next_play["distance_origin"] = "auto"
        elif "yardline" in next_edits and next_play.get("yardline") is not None:
            derived_gain = calculate_yards_gained(
                current.get("yardline"), next_play.get("yardline")
            )
            if derived_gain is not None:
                write_auto(current, "yards_gained", derived_gain)
                if "down" not in next_edits:
                    next_play["down_origin"] = "auto"
                if "distance" not in next_edits:
                    next_play["distance_origin"] = "auto"

    for index, current in enumerate(working):
        current_id = current.get("id")
        if current_id is None:
            continue

        current_gain_origin = _field_origin(current, "yards_gained")
        next_play = working[index + 1] if index + 1 < len(working) else None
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
                write_auto(current, "yards_gained", gain)
        elif (
            current_gain_origin == "unset"
            and current.get("yards_gained") is None
        ):
            gain = calculated_gain
            if gain is not None:
                write_auto(current, "yards_gained", gain)
        else:
            gain = current.get("yards_gained")

        if next_play is None or next_play.get("id") is None:
            continue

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
                write_auto(next_play, "yardline", predicted_yardline)
        elif (
            next_yardline_origin == "unset"
            and next_play.get("yardline") is None
            and predicted_yardline is not None
        ):
            write_auto(next_play, "yardline", predicted_yardline)

        if not eligible_pair:
            if next_down_origin == "auto" and next_play.get("down") is not None:
                write_auto(next_play, "down", None)
            if (
                next_distance_origin == "auto"
                and next_play.get("distance") is not None
            ):
                write_auto(next_play, "distance", None)
            continue

        next_yardline_for_situation = (
            next_play.get("yardline")
            if next_yardline_origin in {"manual", "source"}
            else (
                predicted_yardline
                if predicted_yardline is not None
                else next_play.get("yardline")
            )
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
                write_auto(next_play, "down", value)
        elif (
            next_down_origin == "unset"
            and next_play.get("down") is None
            and situation is not None
        ):
            write_auto(next_play, "down", situation[0])

        if next_distance_origin == "auto":
            value = situation[1] if situation is not None else None
            if next_play.get("distance") != value:
                write_auto(next_play, "distance", value)
        elif (
            next_distance_origin == "unset"
            and next_play.get("distance") is None
            and situation is not None
        ):
            write_auto(next_play, "distance", situation[1])

    return updates

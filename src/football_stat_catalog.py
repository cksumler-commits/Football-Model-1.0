"""Canonical football statistics catalog.

The catalog describes what can be recorded; it is deliberately separate from
database storage. Stat columns in the UI are generated from these definitions,
so adding a statistic does not require adding a physical SQL column.
"""

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class StatDefinition:
    code: str
    label: str
    category: str
    scope: str = "player"
    unit: str = "count"
    aggregation: str = "sum"
    derived: bool = False
    description: str = ""


def _stat(code, label, category, unit="count", aggregation="sum",
          derived=False, description="", scope="player"):
    return StatDefinition(
        code=code,
        label=label,
        category=category,
        scope=scope,
        unit=unit,
        aggregation=aggregation,
        derived=derived,
        description=description,
    )


# Counting stats are recorded as credits. Percentages, averages, rates, and
# totals marked derived are calculated from their source statistics.
PLAYER_STATS = (
    # Passing
    _stat("pass_attempts", "Pass Attempts", "Passing"),
    _stat("pass_completions", "Completions", "Passing"),
    _stat("pass_yards", "Passing Yards", "Passing", "yards"),
    _stat("pass_touchdowns", "Passing TD", "Passing"),
    _stat("interceptions_thrown", "Interceptions Thrown", "Passing"),
    _stat("sacks_taken", "Sacks Taken", "Passing"),
    _stat("sack_yards_lost", "Sack Yards Lost", "Passing", "yards"),
    _stat("pass_first_downs", "Passing First Downs", "Passing"),
    _stat("pass_long", "Longest Completion", "Passing", "yards", "max"),
    _stat("passer_rating", "Passer Rating", "Passing", "rating", "weighted", True),
    _stat("completion_percentage", "Completion %", "Passing", "percentage", "ratio", True),
    _stat("yards_per_attempt", "Yards per Attempt", "Passing", "yards_per_attempt", "ratio", True),
    _stat("yards_per_completion", "Yards per Completion", "Passing", "yards_per_completion", "ratio", True),
    # Rushing
    _stat("rush_attempts", "Rush Attempts", "Rushing"),
    _stat("rush_yards", "Rushing Yards", "Rushing", "yards"),
    _stat("rush_touchdowns", "Rushing TD", "Rushing"),
    _stat("rush_long", "Longest Rush", "Rushing", "yards", "max"),
    _stat("rush_first_downs", "Rushing First Downs", "Rushing"),
    _stat("rush_fumbles", "Rushing Fumbles", "Rushing"),
    _stat("rush_fumbles_lost", "Rushing Fumbles Lost", "Rushing"),
    _stat("yards_per_rush", "Yards per Rush", "Rushing", "yards_per_rush", "ratio", True),
    # Receiving
    _stat("targets", "Targets", "Receiving"),
    _stat("receptions", "Receptions", "Receiving"),
    _stat("receiving_yards", "Receiving Yards", "Receiving", "yards"),
    _stat("receiving_touchdowns", "Receiving TD", "Receiving"),
    _stat("receiving_long", "Longest Reception", "Receiving", "yards", "max"),
    _stat("receiving_first_downs", "Receiving First Downs", "Receiving"),
    _stat("yards_after_catch", "Yards After Catch", "Receiving", "yards"),
    _stat("receiving_fumbles", "Receiving Fumbles", "Receiving"),
    _stat("receiving_fumbles_lost", "Receiving Fumbles Lost", "Receiving"),
    _stat("drops", "Drops", "Receiving"),
    _stat("contested_catches", "Contested Catches", "Receiving"),
    _stat("broken_tackles", "Broken Tackles", "Receiving"),
    _stat("catch_percentage", "Catch %", "Receiving", "percentage", "ratio", True),
    _stat("yards_per_reception", "Yards per Reception", "Receiving", "yards_per_reception", "ratio", True),
    # Offensive line / blocking
    _stat("offensive_snaps", "Offensive Snaps", "Blocking"),
    _stat("pass_block_snaps", "Pass Block Snaps", "Blocking"),
    _stat("run_block_snaps", "Run Block Snaps", "Blocking"),
    _stat("pressures_allowed", "Pressures Allowed", "Blocking"),
    _stat("sacks_allowed", "Sacks Allowed", "Blocking"),
    _stat("hurries_allowed", "Hurries Allowed", "Blocking"),
    _stat("hits_allowed", "QB Hits Allowed", "Blocking"),
    _stat("penalties_committed", "Penalties", "Blocking"),
    _stat("penalty_yards_committed", "Penalty Yards", "Blocking", "yards"),
    # Defense / tackling
    _stat("defensive_snaps", "Defensive Snaps", "Defense"),
    _stat("tackles_solo", "Solo Tackles", "Defense"),
    _stat("tackles_assisted", "Assisted Tackles", "Defense"),
    _stat("tackles_total", "Total Tackles", "Defense", derived=True),
    _stat("tackles_for_loss", "Tackles for Loss", "Defense"),
    _stat("tfl_yards", "TFL Yards", "Defense", "yards"),
    _stat("sacks", "Sacks", "Defense"),
    _stat("sack_yards", "Sack Yards", "Defense", "yards"),
    _stat("quarterback_hits", "QB Hits", "Defense"),
    _stat("pressures", "QB Pressures", "Defense"),
    _stat("hurries", "QB Hurries", "Defense"),
    _stat("missed_tackles", "Missed Tackles", "Defense"),
    _stat("stuffs", "Run Stops / Stuffs", "Defense"),
    _stat("forced_fumbles", "Forced Fumbles", "Defense"),
    _stat("fumble_recoveries", "Fumble Recoveries", "Defense"),
    _stat("fumble_return_yards", "Fumble Return Yards", "Defense", "yards"),
    # Fumble advancement remains distinct until the recovering side is known.
    _stat("fumble_recovery_advancement_yards", "Fumble Recovery Advancement Yards", "Ball Advancement", "yards"),
    _stat("fumble_recovery_touchdowns", "Fumble Recovery Advancement TD", "Ball Advancement"),
    # Source-reported lateral advancement is tracked separately from official
    # rushing/receiving totals until the source or coach confirms stat treatment.
    _stat("lateral_advances", "Lateral Advances", "Ball Advancement"),
    _stat("lateral_advancement_yards", "Lateral Advancement Yards", "Ball Advancement", "yards"),
    _stat("defensive_touchdowns", "Defensive TD", "Defense"),
    _stat("safeties", "Safeties", "Defense"),
    # Coverage / interceptions
    _stat("passes_defended", "Passes Defended", "Coverage"),
    _stat("interceptions", "Interceptions", "Coverage"),
    _stat("interception_return_yards", "Interception Return Yards", "Coverage", "yards"),
    _stat("interception_touchdowns", "Pick-Sixes", "Coverage"),
    _stat("targets_allowed", "Targets Allowed", "Coverage"),
    _stat("completions_allowed", "Completions Allowed", "Coverage"),
    _stat("yards_allowed", "Yards Allowed", "Coverage", "yards"),
    _stat("touchdowns_allowed", "Touchdowns Allowed", "Coverage"),
    _stat("coverage_snaps", "Coverage Snaps", "Coverage"),
    _stat("coverage_receptions", "Receptions Allowed", "Coverage"),
    _stat("coverage_completion_percentage", "Completion % Allowed", "Coverage", "percentage", "ratio", True),
    # Kicking
    _stat("field_goal_attempts", "Field Goal Attempts", "Kicking"),
    _stat("field_goals_made", "Field Goals Made", "Kicking"),
    _stat("field_goals_missed", "Field Goals Missed", "Kicking"),
    _stat("field_goal_long", "Longest Field Goal", "Kicking", "yards", "max"),
    _stat("field_goals_blocked", "Field Goals Blocked", "Kicking"),
    _stat("extra_point_attempts", "Extra Point Attempts", "Kicking"),
    _stat("extra_points_made", "Extra Points Made", "Kicking"),
    _stat("extra_points_missed", "Extra Points Missed", "Kicking"),
    _stat("extra_points_blocked", "Extra Points Blocked", "Kicking"),
    _stat("kickoff_attempts", "Kickoffs", "Kicking"),
    _stat("kickoff_yards", "Kickoff Yards", "Kicking", "yards"),
    _stat("touchbacks", "Touchbacks", "Kicking"),
    _stat("onside_kicks", "Onside Kicks", "Kicking"),
    _stat("onside_kicks_recovered", "Onside Kicks Recovered", "Kicking"),
    _stat("field_goal_percentage", "Field Goal %", "Kicking", "percentage", "ratio", True),
    _stat("extra_point_percentage", "Extra Point %", "Kicking", "percentage", "ratio", True),
    # Punting
    _stat("punt_attempts", "Punt Attempts", "Punting"),
    _stat("punt_yards", "Gross Punt Yards", "Punting", "yards"),
    _stat("punt_net_yards", "Net Punt Yards", "Punting", "yards"),
    _stat("punt_long", "Longest Punt", "Punting", "yards", "max"),
    _stat("punts_inside_20", "Punts Inside 20", "Punting"),
    _stat("punts_inside_10", "Punts Inside 10", "Punting"),
    _stat("punts_inside_5", "Punts Inside 5", "Punting"),
    _stat("punt_touchbacks", "Punt Touchbacks", "Punting"),
    _stat("punt_fair_catches", "Punt Fair Catches", "Punting"),
    _stat("punt_blocked", "Punts Blocked", "Punting"),
    _stat("punt_return_yards_allowed", "Punt Return Yards Allowed", "Punting", "yards"),
    _stat("punt_average", "Gross Punt Average", "Punting", "yards_per_punt", "ratio", True),
    _stat("net_punt_average", "Net Punt Average", "Punting", "yards_per_punt", "ratio", True),
    # Kick / punt returns
    _stat("kick_returns", "Kick Returns", "Returns"),
    _stat("kick_return_yards", "Kick Return Yards", "Returns", "yards"),
    _stat("kick_return_long", "Longest Kick Return", "Returns", "yards", "max"),
    _stat("kick_return_touchdowns", "Kick Return TD", "Returns"),
    _stat("kick_return_fumbles", "Kick Return Fumbles", "Returns"),
    _stat("kick_return_fumbles_lost", "Kick Return Fumbles Lost", "Returns"),
    _stat("punt_returns", "Punt Returns", "Returns"),
    _stat("punt_return_yards", "Punt Return Yards", "Returns", "yards"),
    _stat("punt_return_long", "Longest Punt Return", "Returns", "yards", "max"),
    _stat("punt_return_touchdowns", "Punt Return TD", "Returns"),
    _stat("punt_return_fumbles", "Punt Return Fumbles", "Returns"),
    _stat("punt_return_fumbles_lost", "Punt Return Fumbles Lost", "Returns"),
    _stat("return_average", "Return Average", "Returns", "yards_per_return", "ratio", True),
    # Miscellaneous / discipline
    _stat("fumbles", "Fumbles", "Ball Security"),
    _stat("fumbles_lost", "Fumbles Lost", "Ball Security"),
    _stat("fumbles_recovered", "Fumbles Recovered", "Ball Security"),
    _stat("penalties", "Penalties", "Discipline"),
    _stat("penalty_yards", "Penalty Yards", "Discipline", "yards"),
    _stat("personal_fouls", "Personal Fouls", "Discipline"),
    _stat("unsportsmanlike_conduct", "Unsportsmanlike Conduct", "Discipline"),
    _stat("ejections", "Ejections", "Discipline"),
    # Participation / coaching charting
    _stat("special_teams_snaps", "Special Teams Snaps", "Participation"),
    _stat("total_snaps", "Total Snaps", "Participation", derived=True),
    _stat("games_played", "Games Played", "Participation", derived=True),
    _stat("games_started", "Games Started", "Participation", derived=True),
    _stat("two_point_conversions", "Two-Point Conversions", "Scoring"),
    _stat("two_point_attempts", "Two-Point Attempts", "Scoring"),
    _stat("scoring_points", "Points Scored", "Scoring"),
)

TEAM_STATS = (
    _stat("team_first_downs", "First Downs", "Team Offense", scope="team"),
    _stat("team_rush_first_downs", "Rushing First Downs", "Team Offense", scope="team"),
    _stat("team_pass_first_downs", "Passing First Downs", "Team Offense", scope="team"),
    _stat("team_total_yards", "Total Offense Yards", "Team Offense", "yards", scope="team"),
    _stat("team_rush_yards", "Team Rushing Yards", "Team Offense", "yards", scope="team"),
    _stat("team_pass_yards", "Team Passing Yards", "Team Offense", "yards", scope="team"),
    _stat("team_plays", "Offensive Plays", "Team Offense", scope="team"),
    _stat("team_rush_attempts", "Team Rushing Attempts", "Team Offense", scope="team"),
    _stat("team_pass_completions", "Team Pass Completions", "Team Offense", scope="team"),
    _stat("team_pass_attempts", "Team Pass Attempts", "Team Offense", scope="team"),
    _stat("team_interceptions_thrown", "Team Interceptions Thrown", "Team Offense", scope="team"),
    _stat("team_yards_per_play", "Yards per Play", "Team Offense", "yards_per_play", "ratio", True, scope="team"),
    _stat("third_down_attempts", "Third Down Attempts", "Situational", scope="team"),
    _stat("third_down_conversions", "Third Down Conversions", "Situational", scope="team"),
    _stat("third_down_conversion_percentage", "Third Down Conversion %", "Situational", "percentage", "ratio", True, scope="team"),
    _stat("fourth_down_attempts", "Fourth Down Attempts", "Situational", scope="team"),
    _stat("fourth_down_conversions", "Fourth Down Conversions", "Situational", scope="team"),
    _stat("fourth_down_conversion_percentage", "Fourth Down Conversion %", "Situational", "percentage", "ratio", True, scope="team"),
    _stat("red_zone_attempts", "Red Zone Trips", "Situational", scope="team"),
    _stat("red_zone_scores", "Red Zone Scores", "Situational", scope="team"),
    _stat("red_zone_scoring_percentage", "Red Zone Scoring %", "Situational", "percentage", "ratio", True, scope="team"),
    _stat("goal_to_go_attempts", "Goal-to-Go Trips", "Situational", scope="team"),
    _stat("goal_to_go_scores", "Goal-to-Go Scores", "Situational", scope="team"),
    _stat("goal_to_go_scoring_percentage", "Goal-to-Go Scoring %", "Situational", "percentage", "ratio", True, scope="team"),
    _stat("turnovers", "Turnovers", "Team Defense", scope="team"),
    _stat("takeaways", "Takeaways", "Team Defense", scope="team"),
    _stat("turnover_margin", "Turnover Margin", "Team Defense", scope="team", derived=True),
    _stat("sacks_allowed_team", "Sacks Allowed", "Team Offense", scope="team"),
    _stat("sacks_team", "Team Sacks", "Team Defense", scope="team"),
    _stat("tackles_for_loss_team", "Team Tackles for Loss", "Team Defense", scope="team"),
    _stat("safeties_team", "Safeties", "Team Defense", scope="team"),
    _stat("blocked_kicks", "Blocked Kicks", "Special Teams", scope="team"),
    _stat("kickoff_return_yards_team", "Kickoff Return Yards", "Special Teams", "yards", scope="team"),
    _stat("punt_return_yards_team", "Punt Return Yards", "Special Teams", "yards", scope="team"),
    _stat("punts_team", "Punts", "Special Teams", scope="team"),
    _stat("gross_punt_yards_team", "Gross Punt Yards", "Special Teams", "yards", scope="team"),
    _stat("net_punt_yards_team", "Net Punt Yards", "Special Teams", "yards", scope="team"),
    _stat("time_of_possession_seconds", "Time of Possession", "Situational", "seconds", scope="team"),
    _stat("penalties_team", "Penalties", "Discipline", scope="team"),
    _stat("penalty_yards_team", "Penalty Yards", "Discipline", "yards", scope="team"),
    _stat("explosive_plays", "Explosive Plays", "Advanced", scope="team"),
    _stat("plays_20_plus_yards", "Plays of 20+ Yards", "Advanced", scope="team"),
    _stat("plays_40_plus_yards", "Plays of 40+ Yards", "Advanced", scope="team"),
    _stat("points_per_drive", "Points per Drive", "Advanced", "points_per_drive", "ratio", True, scope="team"),
    _stat("yards_per_drive", "Yards per Drive", "Advanced", "yards_per_drive", "ratio", True, scope="team"),
    _stat("team_fumbles", "Team Fumbles", "Ball Security", scope="team"),
    _stat("team_fumbles_lost", "Team Fumbles Lost", "Ball Security", scope="team"),
    _stat("kickoffs_team", "Team Kickoffs", "Special Teams", scope="team"),
    _stat("kickoff_yards_team", "Team Kickoff Yards", "Special Teams", "yards", scope="team"),
    _stat("kickoff_returns_team", "Team Kickoff Returns", "Special Teams", scope="team"),
    _stat("kickoff_return_touchdowns_team", "Team Kickoff Return Touchdowns", "Special Teams", scope="team"),
    _stat("punt_returns_team", "Team Punt Returns", "Special Teams", scope="team"),
    _stat("punt_return_touchdowns_team", "Team Punt Return Touchdowns", "Special Teams", scope="team"),
    _stat("interceptions_team", "Team Interceptions", "Team Defense", scope="team"),
    _stat("interception_return_yards_team", "Team Interception Return Yards", "Team Defense", "yards", scope="team"),
    _stat("interception_return_touchdowns_team", "Team Interception Return Touchdowns", "Team Defense", scope="team"),
    _stat("fumble_returns_team", "Team Fumble Returns", "Team Defense", scope="team"),
    _stat("fumble_return_yards_team", "Team Fumble Return Yards", "Team Defense", "yards", scope="team"),
    _stat("fumble_return_touchdowns_team", "Team Fumble Return Touchdowns", "Team Defense", scope="team"),
    _stat("sack_yards_team", "Team Sack Yards", "Team Defense", "yards", scope="team"),
    _stat("extra_points_made_team", "Team Extra Points Made", "Scoring", scope="team"),
    _stat("extra_point_attempts_team", "Team Extra Point Attempts", "Scoring", scope="team"),
    _stat("two_point_conversions_team", "Team Two-Point Conversions", "Scoring", scope="team"),
    _stat("two_point_attempts_team", "Team Two-Point Attempts", "Scoring", scope="team"),
    _stat("field_goals_made_team", "Team Field Goals Made", "Scoring", scope="team"),
    _stat("field_goal_attempts_team", "Team Field Goal Attempts", "Scoring", scope="team"),
)


ALL_STATS = PLAYER_STATS + TEAM_STATS
STAT_BY_CODE = {stat.code: stat for stat in ALL_STATS}

# Source table groups are not identical to catalog categories. In particular,
# team passing/rushing values belong to Team Offense, not the player Passing
# category. Keep this relationship centralized so the review UI and importer
# enforce the same scope/group rules.
STAT_GROUP_CATEGORIES = {
    "player": {
        "passing": {"Passing"},
        "rushing": {"Rushing"},
        "receiving": {"Receiving"},
        "defense": {"Defense", "Coverage"},
        "punting": {"Punting"},
        "kick_returns": {"Returns"},
        "punt_returns": {"Returns"},
        "kicking": {"Kicking"},
        "scoring": {"Scoring"},
    },
    "team": {
        "passing": {"Team Offense"},
        "rushing": {"Team Offense"},
        "receiving": {"Team Offense"},
        "defense": {"Team Defense"},
        "punting": {"Special Teams"},
        "kick_returns": {"Special Teams"},
        "punt_returns": {"Special Teams"},
        "kicking": {"Special Teams"},
        "scoring": {"Scoring"},
    },
}


def stat_matches_scope_group(stat, scope, group, *, require_group=False):
    """Return whether a direct stat belongs to the requested source context."""
    if stat is None or stat.scope != str(scope or "").casefold() or stat.derived:
        return False
    normalized_group = str(group or "").strip().casefold()
    allowed = STAT_GROUP_CATEGORIES.get(stat.scope, {}).get(normalized_group)
    if allowed is None:
        return not require_group
    return stat.category in allowed


SIGNED_YARDAGE_STAT_CODES = {
    "pass_yards",
    "rush_yards",
    "receiving_yards",
    "team_total_yards",
    "team_rush_yards",
    "team_pass_yards",
    "punt_net_yards",
    "net_punt_yards_team",
    "yards_per_attempt",
    "yards_per_completion",
    "yards_per_rush",
    "yards_per_reception",
    "team_yards_per_play",
    "yards_per_drive",
    "net_punt_average",
}


def categories(scope="player"):
    """Return stable category names in display order."""
    stats = PLAYER_STATS if scope == "player" else TEAM_STATS
    return list(dict.fromkeys(stat.category for stat in stats))


def stats_for_category(category, scope="player", include_derived=False):
    stats = PLAYER_STATS if scope == "player" else TEAM_STATS
    return [
        stat for stat in stats
        if stat.category == category and (include_derived or not stat.derived)
    ]


def validate_stat_value(stat_code, value):
    """Validate a manually entered value; blank remains unknown, zero is valid."""
    if value is None or str(value).strip() == "":
        return None
    stat = STAT_BY_CODE.get(stat_code)
    if stat is None:
        raise KeyError(f"Unknown stat code: {stat_code}")
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{stat.label} must be numeric.")
    if not math.isfinite(numeric):
        raise ValueError(f"{stat.label} must be a finite number.")
    if numeric < 0 and stat.code not in SIGNED_YARDAGE_STAT_CODES:
        raise ValueError(f"{stat.label} cannot be negative.")
    if stat.unit in {"count"} and not numeric.is_integer():
        raise ValueError(f"{stat.label} must be a whole number.")
    return int(numeric) if numeric.is_integer() else numeric

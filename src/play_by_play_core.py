"""
Source-neutral normalization for football play-by-play records.

This module deliberately does not write to the database or guess possession.
Provider adapters should translate their source format into this contract,
then persist the untouched source payload separately for provenance.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
import unicodedata
from typing import Any, Mapping


EVENT_SCRIMMAGE = "scrimmage"
EVENT_KICKOFF = "kickoff"
EVENT_PUNT = "punt"
EVENT_FIELD_GOAL = "field_goal"
EVENT_TRY = "try"
EVENT_PENALTY_ONLY = "penalty_only"
EVENT_NO_PLAY = "no_play"
EVENT_TIMEOUT = "timeout"
EVENT_QUARTER_BREAK = "quarter_break"
EVENT_REPLAY = "replay"
EVENT_ADMIN = "admin"
EVENT_UNKNOWN = "unknown"

EVENT_TYPES = {
    EVENT_SCRIMMAGE,
    EVENT_KICKOFF,
    EVENT_PUNT,
    EVENT_FIELD_GOAL,
    EVENT_TRY,
    EVENT_PENALTY_ONLY,
    EVENT_NO_PLAY,
    EVENT_TIMEOUT,
    EVENT_QUARTER_BREAK,
    EVENT_REPLAY,
    EVENT_ADMIN,
    EVENT_UNKNOWN,
}

# Order matters: narrow non-scrimmage event signals must be checked before
# broad words such as "pass", "run", "play", and "penalty".
_EVENT_PATTERNS = (
    (EVENT_ADMIN, re.compile(r"\b(?:media timeout|commercial break|tv timeout|injury timeout|equipment timeout|measurement|change of possession|start of (?:the )?(?:quarter|half)|coin toss)\b", re.I)),
    (EVENT_TIMEOUT, re.compile(r"\b(?:team\s+)?timeout\b|\bcharged timeout\b", re.I)),
    (EVENT_REPLAY, re.compile(r"\b(?:replay review|under review|call stands|call is confirmed|call overturned)\b", re.I)),
    (EVENT_QUARTER_BREAK, re.compile(r"\b(?:end of (?:the )?(?:1st|2nd|3rd|4th|first|second|third|fourth|quarter|half)|quarter ends|halftime|end of game|game over)\b", re.I)),
    (EVENT_FIELD_GOAL, re.compile(r"\b(?:field goal attempt|field goal is good|field goal no good|field goal blocked|field goal)\b", re.I)),
    (EVENT_KICKOFF, re.compile(r"\b(?:kickoff|kicks off|kicked off)\b", re.I)),
    (EVENT_PUNT, re.compile(r"\b(?:punt|punts|punted)\b", re.I)),
    (EVENT_TRY, re.compile(r"\b(?:two[- ]point conversion|extra point|point after touchdown|PAT attempt|conversion attempt)\b", re.I)),
    (EVENT_NO_PLAY, re.compile(r"^\s*no play\b", re.I)),
    (EVENT_PENALTY_ONLY, re.compile(r"^\s*(?:penalty|flag on the play|officials timeout for penalty)\b", re.I)),
)

_SCRIMMAGE_PATTERNS = (
    re.compile(r"\b(?:rush(?:es|ed)?|run(?:s|ning)?|pass(?:es|ed)?|sack(?:ed)?|kneel(?:s|ed)?|spike(?:s|d)?|scramble(?:s|d)?)\b", re.I),
    re.compile(r"\b(?:incomplete|complete(?:d)? pass|intercept(?:ed|ion)|fumble(?:s|d)?|tackle for loss)\b", re.I),
)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).replace("\xa0", " ")).strip()


def _normalized_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", _clean(value)).casefold()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


@dataclass(frozen=True)
class NormalizedPbpEvent:
    """Canonical event envelope; nullable fields mean unknown, not zero."""

    source_sequence: str | None
    event_type: str
    description: str
    quarter: int | None = None
    clock: str | None = None
    down: int | None = None
    distance: int | None = None
    yardline: str | None = None
    yards_gained: int | None = None
    result: str | None = None
    play_type: str | None = None
    possession_team_external_id: str | None = None
    possession_team_name: str | None = None
    possession_confidence: str = "unassigned"
    source_event_id: str | None = None
    source_order: int | None = None
    raw_payload: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def fingerprint(self) -> str:
        """Stable content fingerprint; not a substitute for source event ID."""
        identity = {
            "sequence": self.source_sequence,
            "type": self.event_type,
            "description": _normalized_text(self.description),
            "quarter": self.quarter,
            "clock": _clean(self.clock),
            "down": self.down,
            "distance": self.distance,
            "yardline": _normalized_text(self.yardline),
            "yards": self.yards_gained,
            "result": _normalized_text(self.result),
        }
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"))
        return sha256(encoded.encode("utf-8")).hexdigest()


def classify_event(description: Any, explicit_type: Any = None) -> str:
    """Classify conservatively; unknown is preferable to false attribution."""
    explicit = _normalized_text(explicit_type).replace(" ", "_")
    aliases = {
        "run": EVENT_SCRIMMAGE,
        "pass": EVENT_SCRIMMAGE,
        "no_play": EVENT_NO_PLAY,
        "penalty": EVENT_PENALTY_ONLY,
        "field_goal_attempt": EVENT_FIELD_GOAL,
        "extra_point": EVENT_TRY,
        "pat": EVENT_TRY,
        "period": EVENT_QUARTER_BREAK,
    }
    if explicit in EVENT_TYPES:
        return explicit
    if explicit in aliases:
        return aliases[explicit]

    text = _clean(description)
    for event_type, pattern in _EVENT_PATTERNS:
        if pattern.search(text):
            return event_type
    if any(pattern.search(text) for pattern in _SCRIMMAGE_PATTERNS):
        return EVENT_SCRIMMAGE
    return EVENT_UNKNOWN


def _first_present(record: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in record and record[key] is not None and _clean(record[key]) != "":
            return record[key]
    return None


def _optional_int(value: Any, field_name: str) -> int | None:
    if value is None or _clean(value) == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer, not a boolean.")
    try:
        return int(value)
    except (TypeError, ValueError):
        match = re.fullmatch(r"\s*(-?\d+)\s*", str(value))
        if match:
            return int(match.group(1))
        raise ValueError(f"{field_name} must be a whole number or blank.")


def normalize_event(record: Mapping[str, Any], source_order: int | None = None) -> NormalizedPbpEvent:
    """
    Normalize a provider-adapted record.

    Accepted aliases are intentionally small and documented. Provider-specific
    parsing belongs in adapters, not in this canonical layer.
    """
    if not isinstance(record, Mapping):
        raise TypeError("Each play-by-play record must be a mapping.")

    description = _clean(
        _first_present(record, "description", "play_description", "text", "play")
    )
    explicit_type = _first_present(record, "event_type", "play_type")
    event_type = classify_event(description, explicit_type)

    # Possession is accepted only when a provider adapter explicitly supplies
    # an offense/possession team. It is never inferred from game home/away,
    # selected perspective, the R/P/N label, or player jersey numbers.
    possession_id = _clean(
        _first_present(record, "possession_team_external_id", "offense_team_external_id")
    ) or None
    possession_name = _clean(
        _first_present(record, "possession_team_name", "offense_team_name")
    ) or None
    explicit_possession = possession_id is not None or possession_name is not None
    if event_type != EVENT_SCRIMMAGE or not explicit_possession:
        possession_id = None
        possession_name = None
        possession_confidence = "unassigned"
    else:
        possession_confidence = "source_explicit"

    return NormalizedPbpEvent(
        source_sequence=_clean(_first_present(record, "source_sequence", "sequence", "play_number")) or None,
        event_type=event_type,
        description=description,
        quarter=_optional_int(record.get("quarter"), "Quarter"),
        clock=_clean(_first_present(record, "clock", "game_time")) or None,
        down=_optional_int(record.get("down"), "Down"),
        distance=_optional_int(record.get("distance"), "Distance"),
        yardline=_clean(_first_present(record, "yardline", "field_position")) or None,
        yards_gained=_optional_int(_first_present(record, "yards_gained", "yards"), "Yards gained"),
        result=_clean(_first_present(record, "result", "result_reason")) or None,
        play_type=_clean(_first_present(record, "play_type", "rpn")) or None,
        possession_team_external_id=possession_id,
        possession_team_name=possession_name,
        possession_confidence=possession_confidence,
        source_event_id=_clean(_first_present(record, "source_event_id", "event_id")) or None,
        source_order=source_order,
        raw_payload=dict(record),
    )


def normalize_events(records: list[Mapping[str, Any]]) -> list[NormalizedPbpEvent]:
    """Normalize an ordered source collection without silently dropping rows."""
    return [
        normalize_event(record, source_order=index)
        for index, record in enumerate(records)
    ]
"""
Source-neutral normalization for football play-by-play records.

This module deliberately does not write to the database or guess possession.
Provider adapters should translate their source format into this contract,
then persist the untouched source payload separately for provenance.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
import unicodedata
from typing import Any, Mapping


EVENT_SCRIMMAGE = "scrimmage"
EVENT_KICKOFF = "kickoff"
EVENT_PUNT = "punt"
EVENT_FIELD_GOAL = "field_goal"
EVENT_TRY = "try"
EVENT_PENALTY_ONLY = "penalty_only"
EVENT_NO_PLAY = "no_play"
EVENT_TIMEOUT = "timeout"
EVENT_QUARTER_BREAK = "quarter_break"
EVENT_REPLAY = "replay"
EVENT_ADMIN = "admin"
EVENT_UNKNOWN = "unknown"

EVENT_TYPES = {
    EVENT_SCRIMMAGE,
    EVENT_KICKOFF,
    EVENT_PUNT,
    EVENT_FIELD_GOAL,
    EVENT_TRY,
    EVENT_PENALTY_ONLY,
    EVENT_NO_PLAY,
    EVENT_TIMEOUT,
    EVENT_QUARTER_BREAK,
    EVENT_REPLAY,
    EVENT_ADMIN,
    EVENT_UNKNOWN,
}

# Order matters: narrow non-scrimmage event signals must be checked before
# broad words such as "pass", "run", "play", and "penalty".
_EVENT_PATTERNS = (
    # Timeline markers must lead the row; a play description may mention an
    # injury timeout or change of possession without becoming an admin event.
    (EVENT_ADMIN, re.compile(r"^\s*(?:media timeout|commercial break|tv timeout|injury timeout|equipment timeout|measurement|change of possession|start of (?:the )?(?:quarter|half)|coin toss)\b", re.I)),
    (EVENT_TIMEOUT, re.compile(r"^\s*(?:(?:team\s+)?timeout|charged timeout)\b", re.I)),
    (EVENT_REPLAY, re.compile(r"\b(?:replay review|under review|call stands|call is confirmed|call overturned)\b", re.I)),
    (EVENT_QUARTER_BREAK, re.compile(r"^\s*(?:end of (?:the )?(?:1st|2nd|3rd|4th|first|second|third|fourth|quarter|half)|quarter ends|halftime|end of game|game over)\b", re.I)),
    # A no-play ruling takes precedence over action words in the penalty text.
    # For example, "No play - holding on the punt" is not a punt event.
    (EVENT_NO_PLAY, re.compile(r"^\s*no play\b", re.I)),
    (EVENT_PENALTY_ONLY, re.compile(
        r"^\s*(?:penalty|flag on the play|officials timeout for penalty|"
        r"false start|delay of game|encroachment|illegal formation|"
        r"illegal motion|illegal shift|illegal substitution|too many men)\b",
        re.I,
    )),
    # Fake punts and fake field goals are scrimmage plays, not kick events.
    (EVENT_SCRIMMAGE, re.compile(r"\bfake\s+(?:punt|field goal)\b", re.I)),
    (EVENT_FIELD_GOAL, re.compile(r"\b(?:field goal attempt|field goal is good|field goal no good|field goal blocked|field goal)\b", re.I)),
    (EVENT_KICKOFF, re.compile(r"\b(?:kickoff|kicks off|kicked off)\b", re.I)),
    (EVENT_PUNT, re.compile(r"\b(?:punt|punts|punted)\b", re.I)),
    (EVENT_TRY, re.compile(r"\b(?:two[- ]point conversion|extra point|point after touchdown|PAT attempt|conversion attempt)\b", re.I)),
)

_SCRIMMAGE_PATTERNS = (
    re.compile(
        r"\b(?:rush(?:es|ed)?|run(?:s|ning)?|"
        r"pass(?:es|ed)?(?=\s+(?:complete|incomplete|to|for|by|from|attempt|intended))|"
        r"sack(?:ed)?|kneel(?:s|ed)?|spike(?:s|d)?|scramble(?:s|d)?)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:incomplete|complete(?:d)? pass|intercept(?:ed|ion)|"
        r"fumble(?:s|d)?|tackle for loss|pass broken up|pass defended)\b",
        re.I,
    ),
)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).replace("\xa0", " ")).strip()


def _normalized_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", _clean(value)).casefold()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


@dataclass(frozen=True)
class NormalizedPbpEvent:
    """Canonical event envelope; nullable fields mean unknown, not zero."""

    source_sequence: str | None
    event_type: str
    description: str
    quarter: int | None = None
    clock: str | None = None
    down: int | None = None
    distance: int | None = None
    yardline: str | None = None
    yards_gained: int | None = None
    result: str | None = None
    play_type: str | None = None
    possession_team_external_id: str | None = None
    possession_team_name: str | None = None
    possession_confidence: str = "unassigned"
    source_event_id: str | None = None
    source_order: int | None = None
    raw_payload: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def fingerprint(self) -> str:
        """Stable content fingerprint; not a substitute for source event ID."""
        identity = {
            "sequence": self.source_sequence,
            "type": self.event_type,
            "description": _normalized_text(self.description),
            "quarter": self.quarter,
            "clock": _clean(self.clock),
            "down": self.down,
            "distance": self.distance,
            "yardline": _normalized_text(self.yardline),
            "yards": self.yards_gained,
            "result": _normalized_text(self.result),
        }
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"))
        return sha256(encoded.encode("utf-8")).hexdigest()


def classify_event(description: Any, explicit_type: Any = None) -> str:
    """Classify conservatively; unknown is preferable to false attribution."""
    explicit = _normalized_text(explicit_type).replace(" ", "_")
    aliases = {
        "run": EVENT_SCRIMMAGE,
        "pass": EVENT_SCRIMMAGE,
        "no_play": EVENT_NO_PLAY,
        "penalty": EVENT_PENALTY_ONLY,
        "field_goal_attempt": EVENT_FIELD_GOAL,
        "extra_point": EVENT_TRY,
        "pat": EVENT_TRY,
        "period": EVENT_QUARTER_BREAK,
    }
    text = _clean(description)
    # A no-play ruling invalidates the apparent action even if the provider
    # supplied a broad event label such as "punt" or "field goal".
    if re.match(r"^\s*no play\b", text, re.I):
        return EVENT_NO_PLAY
    if (
        explicit in {EVENT_KICKOFF, EVENT_PUNT, EVENT_FIELD_GOAL, EVENT_TRY}
        and re.search(r"\bfake\s+(?:punt|field goal)\b", text, re.I)
    ):
        return EVENT_SCRIMMAGE
    if explicit in EVENT_TYPES and explicit != EVENT_UNKNOWN:
        return explicit
    if explicit in aliases:
        return aliases[explicit]
    for event_type, pattern in _EVENT_PATTERNS:
        if pattern.search(text):
            return event_type
    if any(pattern.search(text) for pattern in _SCRIMMAGE_PATTERNS):
        return EVENT_SCRIMMAGE
    return EVENT_UNKNOWN


def _first_present(record: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in record and record[key] is not None and _clean(record[key]) != "":
            return record[key]
    return None


def _optional_int(value: Any, field_name: str) -> int | None:
    if value is None or _clean(value) == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer, not a boolean.")
    try:
        return int(value)
    except (TypeError, ValueError):
        match = re.fullmatch(
            r"\s*(-?\d+)(?:st|nd|rd|th)?\s*",
            str(value),
            re.I,
        )
        if match:
            return int(match.group(1))
        raise ValueError(f"{field_name} must be a whole number or blank.")


def normalize_event(record: Mapping[str, Any], source_order: int | None = None) -> NormalizedPbpEvent:
    """
    Normalize a provider-adapted record.

    Accepted aliases are intentionally small and documented. Provider-specific
    parsing belongs in adapters, not in this canonical layer.
    """
    if not isinstance(record, Mapping):
        raise TypeError("Each play-by-play record must be a mapping.")

    description = _clean(
        _first_present(record, "description", "play_description", "text", "play")
    )
    explicit_type = _first_present(record, "event_type", "play_type")
    event_type = classify_event(description, explicit_type)

    # Possession is accepted only when a provider adapter explicitly supplies
    # an offense/possession team. It is never inferred from game home/away,
    # selected perspective, the R/P/N label, or player jersey numbers.
    possession_id = _clean(
        _first_present(record, "possession_team_external_id", "offense_team_external_id")
    ) or None
    possession_name = _clean(
        _first_present(record, "possession_team_name", "offense_team_name")
    ) or None
    explicit_possession = possession_id is not None or possession_name is not None
    if event_type != EVENT_SCRIMMAGE or not explicit_possession:
        possession_id = None
        possession_name = None
        possession_confidence = "unassigned"
    else:
        possession_confidence = "source_explicit"

    return NormalizedPbpEvent(
        source_sequence=_clean(_first_present(record, "source_sequence", "sequence", "play_number")) or None,
        event_type=event_type,
        description=description,
        quarter=_optional_int(record.get("quarter"), "Quarter"),
        clock=_clean(_first_present(record, "clock", "game_time")) or None,
        down=_optional_int(record.get("down"), "Down"),
        distance=_optional_int(record.get("distance"), "Distance"),
        yardline=_clean(_first_present(record, "yardline", "field_position")) or None,
        yards_gained=_optional_int(_first_present(record, "yards_gained", "yards"), "Yards gained"),
        result=_clean(_first_present(record, "result", "result_reason")) or None,
        play_type=_clean(_first_present(record, "play_type", "rpn")) or None,
        possession_team_external_id=possession_id,
        possession_team_name=possession_name,
        possession_confidence=possession_confidence,
        source_event_id=_clean(_first_present(record, "source_event_id", "event_id")) or None,
        source_order=source_order,
        raw_payload=dict(record),
    )


def normalize_events(records: list[Mapping[str, Any]]) -> list[NormalizedPbpEvent]:
    """Normalize an ordered source collection without silently dropping rows."""
    return [
        normalize_event(record, source_order=index)
        for index, record in enumerate(records)
    ]

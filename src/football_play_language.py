"""Evidence-led football language interpretation for PBP descriptions.

This module records source-span evidence. It deliberately does not infer a
possession team, participant identity, scoring credit, or drive boundary.
Those require structured fields and sequence-level reconciliation.
"""
from __future__ import annotations

import re
from typing import Any


# Keep rules specific. Broad words such as "pass", "run", and "safety" can
# occur in penalty names, ordinary prose, or player descriptions.
_RULES = (
    ("offensive_action", "offense", "pass", r"\b(pass(?:es|ed)?(?!\s+(?:interference|defended|broken up))|throw(?:s|ing)?|threw)\b"),
    ("pass_outcome", "offense", "completion", r"\b(completion|complete(?:d)? pass|pass complete)\b"),
    ("pass_outcome", "offense", "incompletion", r"\b(incomplete(?:d)? pass|pass incomplete|incompletion)\b"),
    ("offensive_action", "offense", "rush", r"\b(rush(?:es|ed|ing)?|run(?:s|ning)?|ran|scrambl(?:e|ed|ing)|kneel(?:s|ed|ing)?|spik(?:e|es|ed|ing))\b"),
    ("defensive_action", "defense", "tackle", r"\b(tackl(?:e|ed|ing))\b"),
    ("defensive_action", "defense", "sack", r"\b(sack(?:s|ed|ing))\b"),
    ("defensive_action", "defense", "pass_defense", r"\b(pass broken up|pass defended|breaks? up the pass|knocks? down the pass)\b"),
    ("defensive_action", "defense", "interception", r"\b(intercept(?:s|ed|ion)|picked off)\b"),
    ("turnover_evidence", "contextual", "fumble", r"\b(fumbl(?:e|es|ed|ing))\b"),
    ("turnover_evidence", "contextual", "recovery", r"\b(recover(?:s|ed|y)|recovered)\b"),
    ("special_teams_action", "special_teams", "punt", r"\b(punt(?:s|ed|ing))\b"),
    ("special_teams_action", "special_teams", "kickoff", r"\b(kickoff|kicks off|kicked off)\b"),
    ("special_teams_action", "special_teams", "field_goal", r"\b(field goal|field-goal)\b"),
    ("special_teams_action", "special_teams", "extra_point", r"\b(extra point|point after touchdown|PAT)\b"),
    ("return_action", "contextual", "return", r"\b(return(?:s|ed|ing)|fair catch)\b"),
    ("penalty", "contextual", "penalty", r"\b(penalty|holding|false start|offside|offsides|pass interference|personal foul|roughing|delay of game|encroachment|illegal formation|targeting|unsportsmanlike conduct|illegal use of hands)\b"),
    ("scoring_evidence", "contextual", "touchdown", r"(?<!after )\b(touchdown|TD)\b"),
    ("scoring_evidence", "contextual", "safety", r"\b(?:safety(?=$|[.,;])|safety (?:is scored|awarded)|two points awarded)\b"),
    ("scoring_evidence", "contextual", "made_kick", r"\b(field goal is good|extra point is good|PAT is good)\b"),
    ("administrative_event", "contextual", "timeout", r"\b(timeout|time out)\b"),
    ("administrative_event", "contextual", "review", r"\b(under review|play reviewed|review confirms|call stands|call is reversed)\b"),
    ("no_play_evidence", "contextual", "no_play", r"\b(no play|play nullified|play is nullified)\b"),
)

_NEGATION = re.compile(
    r"\b(?:no|not|never|without|ruled out|overturned|did not)\b"
    r"(?:\s+\w+){0,4}\s*$",
    re.I,
)


def _negated(text: str, start: int, end: int) -> bool:
    # Punctuation ends the scope, preventing "no penalty; touchdown" from
    # suppressing the touchdown. Also recognize postposed ruling reversals.
    prefix = text[max(0, start - 64):start]
    clause = re.split(r"[;,.!?]", prefix)[-1]
    # "No play due to a false start" negates the snap/play, not the
    # penalty phrase that explains why the play was nullified.
    if re.search(r"\\bno\\s+play\\b", clause, re.I):
        return False
    if _NEGATION.search(clause):
        return True
    suffix = re.split(r"[;,.!?]", text[end:end + 40])[0]
    return bool(re.match(
        r"\s*(?:(?:was|is|has been)\s+)?(?:overturned|ruled out|wiped out|negated)\b",
        suffix,
        re.I,
    ))


def _named_actor_after(text: str, start: int) -> bool:
    """Detect a textual 'by X' attribution, not whether X is a team."""
    tail = text[start:]
    return bool(re.match(
        r"\s+by\s+(?:[A-Z][\w.'-]*|[a-z][\w.'-]*)"
        r"(?:\s+(?:[A-Z][\w.'-]*|[a-z][\w.'-]*)){0,3}\b",
        tail,
        re.I,
    ))


def interpret_football_language(description: Any) -> dict:
    """Return multi-label evidence and conservative possession indicators."""
    text = str(description or "")
    evidence = []
    for category, phase, code, pattern in _RULES:
        for match in re.finditer(pattern, text, re.I):
            negated = _negated(text, match.start(), match.end())
            evidence.append({
                "category": category,
                "phase": phase,
                "code": code,
                "matched_text": match.group(0),
                "start": match.start(),
                "end": match.end(),
                "negated": negated,
                "status": "negated_evidence" if negated else "evidence",
            })

    evidence.sort(key=lambda item: (item["start"], item["end"], item["code"]))
    active = [item for item in evidence if not item["negated"]]
    categories = sorted({item["category"] for item in active})
    phases = sorted({item["phase"] for item in active if item["phase"] != "contextual"})
    turnover_terms = [item for item in active if item["category"] == "turnover_evidence"]
    interception_terms = [item for item in active if item["code"] == "interception"]
    change_terms = turnover_terms + interception_terms

    if not change_terms:
        possession_status = "no_change_signal_detected"
    elif any(_named_actor_after(text, item["end"]) for item in change_terms):
        # Attribution is preserved as evidence only. A player name is not a
        # team identity, and an interception/fumble is not a drive transition.
        possession_status = "change_evidence_with_named_actor"
    else:
        possession_status = "possible_change_unconfirmed"

    return {
        "description": text,
        "evidence": evidence,
        "active_categories": categories,
        "active_phases": phases,
        "possession_status": possession_status,
        "possession_assignment": None,
        "drive_boundary": None,
        "limitations": [
            "Language matches are evidence, not verified play outcomes.",
            "A fumble or interception does not assign the next possession.",
            "A named actor is not necessarily a team or the credited recovering player.",
            "Negated matches are retained but excluded from active categories.",
            "Participant roles and stat credits require separate structured evidence.",
            "Drive boundaries require sequence-level reconciliation.",
        ],
    }

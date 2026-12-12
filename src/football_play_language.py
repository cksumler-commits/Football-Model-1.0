"""Evidence-led football language interpretation for PBP descriptions.

This module recognizes vocabulary and its location in the source text. It does
not decide possession, participant identity, scoring credit, or drive boundaries.
Those require structured source fields and sequence-level reconciliation.
"""
from __future__ import annotations

import re
from typing import Any


_RULES = (
    ("offensive_action", "offense", "pass", r"\b(pass(?:es|ed)?|throw(?:s|ing)?|threw|complete(?:d)? pass|incomplete pass)\b"),
    ("offensive_action", "offense", "rush", r"\b(rush(?:es|ed)?|rushing|run(?:s|ning)?|ran|scrambl(?:e|ed|ing)|kneel(?:s|ed)?|spike(?:s|d)?)\b"),
    ("defensive_action", "defense", "tackle", r"\b(tackl(?:e|ed|ing)|tackle for loss)\b"),
    ("defensive_action", "defense", "sack", r"\b(sack(?:s|ed)?)\b"),
    ("defensive_action", "defense", "pass_defense", r"\b(pass broken up|pass defended|breaks? up the pass)\b"),
    ("defensive_action", "defense", "interception", r"\b(intercept(?:s|ed|ion)|picked off)\b"),
    ("turnover_evidence", "defense", "fumble", r"\b(fumbl(?:e|es|ed|ing))\b"),
    ("turnover_evidence", "defense", "recovery", r"\b(recover(?:s|ed|y) by|recovered)\b"),
    ("special_teams_action", "special_teams", "punt", r"\b(punt(?:s|ed|ing)?)\b"),
    ("special_teams_action", "special_teams", "kickoff", r"\b(kickoff|kicks off|kicked off)\b"),
    ("special_teams_action", "special_teams", "field_goal", r"\b(field goal|field-goal)\b"),
    ("special_teams_action", "special_teams", "extra_point", r"\b(extra point|point after touchdown|PAT)\b"),
    ("special_teams_action", "special_teams", "return", r"\b(return(?:s|ed|ing)|fair catch)\b"),
    ("penalty", "contextual", "penalty", r"\b(penalty|holding|false start|offside|offsides|pass interference|personal foul|roughing|delay of game|encroachment|illegal formation|targeting)\b"),
    ("scoring_evidence", "contextual", "touchdown", r"\b(touchdown|\bTD\b)\b"),
    ("scoring_evidence", "contextual", "safety", r"\b(safety)\b"),
    ("scoring_evidence", "contextual", "made_kick", r"\b(field goal is good|extra point is good|PAT is good)\b"),
)

_NEGATION = re.compile(
    r"\b(no|not|never|without|ruled out|overturned|stands as incomplete)\b"
    r"(?:\W+\w+){0,4}\W*$",
    re.I,
)
_NEGATED_PHRASE = re.compile(r"\b(no|not)\s+(?:interception|fumble|touchdown|safety)\b", re.I)


def _negated(text: str, start: int) -> bool:
    prefix = text[max(0, start - 48):start]
    # Negation scope ends at punctuation; do not let "no penalty" negate a
    # later touchdown or action in the next clause.
    clause = re.split(r"[;,.!?]", prefix)[-1]
    return bool(re.search(
        r"\\b(?:no|not|never|without|ruled out|overturned)\\b"
        r"(?:\\s+\\w+){0,3}\\s*$",
        clause,
        re.I,
    ))


def interpret_football_language(description: Any) -> dict:
    """Return multi-label, source-span evidence without asserting game state."""
    text = str(description or "")
    evidence = []
    for category, phase, code, pattern in _RULES:
        for match in re.finditer(pattern, text, re.I):
            negated = _negated(text, match.start())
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

    active = [item for item in evidence if not item["negated"]]
    categories = sorted({item["category"] for item in active})
    phases = sorted({item["phase"] for item in active if item["phase"] != "contextual"})
    turnover_terms = [item for item in active if item["category"] == "turnover_evidence"]
    recovery_terms = [item for item in turnover_terms if item["code"] == "recovery"]
    interception_terms = [item for item in active if item["code"] == "interception"]

    if turnover_terms or interception_terms:
        possession_status = "possible_change_unconfirmed"
        # Even a recovery phrase is not enough to assign a team unless the
        # source provides an identifiable recovering/intercepting team.
        if re.search(r"\b(?:recovered|recovery|intercepted)\s+by\s+[A-Z][\w.'-]*(?:\s+[A-Z][\w.'-]*){0,2}", text):
            possession_status = "change_evidence_with_named_recovery"
    else:
        possession_status = "no_change_signal_detected"

    return {
        "description": text,
        "evidence": evidence,
        "active_categories": categories,
        "active_phases": phases,
        "possession_status": possession_status,
        "limitations": [
            "Language matches are evidence, not verified play outcomes.",
            "A fumble or interception does not assign the next possession.",
            "Negated matches are retained but excluded from active categories.",
            "Participant roles and stat credits require separate structured evidence.",
        ],
    }

"""Reconstruct meaningful game-source content for the PBP review workbench.

This is an importer-side representation: it keeps source facts, identity candidates,
and team attribution separate from canonical play records and database persistence.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from difflib import SequenceMatcher
from collections.abc import Mapping


_METADATA_TERMS = {
    "game_metadata", "game_info", "metadata", "venue", "weather", "officials",
    "game_information", "game_details", "team_information", "scoring_summary",
    "team_statistics", "player_statistics", "drive_summary", "participation",
    "roster", "game_events",
}
_PLAYER_FIELDS = {
    "player", "player name", "name", "athlete", "participant", "player_name",
    "rusher", "passer", "receiver", "target", "tackler", "returner", "kicker",
    "punter", "holder", "long snapper", "snapper", "gunner", "blocker",
    "assist tackler", "sack player", "forced fumble", "fumble recovery",
    "coverage player", "kick returner", "punt returner",
}
_SOURCE_PLAYER_ID_FIELDS = {
    "athlete id", "athlete_id", "player key", "player_key",
    "player identifier", "player_identifier", "player ref", "player_ref",
    "source player id", "source_player_id", "provider player id",
    "provider_player_id", "external player id", "external_player_id",
    "participant id", "participant_id",
}
_TEAM_FIELDS = {"team", "team name", "school", "squad", "possession", "offense", "defense"}
_TEAM_ATTRIBUTION_FIELDS = {
    "home_team": "home_team",
    "home_team_name": "home_team",
    "away_team": "away_team",
    "away_team_name": "away_team",
    "possession_team": "possession_team",
    "possession_team_name": "possession_team",
    "possession": "possession_team",
    "offense": "offensive_team",
    "offense_team": "offensive_team",
    "offensive_team": "offensive_team",
    "offense_team_name": "offensive_team",
    "offensive_team_name": "offensive_team",
    "defense": "defensive_team",
    "defense_team": "defensive_team",
    "defensive_team": "defensive_team",
    "defense_team_name": "defensive_team",
    "defensive_team_name": "defensive_team",
    "credited_team": "credited_team",
    "credited_team_name": "credited_team",
    "stat_team": "credited_team",
    "stat_credit_team": "credited_team",
    "stat_credit_team_name": "credited_team",
    "score_team": "scoring_team",
    "scoring_team": "scoring_team",
    "scoring_team_name": "scoring_team",
    "touchdown_team": "scoring_team",
    "touchdown_team_name": "scoring_team",
    "turnover_team": "turnover_team",
    "turnover_team_name": "turnover_team",
    "intercepting_team": "turnover_team",
    "interception_team": "turnover_team",
    "fumble_recovery_team": "turnover_team",
    "defensive_score_team": "defensive_scoring_team",
    "defensive_touchdown_team": "defensive_scoring_team",
    "penalty_team": "penalty_responsible_team",
    "penalty_team_name": "penalty_responsible_team",
    "penalty_responsible_team": "penalty_responsible_team",
    "kicking_team": "kicking_team",
    "kicking_team_name": "kicking_team",
    "kickoff_team": "kicking_team",
    "kickoff_team_name": "kicking_team",
    "punting_team": "punting_team",
    "punt_team": "punting_team",
    "punt_team_name": "punting_team",
    "receiving_team": "receiving_team",
    "receiving_team_name": "receiving_team",
    "return_team": "return_team",
    "return_team_name": "return_team",
    "punt_return_team": "punt_return_team",
    "punt_return_team_name": "punt_return_team",
    "kick_return_team": "kick_return_team",
    "kick_return_team_name": "kick_return_team",
    "blocking_team": "special_teams_blocking_team",
    "special_teams_blocking_team": "special_teams_blocking_team",
}
_JERSEY_FIELDS = {"no", "number", "jersey", "jersey number", "#"}
_ROLE_FIELDS = {
    "passer": "passer", "qb": "passer", "rusher": "ball_carrier", "ball_carrier": "ball_carrier",
    "ball carrier": "ball_carrier", "receiver": "receiver", "target": "target",
    "tackler": "tackler", "assist tackler": "assist_tackler", "assist_tackler": "assist_tackler",
    "sack": "sack_player", "sack player": "sack_player", "sack_player": "sack_player",
    "interceptor": "interceptor", "forced fumble": "forced_fumble_player",
    "forced_fumble": "forced_fumble_player", "forced_fumble_player": "forced_fumble_player",
    "fumble recovery": "fumble_recovery_player",
    "fumble_recovery": "fumble_recovery_player",
    "fumble_recovery_player": "fumble_recovery_player",
    "returner": "returner", "kick returner": "kick_returner", "kick_returner": "kick_returner",
    "punt returner": "punt_returner", "punt_returner": "punt_returner",
    "kicker": "kicker", "punter": "punter",
    "holder": "holder", "long snapper": "long_snapper", "long_snapper": "long_snapper", "snapper": "long_snapper",
    "gunner": "gunner", "blocker": "blocker", "coverage player": "coverage_player",
    "coverage_player": "coverage_player",
}


def _norm(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def _key(value):
    return _norm(value).replace(" ", "_")


def _rows(section):
    headers = section.get("headers") or []
    for index, row in enumerate(section.get("rows") or [], start=1):
        values = row.get("values") if isinstance(row, dict) else row
        if isinstance(values, dict):
            pairs = [(str(k), v) for k, v in values.items()]
        else:
            values = list(values or [])
            pairs = [(str(headers[i]) if i < len(headers) else f"Column {i + 1}", v)
                     for i, v in enumerate(values)]
        yield row, pairs, index


def _team_candidates(value, teams):
    """Resolve explicit team labels conservatively; never substring-match short aliases."""
    text = _norm(value)
    if not text:
        return []
    matches = []
    for team in teams:
        aliases = [team.get("name"), team.get("abbreviation"), *(team.get("aliases") or [])]
        for alias in aliases:
            normalized = _norm(alias)
            if not normalized:
                continue
            # Full team names may appear inside a longer source label. Short
            # abbreviations must match the complete normalized value.
            if normalized == text or (len(normalized) >= 5 and
                                      re.search(rf"\b{re.escape(normalized)}\b", text)):
                matches.append(team)
                break
    return matches


def _player_name_keys(participant):
    """Return explicit roster-name variants without fuzzy-merging identities."""
    first = participant.get("first_name")
    middle = participant.get("middle_name")
    last = participant.get("last_name")
    suffix = participant.get("suffix")
    # Imported/game participants may provide only a canonical full_name.
    # Derive conservative first/last tokens so initial-plus-surname forms
    # remain matchable without enabling fuzzy spelling matches.
    full_tokens = _norm(participant.get("full_name")).split()
    if len(full_tokens) >= 2:
        first = first or full_tokens[0]
        last = last or full_tokens[-1]
    names = [
        participant.get("full_name"),
        " ".join(filter(None, (first, last))),
        " ".join(filter(None, (first, middle, last))),
        " ".join(filter(None, (first, last, suffix))),
        " ".join(filter(None, (first, middle, last, suffix))),
        f"{str(first).strip()[:1]}. {last}" if first and last else None,
        f"{str(first).strip()[:1]} {last}" if first and last else None,
        participant.get("preferred_name"),
        participant.get("display_name"),
    ]
    aliases = participant.get("aliases") or participant.get("name_aliases") or []
    if isinstance(aliases, (str, dict)):
        aliases = [aliases]
    for alias in aliases:
        if isinstance(alias, dict):
            alias = alias.get("name") or alias.get("alias") or alias.get("value")
        if alias:
            names.append(alias)
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    variants = set()
    for name in names:
        normalized = _norm(name)
        if not normalized:
            continue
        variants.add(normalized)
        tokens = normalized.split()
        if len(tokens) > 1 and tokens[-1] in suffixes:
            variants.add(" ".join(tokens[:-1]))
        if len(tokens) > 1:
            variants.add(" ".join(reversed(tokens)))
    return variants


def _player_name_match_method(name, participant):
    key = _norm(name)
    first = participant.get("first_name")
    middle = participant.get("middle_name")
    last = participant.get("last_name")
    suffix = participant.get("suffix")
    full_tokens = _norm(participant.get("full_name")).split()
    if len(full_tokens) >= 2:
        first = first or full_tokens[0]
        last = last or full_tokens[-1]
    exact_names = [
        participant.get("full_name"),
        " ".join(filter(None, (first, last))),
        " ".join(filter(None, (first, middle, last))),
        " ".join(filter(None, (first, last, suffix))),
        " ".join(filter(None, (first, middle, last, suffix))),
    ]
    if key and key in {_norm(value) for value in exact_names if value}:
        return "exact_name"

    preferred = [
        participant.get("preferred_name"),
        participant.get("display_name"),
    ]
    if key and key in {_norm(value) for value in preferred if value}:
        return "preferred_name"

    aliases = participant.get("aliases") or participant.get("name_aliases") or []
    if isinstance(aliases, (str, dict)):
        aliases = [aliases]
    alias_keys = set()
    for alias in aliases:
        if isinstance(alias, dict):
            alias = alias.get("name") or alias.get("alias") or alias.get("value")
        if alias:
            alias_keys.add(_norm(alias))
    if key and key in alias_keys:
        return "verified_alias"

    initials = {
        _norm(f"{str(first).strip()[:1]}. {last}"),
        _norm(f"{str(first).strip()[:1]} {last}"),
    } if first and last else set()
    if key and key in initials:
        return "initial_abbreviation"
    return "normalized_name_variant"


def _match_player(name, participants, team_matches=None, jersey_number=None):
    """Return name candidates, narrowed only by corroborating jersey/team evidence."""
    key = _norm(name)
    if not key:
        return [], [], False
    matches = []
    for participant in participants:
        variants = _player_name_keys(participant)
        if key in variants or (
            len(key.split()) >= 2
            and any(set(key.split()) == set(variant.split()) for variant in variants)
        ):
            matches.append(participant)

    original = list(matches)
    context_conflict = False
    jersey = str(jersey_number).strip().lstrip("#") if jersey_number not in (None, "") else ""
    if jersey:
        by_number = [
            player for player in matches
            if str(player.get("jersey_number_snapshot") or player.get("jersey_number") or "").strip().lstrip("#") == jersey
        ]
        if by_number:
            matches = by_number
        elif matches:
            context_conflict = True

    source_team_ids = {team.get("id") for team in (team_matches or []) if team.get("id") is not None}
    if source_team_ids:
        by_team = [player for player in matches if player.get("team_id") in source_team_ids]
        if by_team:
            matches = by_team
        elif matches:
            context_conflict = True
    return ([] if context_conflict else matches), original, context_conflict



def _near_name_candidates(name, participants):
    """Return spelling suggestions without treating them as identity matches."""
    query = _norm(name).split()
    if not query:
        return []
    suggestions = []
    seen = set()
    for participant in participants or []:
        pid = participant.get("player_id", participant.get("id"))
        if pid is None:
            continue
        for variant in _player_name_keys(participant):
            tokens = variant.split()
            if len(tokens) != len(query):
                continue
            differences = [(left, right) for left, right in zip(query, tokens) if left != right]
            if len(differences) != 1:
                continue
            left, right = differences[0]
            if min(len(left), len(right)) < 4 or abs(len(left) - len(right)) > 2:
                continue
            if SequenceMatcher(None, left, right).ratio() < 0.84:
                continue
            if pid not in seen:
                seen.add(pid)
                suggestions.append({
                    "player_id": pid,
                    "full_name": participant.get("full_name") or variant,
                    "matched_variant": variant,
                    "match_method": "near_spelling_candidate",
                })
            break
    return suggestions


def _participant_source_ids(participant):
    """Collect explicitly namespaced external identifiers from a participant."""
    values = []
    for field in (
        "source_player_id", "provider_player_id", "external_player_id",
        "source_participant_id", "provider_participant_id",
    ):
        value = participant.get(field)
        if value not in (None, ""):
            values.append(str(value).strip())
    for field in ("source_ids", "provider_ids", "external_ids"):
        raw = participant.get(field)
        if isinstance(raw, Mapping):
            values.extend(str(value).strip() for value in raw.values() if value not in (None, ""))
        elif isinstance(raw, (list, tuple, set)):
            values.extend(
                str(item.get("value") or item.get("id") or "").strip()
                for item in raw if isinstance(item, Mapping)
            )
    return {value for value in values if value}


def _source_field_confidence(record, source_page=None):
    """Describe extraction confidence without equating OCR with selectable text."""
    record = record if isinstance(record, Mapping) else {}
    diagnostics = []
    coverage = record.get("source_coverage")
    if isinstance(coverage, Mapping):
        diagnostics.extend(
            item for item in coverage.get("page_extraction_diagnostics", [])
            if isinstance(item, Mapping)
        )
    page_diagnostic = record.get("source_page_extraction_diagnostic")
    if isinstance(page_diagnostic, Mapping):
        diagnostics.append(page_diagnostic)
    for diagnostic in diagnostics:
        if source_page is not None and diagnostic.get("page_number") != source_page:
            continue
        if diagnostic.get("ocr_status") == "succeeded" and diagnostic.get("ocr_added_line_count", 0):
            return {
                "confidence": None,
                "confidence_basis": "ocr_assisted_source_text_requires_review",
                "confidence_status": "not_scored_ocr_assisted",
            }
    mode = str(record.get("source_extraction_mode") or "").casefold()
    if mode in {"pdf_ocr", "pdf_text_ocr_supplement"}:
        return {
            "confidence": None,
            "confidence_basis": "ocr_assisted_source_text_requires_review",
            "confidence_status": "not_scored_ocr_assisted",
        }
    if mode == "pdf_text":
        return {
            "confidence": 1.0,
            "confidence_basis": "selectable_pdf_text_verbatim",
            "confidence_status": "scored_selectable_text",
        }
    return {
        "confidence": 1.0,
        "confidence_basis": "verbatim_source_value",
        "confidence_status": "scored_verbatim_source",
    }


def _row_field_coverage_metrics(facts):
    """Count distinct source rows with at least one field in each state.

    State counts intentionally overlap: a row can contain mapped, unresolved,
    and excluded fields simultaneously. Field counts are reported separately.
    """
    row_states = {}
    for fact in facts or []:
        evidence_ref = str(fact.get("evidence_ref") or "")
        if "/row:" not in evidence_ref or "/column:" not in evidence_ref:
            continue
        row_ref = evidence_ref.rsplit("/column:", 1)[0]
        states = row_states.setdefault(row_ref, set())
        interpretation = fact.get("interpretation_status")
        mapping = fact.get("mapping_status")
        extraction = fact.get("extraction_status")
        if interpretation in {"interpreted", "resolved"}:
            states.add("interpreted")
        if mapping in {"mapped", "accepted"}:
            states.add("mapped")
        if (
            interpretation in {"unresolved", "conflict"}
            or mapping in {"unresolved", "unmapped", "conflict"}
            or extraction in {"unresolved", "partial", "failed"}
        ):
            states.add("unresolved")
        if extraction == "excluded" or mapping == "excluded":
            states.add("excluded")
    return {
        "rows_with_extracted_fields": len(row_states),
        "rows_with_interpreted_fields": sum("interpreted" in states for states in row_states.values()),
        "rows_with_mapped_fields": sum("mapped" in states for states in row_states.values()),
        "rows_with_unresolved_fields": sum("unresolved" in states for states in row_states.values()),
        "rows_with_excluded_fields": sum("excluded" in states for states in row_states.values()),
        "row_metric_semantics": (
            "Distinct source rows with at least one field in each state; counts overlap "
            "when fields in one row have mixed outcomes."
        ),
        "field_processing_stages": {
            "extracted": sum(fact.get("extraction_status") == "extracted" for fact in facts or []),
            "interpreted": sum(fact.get("interpretation_status") in {"interpreted", "resolved"} for fact in facts or []),
            "mapped": sum(fact.get("mapping_status") in {"mapped", "accepted"} for fact in facts or []),
            "unresolved": sum(
                fact.get("interpretation_status") in {"unresolved", "conflict"}
                or fact.get("mapping_status") in {"unresolved", "unmapped", "conflict"}
                or fact.get("extraction_status") in {"unresolved", "partial", "failed"}
                for fact in facts or []
            ),
            "excluded": sum(
                fact.get("extraction_status") == "excluded" or fact.get("mapping_status") == "excluded"
                for fact in facts or []
            ),
        },
    }


def validate_game_identity_team_attributions(teams, team_attributions):
    """Compare source home/away claims with the selected game's team context."""
    teams = [team for team in (teams or []) if isinstance(team, dict)]
    attributions = [
        item for item in (team_attributions or []) if isinstance(item, dict)
    ]
    expected = {
        str(team.get("game_role")): team
        for team in teams
        if team.get("game_role") in {"home", "away"} and team.get("id") is not None
    }
    roles = {}
    for role in ("home", "away"):
        expected_team = expected.get(role)
        source_items = [
            item for item in attributions
            if item.get("attribution_type") == f"{role}_team"
        ]
        candidate_ids = sorted({
            str(team_id)
            for item in source_items
            for team_id in item.get("candidate_team_ids") or []
            if team_id is not None
        })
        selected_ids = sorted({
            str(item.get("selected_team_id"))
            for item in source_items
            if item.get("selected_team_id") is not None
            and item.get("review_status") in {"accepted", "corrected", "confirmed"}
        })
        source_values = [
            item.get("source_value") for item in source_items
            if item.get("source_value") not in (None, "")
        ]
        if expected_team is None:
            status = "not_available"
        elif not source_items:
            status = "not_provided"
        elif selected_ids:
            status = (
                "confirmed_match"
                if len(selected_ids) == 1 and str(expected_team["id"]) in selected_ids
                else "reviewed_conflict"
            )
        elif str(expected_team["id"]) in candidate_ids:
            status = "candidate_match" if len(candidate_ids) == 1 else "ambiguous_candidate"
        elif candidate_ids:
            status = "conflict"
        else:
            status = "unresolved"
        roles[role] = {
            "expected_team_id": expected_team.get("id") if expected_team else None,
            "expected_team_name": expected_team.get("name") if expected_team else None,
            "source_values": source_values,
            "candidate_team_ids": candidate_ids,
            "selected_team_ids": selected_ids,
            "attribution_count": len(source_items),
            "status": status,
        }

    source_candidate_ids = sorted({
        str(team_id)
        for item in attributions
        for team_id in item.get("candidate_team_ids") or []
        if team_id is not None
    })
    expected_team_ids = sorted(
        str(team.get("id")) for team in teams if team.get("id") is not None
    )
    unresolved = [
        {
            "attribution_type": item.get("attribution_type"),
            "source_label": item.get("source_label"),
            "source_value": item.get("source_value"),
            "evidence_ref": item.get("evidence_ref"),
        }
        for item in attributions
        if not item.get("candidate_team_ids")
        and item.get("selected_team_id") is None
    ]
    role_statuses = [item["status"] for item in roles.values()]
    if "reviewed_conflict" in role_statuses or "conflict" in role_statuses:
        overall = "conflict"
    elif "ambiguous_candidate" in role_statuses:
        overall = "ambiguous"
    elif "unresolved" in role_statuses or unresolved:
        overall = "unresolved"
    elif "candidate_match" in role_statuses:
        overall = "candidate_match"
    elif "confirmed_match" in role_statuses:
        overall = "confirmed_match"
    elif all(status == "not_available" for status in role_statuses):
        overall = "not_available"
    else:
        overall = "not_provided"
    return {
        "status": overall,
        "home_team": roles["home"],
        "away_team": roles["away"],
        "expected_team_ids": expected_team_ids,
        "source_team_candidate_ids": source_candidate_ids,
        "unresolved_attributions": unresolved,
        "semantics": (
            "Home/away source names are candidates until explicitly reviewed. "
            "Possession, offense, defense, credited, penalty, return, and special-teams "
            "attributions remain separate dimensions and are not substituted for home/away."
        ),
    }


def build_game_source_document(records, events, *, teams=None, participants=None, drives=None,
                               source_kind="unknown"):
    """Build a bounded, source-linked reconstruction and identity audit."""
    records = records or []
    teams = list(teams or [])
    participants = list(participants or [])
    drives = list(drives or [])
    normalized_events = []
    for event in events or []:
        if isinstance(event, Mapping):
            normalized_events.append(dict(event))
        elif hasattr(event, "to_dict"):
            item = event.to_dict()
            item["source_record"] = item.get("raw_payload") or {}
            normalized_events.append(item)
        else:
            normalized_events.append({
                "source_order": getattr(event, "source_order", None),
                "description": getattr(event, "description", ""),
                "event_type": getattr(event, "event_type", None),
                "quarter": getattr(event, "quarter", None),
                "clock": getattr(event, "clock", None),
                "down": getattr(event, "down", None),
                "distance": getattr(event, "distance", None),
                "yardline": getattr(event, "yardline", None),
                "yards_gained": getattr(event, "yards_gained", None),
                "source_record": getattr(event, "raw_payload", None) or {},
            })
    events = normalized_events

    sections = []
    facts = []
    player_mentions = []
    seen_sections = set()
    for record_index, record in enumerate(records, start=1):
        # Preserve useful top-level game facts too; exclude transport/debug blobs.
        excluded_root_fields = {
            "source_sections", "source_table_inventory", "source_coverage",
            "source_rendered_html", "source_document_text", "document_text",
            "source_text", "raw_html", "html", "url", "source_url",
            "source_record", "proposed_events", "description", "text", "record_kind",
            "source_frame_url", "source_frame_kind", "source_parent_page_url",
            "source_interaction_label", "source_interaction_kind",
            "source_requested_url", "source_resolved_url", "source_http_status",
            "source_content_type", "source_json_response_url",
            "source_json_response_index", "source_json_content_type",
            "source_page", "source_pages", "source_sequence", "source_order",
            "source_line_start", "source_line_end", "source_table_index",
            "source_table_id", "source_record_index", "source_provider_family",
            "source_provider_label", "source_provider_kind", "source_extraction_mode",
            "source_delivery_format", "source_coverage", "source_extraction_warnings",
            "source_pdf_page_sections", "source_pages_with_records",
            "source_pages_without_records", "source_document_page_count",
            "source_document_sha256", "source_page_text", "source_visible_text",
            "source_html", "source_static_html", "source_rendered_html",
            "source_pdf_bytes", "source_field_values", "source_field_evidence",
            "source_embedded_data_inventory", "source_page_sections",
            "source_section_type", "source_stat_group", "extraction_status",
        }
        for label, value in record.items():
            if record.get("record_kind") == "event":
                break
            if label in excluded_root_fields or value in (None, ""):
                continue
            if isinstance(value, (dict, list, tuple, bytes)):
                continue
            facts.append({
                "evidence_ref": f"record:{record_index}/field:{label}",
                "section_type": "record_metadata",
                "source_label": str(label),
                "source_value": value,
                "normalized_key": _key(label),
                "destination_hint": "game_context",
                **_source_field_confidence(record, record.get("source_page")),
                "status": "source_reported",
                "extraction_status": "extracted",
                "interpretation_status": "not_interpreted",
                "mapping_status": "not_evaluated",
                "review_status": "not_reviewed",
            })
        for section_index, section in enumerate(record.get("source_sections") or [], start=1):
            if not isinstance(section, dict):
                continue
            section_type = str(section.get("section_type") or "unknown")
            headers = list(section.get("headers") or [])
            identity = (
                record_index,
                section.get("source_table_index"),
                section.get("source_page", section.get("page_number")),
                section.get("source_table_id"),
                section.get("source_section_index"),
                section_type,
                str(section.get("title") or ""),
                tuple(headers),
            )
            if identity in seen_sections:
                continue
            seen_sections.add(identity)
            table_index = section.get("source_table_index")
            page_number = section.get("source_page", section.get("page_number"))
            section_ref = f"record:{record_index}/section:{section_index}"
            source_metadata = {
                "source_table_index": table_index,
                "source_page": page_number,
                "source_table_id": section.get("source_table_id"),
                "source_table_heading": section.get("source_table_heading"),
                "source_table_caption": section.get("source_table_caption"),
                "source_table_classes": list(section.get("source_table_classes") or []),
                "source_section_index": section.get("source_section_index", section_index),
                "stat_group": section.get("stat_group"),
            }
            section_entry = {
                "evidence_ref": section_ref,
                "record_index": record_index,
                "section_type": section_type,
                "title": section.get("title") or section.get("source_table_heading") or section_type.replace("_", " ").title(),
                "headers": headers,
                **source_metadata,
                "row_count": len(section.get("rows") or []),
                "rows": [],
            }
            for raw_row, pairs, row_index in _rows(section):
                values = []
                row_map = {}
                source_row_index = (
                    raw_row.get("source_row_index", row_index)
                    if isinstance(raw_row, dict) else row_index
                )
                for column_index, (label, value) in enumerate(pairs):
                    field_ref = (
                        f"{section_ref}/table:{table_index if table_index is not None else 'na'}"
                        f"/page:{page_number if page_number is not None else 'na'}"
                        f"/row:{source_row_index}/column:{column_index}"
                    )
                    is_empty = value in (None, "")
                    cell_confidence = (
                        {
                            "confidence": None,
                            "confidence_basis": "empty_source_cell",
                            "confidence_status": "not_applicable",
                        }
                        if is_empty else _source_field_confidence(record, page_number)
                    )
                    values.append({
                        "source_label": label, "source_value": value,
                        "source_column_index": column_index,
                        "evidence_ref": field_ref,
                        **cell_confidence,
                        "extraction_status": "empty_source_cell" if is_empty else "extracted",
                        "interpretation_status": "not_interpreted",
                        "mapping_status": "not_evaluated",
                        "review_status": "not_reviewed",
                    })
                    if is_empty:
                        continue
                    row_map[label] = value
                    facts.append({
                        "evidence_ref": field_ref,
                        "source_row_index": source_row_index,
                        "source_column_index": column_index,
                        **source_metadata,
                        "section_type": section_type,
                        "source_label": label,
                        "source_value": value,
                        "normalized_key": _key(label),
                        "destination_hint": {
                            "player_statistics": "player_statistics",
                            "team_statistics": "team_statistics",
                            "scoring_summary": "scoring",
                            "drive_summary": "drives",
                            "participation": "game_participation",
                            "roster": "game_participation",
                            "game_events": "game_events",
                        }.get(
                            section_type,
                            "game_context" if section_type in _METADATA_TERMS
                            else "source_section",
                        ),
                        **_source_field_confidence(record, page_number),
                        "status": "source_reported",
                        "extraction_status": "extracted",
                        "interpretation_status": "not_interpreted",
                        "mapping_status": "not_evaluated",
                        "review_status": "not_reviewed",
                    })
                source_row_excerpt = " | ".join(
                    f"{label}: {value}" for label, value in row_map.items()
                )[:800]
                for source_field in values:
                    if source_field.get("source_value") not in (None, ""):
                        source_field["source_row_excerpt"] = source_row_excerpt
                section_entry["rows"].append({
                    "source_row_index": source_row_index,
                    "source_table_index": table_index,
                    "source_page": page_number,
                    "values": values,
                    # Retain cells from PDF columns that had no detected
                    # header. They are excluded from canonical column mapping,
                    # but remain visible as unresolved source evidence.
                    "unmapped_cells": list(raw_row.get("source_unmapped_cells") or []) if isinstance(raw_row, dict) else [],
                })

                # A generic "Name" column is only a player field inside a
                # player-oriented section; otherwise it may be an official,
                # coach, venue contact, or unrelated metadata. Preserve every
                # explicit actor column so one source row can identify several
                # credited participants with distinct roles.
                player_section = any(token in section_type for token in (
                    "player", "participation", "roster"
                )) or any(token in _norm(section.get("title") or "") for token in (
                    "player", "participation", "roster"
                ))
                player_labels = [
                    label for label in row_map
                    if _norm(label) in _PLAYER_FIELDS
                    and (_norm(label) != "name" or player_section)
                ]
                team_label = next((k for k in row_map if _norm(k) in _TEAM_FIELDS), None)
                number_label = next((k for k in row_map if _norm(k) in _JERSEY_FIELDS), None)
                source_id_label = next((
                    k for k in row_map if _norm(k) in _SOURCE_PLAYER_ID_FIELDS
                ), None)
                team_value = row_map.get(team_label) if team_label else None
                team_matches = _team_candidates(team_value, teams)
                for player_label in player_labels:
                    if row_map.get(player_label) in (None, ""):
                        continue
                    name = str(row_map[player_label]).strip()
                    field_evidence = next(
                        (item.get("evidence_ref") for item in values
                         if item.get("source_label") == player_label),
                        f"{section_ref}/row:{source_row_index}",
                    )
                    source_role = _ROLE_FIELDS.get(
                        _norm(player_label),
                        "player_statistics" if "stat" in section_type else "listed_participant",
                    )
                    player_mentions.append({
                        "name": name, "team_source_value": team_value,
                        "team_matches": team_matches,
                        "jersey_number": (
                            row_map.get(number_label)
                            if number_label and len(player_labels) == 1 else None
                        ),
                        "source_player_id": (
                            row_map.get(source_id_label)
                            if source_id_label and len(player_labels) == 1 else None
                        ),
                        "source_role": source_role,
                        "source_excerpt": source_row_excerpt,
                        "evidence_ref": field_evidence,
                    })
            sections.append(section_entry)

    # Event adapters do not currently expose an action_sequence contract.
    # Use only explicit structured actor fields and conservative named-role
    # phrases from descriptions; the possession team is not assigned to
    # defenders, returners, or other actors without explicit evidence.
    # Stop at the first football-description connector after a player name
    # (for yards, at the line, after contact, etc.). The lazy capture alone is
    # insufficient because the patterns run case-insensitively.
    name_capture = r"([A-Z][A-Za-z.'-]+(?:[ ]+[A-Z][A-Za-z.'-]+){1,3}?)(?=\s+(?:for|at|on|in|after|before|with|and)\b|[,.!?;:]|$)"
    role_patterns = (
        ("receiver", r"\bpass(?:ed)?(?:[ ]+complete)?[ ]+to[ ]+" + name_capture),
        ("tackler", r"\btackled[ ]+by[ ]+" + name_capture),
        ("interceptor", r"\bintercepted[ ]+by[ ]+" + name_capture),
        ("sack_player", r"\bsacked[ ]+by[ ]+" + name_capture),
        ("forced_fumble_player", r"\b(?:(?:forced|caused)[ ]+(?:a[ ]+)?fumble|fumble[ ]+forced)[ ]+by[ ]+" + name_capture),
        ("fumble_recovery_player", r"\b(?:fumble[ ]+)?recovered[ ]+by[ ]+" + name_capture),
        ("returner", r"\breturned[ ]+by[ ]+" + name_capture),
        ("kicker", r"\b(?:kickoff|field goal|extra point)[ ]+(?:by|from)[ ]+" + name_capture),
        ("punter", r"\bpunt(?:ed)?[ ]+by[ ]+" + name_capture),
        ("holder", r"\b(?:held|hold)[ ]+by[ ]+" + name_capture),
        ("long_snapper", r"\b(?:long[ -]?snap|snapped)[ ]+by[ ]+" + name_capture),
        ("blocker", r"\bblocked[ ]+by[ ]+" + name_capture),
        ("gunner", r"\b(?:downed|covered)[ ]+by[ ]+" + name_capture),
        ("ball_carrier", r"\b(?:rush(?:es|ed)?|runs?|ran|carries|carried)[ ]+by[ ]+" + name_capture),
    )
    for event in events or []:
        source = event.get("source_record") or {}
        description = str(event.get("description") or source.get("description") or "")
        for role, pattern in role_patterns:
            for match in re.finditer(pattern, description, re.IGNORECASE):
                player_mentions.append({
                    "name": match.group(1).strip().rstrip(".,!?;:"), "team_source_value": None,
                    "team_matches": [], "jersey_number": None,
                    "source_role": role,
                    "source_excerpt": description[:800],
                    "evidence_ref": f"event:{event.get('source_order')}/text:{match.start()}-{match.end()}",
                })

    # When the source description names a known game participant, retain that
    # evidence even if the provider does not expose structured actor columns.
    # This is a name mention, not a team attribution: possession is deliberately
    # not copied onto the player identity.
    for event in events or []:
        source = event.get("source_record") or {}
        description = str(event.get("description") or source.get("description") or "")
        for participant in participants:
            participant_name = participant.get("full_name") or " ".join(filter(None, (
                participant.get("first_name"), participant.get("last_name")
            )))
            if not participant_name:
                continue
            pattern = r"(?<![A-Za-z])" + re.escape(str(participant_name)) + r"(?![A-Za-z])"
            for match in re.finditer(pattern, description, re.I):
                nearby = description[match.end():match.end() + 55].casefold()
                before = description[max(0, match.start() - 35):match.start()].casefold()
                role = "mentioned_actor"
                if re.match(r"(?:rush(?:es|ed)?|runs?|ran|carries|carried)\b", nearby.lstrip()):
                    role = "ball_carrier"
                elif before.rstrip().endswith(("pass", "passes", "passed", "throw", "throws", "threw")):
                    role = "passer"
                elif before.rstrip().endswith(("tackled by", "stopped by", "brought down by")):
                    role = "tackler"
                player_mentions.append({
                    "name": str(participant_name), "team_source_value": None,
                    "team_matches": [], "jersey_number": None,
                    "source_role": role,
                    "source_excerpt": description[:800],
                    "evidence_ref": f"event:{event.get('source_order')}/known-player:{match.start()}-{match.end()}",
                })

    # Explicit player fields on events are stronger than names inferred from prose.
    for event in events or []:
        source = event.get("source_record") or {}
        explicit_actor_field_count = sum(
            1 for field in _ROLE_FIELDS
            if source.get(field, source.get(_key(field))) not in (None, "")
        )
        for field, role in _ROLE_FIELDS.items():
            value = source.get(field, source.get(_key(field)))
            if value in (None, ""):
                continue
            for name in value if isinstance(value, (list, tuple)) else [value]:
                actor_team_value = next((
                    source.get(field) for field in (
                        "player_team_name", "actor_team_name", "participant_team_name",
                        "player_team", "actor_team", "participant_team",
                    )
                    if source.get(field) not in (None, "")
                ), None)
                source_player_id = next((
                    source.get(field, source.get(_key(field)))
                    for field in sorted(_SOURCE_PLAYER_ID_FIELDS)
                    if explicit_actor_field_count == 1
                    and source.get(field, source.get(_key(field))) not in (None, "")
                ), None)
                player_mentions.append({
                    "name": str(name), "team_source_value": actor_team_value,
                    "team_matches": _team_candidates(actor_team_value, teams),
                    "jersey_number": None, "source_player_id": source_player_id,
                    "source_role": role,
                    "source_excerpt": str(
                        event.get("description") or source.get("description")
                        or f"{field}: {name}"
                    )[:800],
                    "evidence_ref": f"event:{event.get('source_order')}",
                })

    identities = {}
    for mention in player_mentions:
        name = mention["name"]
        key = _norm(name)
        if not key:
            continue
        item = identities.setdefault(key, {
            "source_name": name, "candidate_player_ids": [], "candidate_names": [],
            "candidate_team_ids": [], "candidate_teams": [],
            "roster_team_ids": [], "roster_teams": [], "roles": [],
            "name_match_methods": [],
            "source_evidence": [],
            "source_evidence_fingerprint": "",
            "source_evidence_omitted_count": 0,
            "selected_player_id": None,
            "jersey_numbers": [], "source_player_ids": [],
            "near_name_candidate_player_ids": [], "near_name_candidate_names": [],
            "source_identifier_candidate_player_ids": [],
            "source_identifier_candidate_names": [],
            "evidence_refs": [], "confidence": None, "confidence_status": "not_calibrated",
            "confidence_basis": "no_corresponding_roster_identity",
            "status": "unmatched",
            "identity_review_status": "not_reviewed",
            "team_assignment_status": "unresolved",
            "context_conflict": False,
            "context_conflict_evidence_refs": [],
            "name_match_candidate_player_ids": [],
        })
        matched, original_matches, context_conflict = _match_player(
            name, participants, mention.get("team_matches"),
            mention.get("jersey_number"),
        )
        for suggestion in _near_name_candidates(name, participants):
            pid = suggestion["player_id"]
            if pid not in item["near_name_candidate_player_ids"]:
                item["near_name_candidate_player_ids"].append(pid)
            if suggestion["full_name"] not in item["near_name_candidate_names"]:
                item["near_name_candidate_names"].append(suggestion["full_name"])
        source_player_id = mention.get("source_player_id")
        if source_player_id not in (None, ""):
            source_player_id = str(source_player_id).strip()
            if source_player_id not in item["source_player_ids"]:
                item["source_player_ids"].append(source_player_id)
            for participant in participants:
                if source_player_id not in _participant_source_ids(participant):
                    continue
                pid = participant.get("player_id", participant.get("id"))
                if pid is not None and pid not in item["source_identifier_candidate_player_ids"]:
                    item["source_identifier_candidate_player_ids"].append(pid)
                pname = participant.get("full_name") or " ".join(filter(
                    None, (participant.get("first_name"), participant.get("last_name"))
                ))
                if pname and pname not in item["source_identifier_candidate_names"]:
                    item["source_identifier_candidate_names"].append(pname)
        evidence_ref = mention.get("evidence_ref")
        evidence_already_seen = bool(
            evidence_ref and evidence_ref in item["evidence_refs"]
        )
        if evidence_ref and not evidence_already_seen:
            item["evidence_refs"].append(evidence_ref)
        source_evidence = {
            "evidence_ref": evidence_ref,
            "source_excerpt": str(mention.get("source_excerpt") or name)[:800],
            "source_role": mention.get("source_role"),
            "team_source_value": mention.get("team_source_value"),
            "jersey_number": mention.get("jersey_number"),
            "source_player_id": mention.get("source_player_id"),
            "candidate_team_ids": [
                team.get("id") for team in mention.get("team_matches") or []
                if team.get("id") is not None
            ],
            "candidate_teams": [
                team.get("name") for team in mention.get("team_matches") or []
                if team.get("name")
            ],
        }
        if not evidence_already_seen:
            evidence_digest = hashlib.sha256(
                "|".join(str(source_evidence.get(key) or "") for key in (
                    "evidence_ref", "source_excerpt", "source_role",
                    "team_source_value", "jersey_number", "source_player_id",
                )).encode("utf-8", errors="replace")
            ).hexdigest()
            item["source_evidence_fingerprint"] = hashlib.sha256(
                (
                    str(item.get("source_evidence_fingerprint") or "")
                    + evidence_digest
                ).encode("ascii")
            ).hexdigest()
            if len(item["source_evidence"]) < 12:
                item["source_evidence"].append(source_evidence)
            else:
                item["source_evidence_omitted_count"] += 1
        # Preserve every exact-name candidate independently of whether the
        # supplied jersey/team context corroborates it. A conflict is evidence,
        # not a reason to erase the candidate or allow another mention to
        # silently turn the identity into a confident match.
        for player in original_matches:
            match_method = _player_name_match_method(name, player)
            if match_method not in item["name_match_methods"]:
                item["name_match_methods"].append(match_method)
            pid = player.get("player_id", player.get("id"))
            if pid is not None and pid not in item["name_match_candidate_player_ids"]:
                item["name_match_candidate_player_ids"].append(pid)
            # A conflicting source jersey/team does not erase a legitimate
            # name candidate. Keep the candidate visible while the conflict
            # prevents selecting it as the resolved player.
            if context_conflict and pid is not None and pid not in item["candidate_player_ids"]:
                item["candidate_player_ids"].append(pid)
            pname = player.get("full_name") or name
            if pname not in item["candidate_names"]:
                item["candidate_names"].append(pname)
        for player in matched:
            match_method = _player_name_match_method(name, player)
            if match_method not in item["name_match_methods"]:
                item["name_match_methods"].append(match_method)
            pid = player.get("player_id", player.get("id"))
            if pid is not None and pid not in item["candidate_player_ids"]:
                item["candidate_player_ids"].append(pid)
            pname = player.get("full_name") or name
            if pname not in item["candidate_names"]:
                item["candidate_names"].append(pname)
            # Roster membership is useful identity context, but it is not
            # source evidence that this player represented that team in this
            # particular game/event. Keep it separate from event-team candidates.
            team_name = player.get("team_name")
            team_id = player.get("team_id")
            if team_name and team_name not in item["roster_teams"]:
                item["roster_teams"].append(team_name)
            if team_id is not None and team_id not in item["roster_team_ids"]:
                item["roster_team_ids"].append(team_id)
        for team in mention.get("team_matches") or []:
            if team.get("name") and team.get("name") not in item["candidate_teams"]:
                item["candidate_teams"].append(team.get("name"))
            if team.get("id") is not None and team["id"] not in item["candidate_team_ids"]:
                item["candidate_team_ids"].append(team["id"])
        if mention.get("source_role") and mention["source_role"] not in item["roles"]:
            item["roles"].append(mention["source_role"])
        jersey = mention.get("jersey_number")
        if jersey not in (None, "") and str(jersey) not in item["jersey_numbers"]:
            item["jersey_numbers"].append(str(jersey))
        if context_conflict:
            item["context_conflict"] = True
            if evidence_ref and evidence_ref not in item["context_conflict_evidence_refs"]:
                item["context_conflict_evidence_refs"].append(evidence_ref)
            item["team_assignment_status"] = "conflicting"

    # Resolve only after every mention has contributed evidence. This prevents
    # iteration order from allowing a later clean mention to hide a conflicting
    # jersey/team observation for the same source identity.
    for item in identities.values():
        player_count = len(item["candidate_player_ids"])
        team_count = len(item["candidate_team_ids"])
        if item["context_conflict"]:
            item["selected_player_id"] = None
            item["status"] = "identity_context_conflict"
            item["confidence"] = None
            item["confidence_status"] = "not_calibrated"
            item["confidence_basis"] = "name_match_conflicts_with_source_team_or_jersey"
            item["team_assignment_status"] = "conflicting"
        elif player_count > 1 or team_count > 1:
            item["selected_player_id"] = None
            item["status"] = "ambiguous"
            item["confidence"] = None
            item["confidence_status"] = "not_calibrated"
            item["confidence_basis"] = "multiple_roster_or_team_candidates"
            item["team_assignment_status"] = "ambiguous" if team_count > 1 else "unresolved"
        elif player_count == 1 and team_count <= 1:
            item["selected_player_id"] = item["candidate_player_ids"][0]
            item["status"] = "matched" if team_count else "matched_team_unresolved"
            has_jersey = bool(item["jersey_numbers"])
            has_team = bool(item["candidate_team_ids"])
            methods = set(item.get("name_match_methods") or [])
            name_method = next((
                method for method in (
                    "exact_name", "preferred_name", "verified_alias",
                    "normalized_name_variant", "initial_abbreviation",
                )
                if method in methods
            ), "normalized_name_variant")
            item["confidence"] = None
            item["confidence_status"] = "not_calibrated"
            item["confidence_basis"] = (
                f"{name_method}_plus_jersey_and_team" if has_jersey and has_team
                else f"{name_method}_plus_jersey_or_team" if has_jersey or has_team
                else f"{name_method}_only"
            )
            item["team_assignment_status"] = "source_team_candidate" if team_count else "unresolved"
        elif team_count == 1:
            item["status"] = "team_identified_player_unmatched"
            item["confidence"] = None
            item["confidence_status"] = "not_calibrated"
            item["confidence_basis"] = "explicit_source_team_without_roster_identity"
            item["team_assignment_status"] = "source_team_candidate"
        else:
            item["status"] = "unmatched"
            item["confidence"] = None
            item["confidence_status"] = "not_calibrated"
            item["confidence_basis"] = "no_corresponding_roster_identity"
        # Keep the explicit false state as well as true conflicts. Consumers
        # and reviewers need to distinguish "checked with no conflict" from
        # "conflict state was never evaluated".

    # A drive is context only. It can support a team hypothesis, never prove a player identity.
    for identity in identities.values():
        identity["drive_context"] = []
        for drive in drives:
            if any(identity["source_name"].casefold() in str(event.get("description") or "").casefold()
                   for event in drive.get("events") or []):
                identity["drive_context"].append({
                    "drive_number": drive.get("drive_number"),
                    "possession_team_name": drive.get("possession_team_name"),
                    "status": drive.get("review_status"),
                })

    # Coverage is source-relative: optional categories absent from a document
    # are not extraction failures. Inventory data is retained independently
    # from the subset of tables that the adapters classified into sections.
    table_inventory = []
    discovered_pages = set()
    unavailable_pages = set()
    extraction_warnings = []
    page_extraction_diagnostics = []
    for record_index, record in enumerate(records, start=1):
        for page in record.get("source_pages") or record.get("pages") or []:
            page_value = page.get("page_number", page.get("page")) if isinstance(page, dict) else page
            if page_value is not None:
                discovered_pages.add(str(page_value))
        for table in record.get("source_table_inventory") or []:
            table_inventory.append({
                "record_index": record_index,
                "source_table_index": table.get("source_table_index", table.get("table_index")),
                "source_page": table.get("source_page", table.get("page_number", table.get("page"))),
                "source_table_id": table.get("source_table_id", table.get("table_id")),
                "title": table.get("title") or table.get("heading") or table.get("caption"),
                "section_type": table.get("section_type") or "unknown",
                "headers": list(table.get("headers") or []),
                "row_count": int(table.get("row_count") or table.get("extracted_row_count") or 0),
                "structural_status": table.get("structural_status") or (
                    "header_detected" if table.get("header_detected") else "header_not_detected"
                ),
                "classification_status": table.get("classification_status") or (
                    "classified" if (table.get("section_type") or "unknown") != "unknown"
                    else "unclassified"
                ),
                "extraction_status": table.get("extraction_status") or "not_reported",
                "extracted_record_count": int(table.get("extracted_record_count") or 0),
                "extracted_section_count": int(table.get("extracted_section_count") or 0),
                "extracted_row_count": int(table.get("extracted_row_count") or 0),
                "interpretation_status": table.get("interpretation_status") or "not_evaluated",
                "recognized": (table.get("section_type") or "unknown") != "unknown",
            })
        extraction_warnings.extend(record.get("extraction_warnings") or [])
        coverage_data = record.get("source_coverage") or {}
        extraction_warnings.extend(
            coverage_data.get("extraction_warnings")
            or coverage_data.get("warnings") or []
        )
        page_extraction_diagnostics.extend(
            item for item in (coverage_data.get("page_extraction_diagnostics") or [])
            if isinstance(item, dict)
        )
        for page in coverage_data.get("unreadable_pages") or coverage_data.get("unavailable_pages") or []:
            unavailable_pages.add(str(page))
            discovered_pages.add(str(page))
        for page in coverage_data.get("pages") or []:
            page_value = page.get("page_number", page.get("page")) if isinstance(page, dict) else page
            if page_value is not None:
                discovered_pages.add(str(page_value))
        page_count = coverage_data.get("page_count") or record.get("source_document_page_count")
        if isinstance(page_count, int) and page_count > 0:
            discovered_pages.update(str(page_number) for page_number in range(1, page_count + 1))
    # PDF coverage metadata is repeated on each event record by the
    # adapter. Deduplicate diagnostics by page so the reconstructed view
    # reports one extraction result per source page.
    page_extraction_diagnostics = list({
        str(item.get("page_number")): item
        for item in page_extraction_diagnostics
    }.values())
    known_table_keys = {
        (item.get("record_index"), item.get("source_table_index"))
        for item in table_inventory
    }
    for section in sections:
        page_value = section.get("source_page")
        if page_value is not None:
            discovered_pages.add(str(page_value))
        table_index = section.get("source_table_index")
        if table_index is None:
            continue
        key = (section.get("record_index"), table_index)
        if key in known_table_keys:
            continue
        known_table_keys.add(key)
        table_inventory.append({
            "record_index": section.get("record_index"),
            "source_table_index": table_index,
            "source_page": page_value,
            "source_table_id": section.get("source_table_id"),
            "title": section.get("source_table_heading") or section.get("source_table_caption") or section.get("title"),
            "section_type": section.get("section_type") or "unknown",
            "headers": list(section.get("headers") or []),
            "row_count": len(section.get("rows") or []),
            "structural_status": "header_detected" if section.get("headers") else "header_not_detected",
            "classification_status": (
                "classified" if (section.get("section_type") or "unknown") != "unknown"
                else "unclassified"
            ),
            "extraction_status": "structured_section_extracted",
            "extracted_record_count": 0,
            "extracted_section_count": 1,
            "interpretation_status": section.get("interpretation_status") or "not_evaluated",
            "recognized": (section.get("section_type") or "unknown") != "unknown",
        })
    # Give every discovered table an explicit source-relative extraction
    # state. Unknown classification is not the same as a failed extraction.
    for table in table_inventory:
        table_index = table.get("source_table_index")
        table_id = table.get("source_table_id")
        table_heading = _norm(table.get("source_table_heading") or table.get("title"))
        table_caption = _norm(table.get("source_table_caption"))
        has_stable_locator = bool(
            table_index is not None or table_id or table_heading or table_caption
        )
        matching_events = [
            event for event in events
            if table_index is not None
            and (
                event.get("source_table_index") == table_index
                or (event.get("source_record") or {}).get("source_table_index") == table_index
            )
            and event.get("source_order") is not None
        ]
        matching_source_records = [
            source_record for source_record in records
            if table_index is not None
            and source_record.get("source_table_index") == table_index
            and source_record.get("record_kind") != "source_page_context"
        ]
        matching_sections = [
            section for section in sections
            if has_stable_locator
            and section.get("record_index") == table.get("record_index")
            and (
                table.get("source_page") is None
                or str(section.get("source_page")) == str(table.get("source_page"))
            )
            and (
                (
                    table_index is not None
                    and section.get("source_table_index") == table_index
                )
                or (
                    table_index is None and table_id
                    and section.get("source_table_id") == table_id
                )
                or (
                    table_index is None and not table_id
                    and table_heading
                    and _norm(section.get("source_table_heading") or section.get("title")) == table_heading
                )
                or (
                    table_index is None and not table_id and not table_heading
                    and table_caption
                    and _norm(section.get("source_table_caption")) == table_caption
                )
            )
        ]
        section_row_count = sum(
            len(section.get("rows") or []) for section in matching_sections
        )
        matching_extracted_rows = (
            max(len(matching_events), len(matching_source_records), section_row_count)
            if table.get("section_type") == "play_by_play" or not table["recognized"]
            else section_row_count
        )
        if not table["recognized"]:
            if matching_source_records or matching_sections:
                table["coverage_status"] = "extracted_unclassified"
            elif (
                table.get("extraction_status") == "unsupported"
                or table.get("interpretation_status") == "unsupported"
            ):
                table["coverage_status"] = "unsupported"
            else:
                table["coverage_status"] = "discovered_not_extracted"
        elif matching_extracted_rows or matching_sections:
            table["coverage_status"] = "extracted_not_interpreted"
        else:
            table["coverage_status"] = "discovered_not_extracted"
        table["matched_section_count"] = len(matching_sections)
        table["matched_event_count"] = len(matching_events)
        table["matched_source_record_count"] = len(matching_source_records)
        table["extracted_record_count"] = max(
            table.get("extracted_record_count", 0),
            matching_extracted_rows,
        )
        if matching_extracted_rows:
            table["extraction_status"] = (
                "unclassified_rows_extracted" if not table["recognized"]
                else "play_rows_extracted" if table.get("section_type") == "play_by_play"
                else "structured_section_extracted"
            )

    recognized_tables = sum(1 for table in table_inventory if table["recognized"])
    # Preserve explicit team attribution dimensions independently. Do not
    # derive offense/defense/return/credited teams from possession or play type.
    team_attributions = []
    seen_attributions = set()
    def source_event_key(source):
        if not isinstance(source, dict):
            return None
        for field in ("source_event_id", "source_order", "source_sequence", "sequence"):
            value = source.get(field)
            if value not in (None, ""):
                return field, str(value)
        return None

    normalized_event_keys = set()
    for event in events or []:
        if not isinstance(event, dict):
            continue
        source = event.get("source_record") or event
        for payload in (event, source):
            key = source_event_key(payload)
            if key is not None:
                normalized_event_keys.add(key)

    sources = []
    for record in records:
        if not isinstance(record, dict):
            continue
        if record.get("record_kind") == "event":
            key = source_event_key(record)
            # Raw event records still carry explicit team facts when no
            # normalized event was supplied. When both representations exist,
            # use the normalized event once and preserve its source_record.
            if key is not None and key in normalized_event_keys:
                continue
        sources.append(("record", record))
    sources.extend(
        ("event", event.get("source_record") or event)
        for event in (events or []) if isinstance(event, dict)
    )
    for source_kind_name, source in sources:
        if not isinstance(source, dict):
            continue
        source_order = source.get("source_order", source.get("source_sequence"))
        for raw_label, raw_value in source.items():
            normalized_label = _key(raw_label)
            attribution_type = _TEAM_ATTRIBUTION_FIELDS.get(normalized_label)
            if not attribution_type or raw_value in (None, ""):
                continue
            values = raw_value if isinstance(raw_value, (list, tuple)) else [raw_value]
            for value_index, value in enumerate(values):
                if value in (None, ""):
                    continue
                dedupe_key = (source_kind_name, source_order, attribution_type, str(value))
                if dedupe_key in seen_attributions:
                    continue
                seen_attributions.add(dedupe_key)
                candidates = _team_candidates(value, teams)
                team_attributions.append({
                    "attribution_type": attribution_type,
                    "source_label": str(raw_label),
                    "source_value": value,
                    "status": "source_reported" if not candidates else "source_reported_team_candidate",
                    "team_assignment_status": "candidate" if candidates else "unresolved",
                    "candidate_team_ids": [
                        team.get("id") for team in candidates if team.get("id") is not None
                    ],
                    "candidate_teams": [
                        team.get("name") for team in candidates if team.get("name")
                    ],
                    "selected_team_id": None,
                    "selected_team_name": None,
                    "evidence_ref": (
                        f"{source_kind_name}:{source_order if source_order is not None else 'na'}"
                        f"/field:{normalized_label}/value:{value_index}"
                    ),
                    "source_excerpt": str(
                        source.get("description") or source.get("source_text")
                        or source.get("source_page_text") or ""
                    )[:800],
                    "confidence": None,
                    "confidence_status": "not_calibrated",
                    "confidence_basis": "explicit_source_field_team_match_is_candidate_only",
                    "extraction_status": "extracted",
                    "interpretation_status": "not_interpreted",
                    "mapping_status": "not_evaluated",
                    "review_status": "not_reviewed",
                })

    # Team labels found in source tables are equally explicit evidence; keep
    # their table/row/field locators rather than collapsing them into prose.
    for section in sections:
        for row in section.get("rows") or []:
            for field in row.get("values") or []:
                normalized_label = _key(field.get("source_label"))
                attribution_type = _TEAM_ATTRIBUTION_FIELDS.get(normalized_label)
                section_type = section.get("section_type")
                # Generic Team columns are meaningful only in their source
                # section context. Keep these contextual attributions distinct
                # rather than globally treating every "Team" label as possession.
                if attribution_type is None and normalized_label in {"team", "school", "squad"}:
                    if section_type == "scoring_summary":
                        attribution_type = "scoring_team"
                    elif section_type == "team_statistics":
                        attribution_type = "credited_team"
                    elif section_type == "player_statistics":
                        attribution_type = "player_stat_team"
                value = field.get("source_value")
                if not attribution_type or value in (None, ""):
                    continue
                evidence_ref = field.get("evidence_ref")
                dedupe_key = ("section", evidence_ref, attribution_type, str(value))
                if dedupe_key in seen_attributions:
                    continue
                seen_attributions.add(dedupe_key)
                candidates = _team_candidates(value, teams)
                team_attributions.append({
                    "attribution_type": attribution_type,
                    "source_label": field.get("source_label"),
                    "source_value": value,
                    "status": "source_reported" if not candidates else "source_reported_team_candidate",
                    "team_assignment_status": "candidate" if candidates else "unresolved",
                    "candidate_team_ids": [
                        team.get("id") for team in candidates if team.get("id") is not None
                    ],
                    "candidate_teams": [
                        team.get("name") for team in candidates if team.get("name")
                    ],
                    "selected_team_id": None,
                    "selected_team_name": None,
                    "source_excerpt": field.get("source_row_excerpt"),
                    "evidence_ref": evidence_ref,
                    "confidence": None,
                    "confidence_status": "not_calibrated",
                    "confidence_basis": "explicit_source_table_field_team_match_is_candidate_only",
                    "extraction_status": "extracted",
                    "interpretation_status": "not_interpreted",
                    "mapping_status": "not_evaluated",
                    "review_status": "not_reviewed",
                })

    fact_statuses = {
        "source_reported": sum(1 for fact in facts if fact.get("status") == "source_reported"),
        "extracted": sum(1 for fact in facts if fact.get("extraction_status") == "extracted"),
        "extracted_not_interpreted": sum(
            1 for fact in facts
            if fact.get("extraction_status") == "extracted"
            and fact.get("interpretation_status") in {"not_interpreted", "not_evaluated", None}
        ),
        "interpreted_unmapped": sum(
            1 for fact in facts
            if fact.get("interpretation_status") in {"interpreted", "resolved"}
            and fact.get("mapping_status") not in {"mapped", "accepted"}
        ),
        "mapped": sum(1 for fact in facts if fact.get("mapping_status") in {"mapped", "accepted"}),
        "unresolved": sum(
            1 for fact in facts
            if fact.get("interpretation_status") == "unresolved"
            or fact.get("mapping_status") == "unresolved"
        ),
        "unsupported": sum(
            1 for fact in facts
            if fact.get("interpretation_status") == "unsupported"
            or fact.get("mapping_status") == "unsupported"
        ),
        "excluded": sum(
            1 for fact in facts
            if fact.get("extraction_status") == "excluded"
            or fact.get("mapping_status") == "excluded"
        ),
    }
    coverage = {
        "source_record_count": len(records),
        "reconstructed_section_count": len(sections),
        "source_fact_count": len(facts),
        "discovered_table_count": len(table_inventory),
        "recognized_table_count": recognized_tables,
        "unclassified_table_count": len(table_inventory) - recognized_tables,
        "discovered_page_count": len(discovered_pages),
        "discovered_pages": sorted(discovered_pages),
        "unavailable_pages": sorted(unavailable_pages),
        "page_extraction_diagnostics": page_extraction_diagnostics,
        "ocr_attempted_pages": sorted({
            str(item.get("page_number")) for item in page_extraction_diagnostics
            if item.get("ocr_attempted") and item.get("page_number") is not None
        }),
        "ocr_failed_pages": sorted({
            str(item.get("page_number")) for item in page_extraction_diagnostics
            if item.get("ocr_status") in {"failed", "dependency_missing"}
            and item.get("page_number") is not None
        }),
        "extraction_warning_count": len(extraction_warnings),
        "extraction_warnings": list(dict.fromkeys(str(warning) for warning in extraction_warnings if warning)),
        "source_sections_discovered": sum(len(record.get("source_sections") or []) for record in records),
        "source_sections_reconstructed": len(sections),
        "player_identity_count": len(identities),
        "matched_player_count": sum(1 for p in identities.values() if p["status"].startswith("matched")),
        "ambiguous_player_count": sum(1 for p in identities.values() if p["status"] == "ambiguous"),
        "unmatched_player_count": sum(1 for p in identities.values() if p["status"] in {"unmatched", "team_identified_player_unmatched"}),
        "coverage_statuses": fact_statuses,
        "table_coverage_statuses": {
            status: sum(1 for table in table_inventory if table.get("coverage_status") == status)
            for status in {
                "discovered_not_extracted", "extracted_not_interpreted",
                "extracted_unclassified", "unsupported"
            }
        },
        "table_processing_stages": {
            "discovered": len(table_inventory),
            "structurally_recognized": sum(
                1 for table in table_inventory
                if table.get("structural_status") == "header_detected"
            ),
            "classified": recognized_tables,
            "pbp_tables_identified": sum(
                1 for table in table_inventory
                if table.get("section_type") == "play_by_play"
            ),
            "rows_extracted": sum(
                table.get("extracted_row_count", 0)
                or table.get("extracted_record_count", 0)
                or table.get("matched_event_count", 0)
                for table in table_inventory
            ),
            "rows_discovered": sum(int(table.get("row_count") or 0) for table in table_inventory),
            **_row_field_coverage_metrics(facts),
            "unclassified": sum(
                1 for table in table_inventory
                if table.get("classification_status") == "unclassified"
            ),
        },
        "page_coverage_statuses": {
            "unavailable": len(unavailable_pages),
        },
        "identity_coverage_statuses": {
            "matched": sum(1 for item in identities.values() if item.get("status", "").startswith("matched")),
            "ambiguous": sum(1 for item in identities.values() if item.get("status") == "ambiguous"),
            "conflicting": sum(1 for item in identities.values() if item.get("status") == "identity_context_conflict"),
            "unresolved": sum(1 for item in identities.values() if item.get("status") in {"unmatched", "team_identified_player_unmatched"}),
        },
        "team_attribution_coverage_statuses": {
            "source_reported": len(team_attributions),
            "candidate": sum(
                1 for item in team_attributions
                if item.get("team_assignment_status") == "candidate"
            ),
            "resolved": sum(
                1 for item in team_attributions
                if item.get("team_assignment_status") == "resolved"
                and item.get("selected_team_id") is not None
                and item.get("review_status") in {"accepted", "corrected", "confirmed"}
            ),
            "unresolved": sum(
                1 for item in team_attributions
                if item.get("team_assignment_status") == "unresolved"
            ),
            "semantics": (
                "A unique or multiple roster/team match is a candidate, not a resolved "
                "assignment. Resolution requires an explicit accepted/confirmed decision."
            ),
        },
        "game_identity_validation": validate_game_identity_team_attributions(
            teams, team_attributions
        ),
        "coverage_statuses_not_assessable": [
            "not_present", "not_discovered",
        ],
        "coverage_status_limitations": (
            "Absence cannot be asserted without a source-specific expected-field or expected-section manifest. "
            "Not-present and not-discovered are therefore not counted as zero."
        ),
    }
    return {
        "schema_version": 1,
        "source_kind": source_kind,
        "teams": [{
            "id": team.get("id"), "name": team.get("name"),
            "abbreviation": team.get("abbreviation"),
            "aliases": list(team.get("aliases") or []),
            "game_role": team.get("game_role"),
        } for team in teams],
        "sections": sections,
        "facts": facts,
        "table_inventory": table_inventory,
        "team_attributions": team_attributions,
        "player_identities": list(identities.values()),
        "drive_context": [{
            "drive_number": drive.get("drive_number"),
            "possession_team_name": drive.get("possession_team_name"),
            "play_count": drive.get("play_count"),
            "yards_gained": drive.get("yards_gained"),
            "review_status": drive.get("review_status"),
            "reconstruction_method": drive.get("reconstruction_method"),
        } for drive in drives],
        "coverage": coverage,
        "limitations": [
            "Drive context is supporting evidence, not proof of player identity.",
            "Team possession, offense, defense, return team, credited team, and penalty responsibility remain separate concepts.",
            "Provider-specific external player IDs are not used unless the import has an explicit matching data-source identity; pending or provider-scoped aliases are never promoted to global matches.",
            "Name-only player matches are narrowed by jersey/team evidence only when corroborating participant data exists; unresolved conflicts remain visible.",
            "Free-text role extraction is conservative and does not assign an actor's team from possession context.",
            "Source-reported facts are not automatically approved database values.",
        ],
    }

def apply_source_intelligence_coverage(document, intelligence):
    """Attach explicit field/stat interpretation outcomes to reconstructed facts.

    Raw source values and locators remain unchanged. Only the derived review
    state is enriched from the separate intelligence reports.
    """
    document = document if isinstance(document, dict) else {}
    intelligence = intelligence if isinstance(intelligence, dict) else {}
    fields = intelligence.get("fields") or {}
    stats = intelligence.get("stats") or {}

    def label_key(value):
        return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())

    field_mappings = {
        label_key(item.get("source_label")): item
        for item in fields.get("recognized_mappings") or []
    }
    field_reviews = {
        label_key(item.get("source_label")): item
        for item in fields.get("review_labels") or []
    }

    def stat_key(item):
        return (
            label_key(item.get("source_label")),
            str(item.get("stat_scope") or "").casefold(),
            str(item.get("stat_group") or "").casefold(),
            item.get("source_table_index"),
        )

    stat_mappings = {
        stat_key(item): item
        for item in stats.get("recognized_mappings") or []
    }
    stat_reviews = {
        stat_key(item): item
        for item in stats.get("review_labels") or []
    }

    for fact in document.get("facts") or []:
        key = label_key(fact.get("source_label"))
        field_mapping = field_mappings.get(key)
        section_type = fact.get("section_type")
        stat_scope = (
            "player" if section_type in {"player_statistics", "participation", "roster"}
            else "team" if section_type == "team_statistics"
            else ""
        )
        stat_group = str(fact.get("stat_group") or "").casefold()
        table_index = fact.get("source_table_index")
        stat_lookup = (key, stat_scope, stat_group, table_index)
        stat_mapping = stat_mappings.get(stat_lookup)
        field_review = field_reviews.get(key)
        stat_review = stat_reviews.get(stat_lookup)

        is_stat_section = section_type in {"player_statistics", "team_statistics"}
        is_play_field_section = section_type in {"play_by_play", "game_events"}
        selected_mapping = (
            stat_mapping if is_stat_section
            else field_mapping if is_play_field_section
            else None
        )
        selected_review = (
            stat_review if is_stat_section
            else field_review if is_play_field_section
            else None
        )
        if selected_mapping and is_stat_section:
            fact["interpretation_status"] = "interpreted"
            fact["mapping_status"] = "mapped"
            fact["canonical_stat_code"] = selected_mapping.get("canonical_stat_code")
            fact["interpretation_source"] = selected_mapping.get("source")
            fact["interpretation_confidence"] = selected_mapping.get("confidence")
            fact["interpretation_explanation"] = selected_mapping.get("explanation")
        elif selected_mapping:
            fact["interpretation_status"] = "interpreted"
            fact["mapping_status"] = "mapped"
            fact["canonical_field"] = selected_mapping.get("canonical_field")
            fact["interpretation_source"] = selected_mapping.get("source")
            fact["interpretation_confidence"] = selected_mapping.get("confidence")
            fact["interpretation_explanation"] = selected_mapping.get("explanation")
        elif selected_review:
            review = selected_review
            review_status = str(review.get("status") or "unrecognized")
            fact["interpretation_review_status"] = review_status
            fact["interpretation_explanation"] = review.get("explanation")
            if review_status == "ambiguous":
                fact["interpretation_status"] = "interpreted"
                fact["mapping_status"] = "unmapped"
            elif review_status in {"unsupported", "rejected"}:
                fact["interpretation_status"] = "unsupported"
                fact["mapping_status"] = "unsupported"
            else:
                fact["interpretation_status"] = "not_interpreted"
                fact["mapping_status"] = "not_evaluated"

    facts = document.get("facts") or []
    identities = document.get("player_identities") or []
    attributions = document.get("team_attributions") or []
    inventory = document.get("table_inventory") or []
    statuses = document.setdefault("coverage", {}).setdefault("coverage_statuses", {})
    statuses.update({
        "source_reported": sum(1 for fact in facts if fact.get("status") == "source_reported"),
        "extracted": sum(1 for fact in facts if fact.get("extraction_status") == "extracted"),
        "extracted_not_interpreted": sum(
            1 for fact in facts
            if fact.get("extraction_status") == "extracted"
            and fact.get("interpretation_status") in {
                "not_interpreted", "not_evaluated", None,
            }
        ),
        "interpreted_unmapped": sum(
            1 for fact in facts
            if fact.get("interpretation_status") in {"interpreted", "resolved"}
            and fact.get("mapping_status") not in {"mapped", "accepted"}
        ),
        "mapped": sum(
            1 for fact in facts
            if fact.get("mapping_status") in {"mapped", "accepted"}
        ),
        "unresolved": sum(
            1 for fact in facts
            if fact.get("interpretation_status") == "unresolved"
            or fact.get("mapping_status") == "unresolved"
        ),
        "unsupported": sum(
            1 for fact in facts
            if fact.get("interpretation_status") == "unsupported"
            or fact.get("mapping_status") == "unsupported"
        ),
        "excluded": sum(
            1 for fact in facts
            if fact.get("extraction_status") == "excluded"
            or fact.get("mapping_status") == "excluded"
        ),
    })
    stages = document.setdefault("coverage", {}).setdefault("table_processing_stages", {})
    stages.update(_row_field_coverage_metrics(facts))
    return document


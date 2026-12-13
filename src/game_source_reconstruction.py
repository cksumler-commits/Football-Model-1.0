"""Reconstruct meaningful game-source content for the PBP review workbench.

This is an importer-side representation: it keeps source facts, identity candidates,
and team attribution separate from canonical play records and database persistence.
"""
from __future__ import annotations

import re
import unicodedata


_METADATA_TERMS = {
    "game_metadata", "game_info", "metadata", "venue", "weather", "officials",
    "game_information", "game_details", "team_information", "scoring_summary",
    "team_statistics", "player_statistics", "drive_summary", "participation",
    "roster", "game_events",
}
_PLAYER_FIELDS = {
    "player", "player name", "name", "athlete", "participant", "player_name",
    "rusher", "passer", "receiver", "target", "tackler", "returner", "kicker",
    "punter", "holder", "long snapper", "snapper", "gunner",
}
_TEAM_FIELDS = {"team", "team name", "school", "squad", "possession", "offense", "defense"}
_JERSEY_FIELDS = {"no", "number", "jersey", "jersey number", "#"}
_ROLE_FIELDS = {
    "passer": "passer", "qb": "passer", "rusher": "ball_carrier", "ball_carrier": "ball_carrier",
    "ball carrier": "ball_carrier", "receiver": "receiver", "target": "target",
    "tackler": "tackler", "sack": "sack_player", "interceptor": "interceptor",
    "returner": "returner", "kick returner": "kick_returner",
    "punt returner": "punt_returner", "kicker": "kicker", "punter": "punter",
    "holder": "holder", "long snapper": "long_snapper", "snapper": "long_snapper",
    "gunner": "gunner", "blocker": "blocker", "coverage player": "coverage_player",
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
    text = _norm(value)
    if not text:
        return []
    matches = []
    for team in teams:
        aliases = [team.get("name"), team.get("abbreviation"), *(team.get("aliases") or [])]
        if any(_norm(alias) and (_norm(alias) == text or _norm(alias) in text.split())
               for alias in aliases):
            matches.append(team)
    return matches


def _match_player(name, participants):
    key = _norm(name)
    if not key:
        return []
    matches = []
    for participant in participants:
        full = _norm(participant.get("full_name") or " ".join(filter(None, (
            participant.get("first_name"), participant.get("last_name")
        ))))
        if not full:
            continue
        # Exact normalized match or comma-order equivalent; avoid substring matches.
        reverse = " ".join(reversed(full.split()))
        if key == full or key == reverse:
            matches.append(participant)
            continue
        tokens = set(key.split())
        full_tokens = set(full.split())
        if len(tokens) >= 2 and tokens == full_tokens:
            matches.append(participant)
    return matches


def build_game_source_document(records, events, *, teams=None, participants=None, drives=None,
                               source_kind="unknown"):
    """Build a bounded, source-linked reconstruction and identity audit."""
    records = records or []
    teams = list(teams or [])
    participants = list(participants or [])
    drives = list(drives or [])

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
                "confidence": 1.0,
                "confidence_basis": "verbatim_source_value",
                "status": "source_reported",
            })
        for section_index, section in enumerate(record.get("source_sections") or [], start=1):
            if not isinstance(section, dict):
                continue
            section_type = str(section.get("section_type") or "unknown")
            headers = list(section.get("headers") or [])
            identity = (record_index, section.get("source_table_index"), section_type,
                        str(section.get("title") or ""), tuple(headers))
            if identity in seen_sections:
                continue
            seen_sections.add(identity)
            section_ref = f"record:{record_index}/section:{section_index}"
            section_entry = {
                "evidence_ref": section_ref,
                "record_index": record_index,
                "section_type": section_type,
                "title": section.get("title") or section.get("source_table_heading") or section_type.replace("_", " ").title(),
                "headers": headers,
                "row_count": len(section.get("rows") or []),
                "rows": [],
            }
            for raw_row, pairs, row_index in _rows(section):
                values = []
                row_map = {}
                for label, value in pairs:
                    if value in (None, ""):
                        continue
                    row_map[label] = value
                    values.append({"source_label": label, "source_value": value})
                    facts.append({
                        "evidence_ref": f"{section_ref}/row:{row_index}",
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
                        "confidence": 1.0,
                        "confidence_basis": "verbatim_source_value",
                        "status": "source_reported",
                    })
                section_entry["rows"].append({
                    "source_row_index": raw_row.get("source_row_index", row_index)
                    if isinstance(raw_row, dict) else row_index,
                    "values": values,
                })

                lower = {_norm(k): v for k, v in row_map.items()}
                player_label = next((k for k in row_map if _norm(k) in _PLAYER_FIELDS), None)
                if player_label and row_map.get(player_label) not in (None, ""):
                    name = str(row_map[player_label]).strip()
                    team_label = next((k for k in row_map if _norm(k) in _TEAM_FIELDS), None)
                    number_label = next((k for k in row_map if _norm(k) in _JERSEY_FIELDS), None)
                    team_value = row_map.get(team_label) if team_label else None
                    team_matches = _team_candidates(team_value, teams)
                    player_mentions.append({
                        "name": name, "team_source_value": team_value,
                        "team_matches": team_matches,
                        "jersey_number": row_map.get(number_label) if number_label else None,
                        "source_role": "player_statistics" if "stat" in section_type else "listed_participant",
                        "evidence_ref": f"{section_ref}/row:{row_index}",
                    })
            sections.append(section_entry)

    # Shared football-language actions provide source-linked actor mentions.
    # They are identity candidates, not automatic proof of team or role.
    for event in events or []:
        for action in event.get("action_sequence") or []:
            name = action.get("source_player_name") or action.get("participant_reference")
            if name:
                player_mentions.append({
                    "name": str(name), "team_source_value": event.get("possession_team_name"),
                    "team_matches": _team_candidates(event.get("possession_team_name"), teams),
                    "jersey_number": None,
                    "source_role": action.get("participant_role") or "action_actor",
                    "evidence_ref": f"event:{event.get('source_order')}/action",
                })

    # Explicit player fields on events are stronger than names inferred from prose.
    for event in events or []:
        source = event.get("source_record") or {}
        for field, role in _ROLE_FIELDS.items():
            value = source.get(field)
            if value in (None, ""):
                continue
            for name in value if isinstance(value, (list, tuple)) else [value]:
                player_mentions.append({
                    "name": str(name), "team_source_value": source.get("team_name") or source.get("possession_team_name"),
                    "team_matches": _team_candidates(source.get("team_name") or source.get("possession_team_name"), teams),
                    "jersey_number": None, "source_role": role,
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
            "candidate_team_ids": [], "candidate_teams": [], "roles": [],
            "jersey_numbers": [], "evidence_refs": [], "confidence": 0.0,
            "status": "unmatched",
        })
        matched = _match_player(name, participants)
        for player in matched:
            pid = player.get("player_id", player.get("id"))
            if pid is not None and pid not in item["candidate_player_ids"]:
                item["candidate_player_ids"].append(pid)
            pname = player.get("full_name") or name
            if pname not in item["candidate_names"]:
                item["candidate_names"].append(pname)
            team_name = player.get("team_name")
            team_id = player.get("team_id")
            if team_name and team_name not in item["candidate_teams"]:
                item["candidate_teams"].append(team_name)
            if team_id is not None and team_id not in item["candidate_team_ids"]:
                item["candidate_team_ids"].append(team_id)
        for team in mention["team_matches"]:
            if team.get("name") not in item["candidate_teams"]:
                item["candidate_teams"].append(team.get("name"))
            if team.get("id") is not None and team["id"] not in item["candidate_team_ids"]:
                item["candidate_team_ids"].append(team["id"])
        if mention.get("source_role") and mention["source_role"] not in item["roles"]:
            item["roles"].append(mention["source_role"])
        jersey = mention.get("jersey_number")
        if jersey not in (None, "") and str(jersey) not in item["jersey_numbers"]:
            item["jersey_numbers"].append(str(jersey))
        if mention["evidence_ref"] not in item["evidence_refs"]:
            item["evidence_refs"].append(mention["evidence_ref"])
        player_count = len(item["candidate_player_ids"])
        team_count = len(item["candidate_team_ids"])
        if player_count == 1 and team_count <= 1:
            item["status"] = "matched" if item["candidate_team_ids"] else "matched_team_unresolved"
            item["confidence"] = 0.96 if team_count else 0.88
        elif player_count > 1 or team_count > 1:
            item["status"] = "ambiguous"
            item["confidence"] = 0.35
        elif team_count == 1:
            item["status"] = "team_identified_player_unmatched"
            item["confidence"] = 0.72
        else:
            item["status"] = "unmatched"
            item["confidence"] = 0.0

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

    coverage = {
        "source_record_count": len(records),
        "reconstructed_section_count": len(sections),
        "source_fact_count": len(facts),
        "player_identity_count": len(identities),
        "matched_player_count": sum(1 for p in identities.values() if p["status"].startswith("matched")),
        "ambiguous_player_count": sum(1 for p in identities.values() if p["status"] == "ambiguous"),
        "unmatched_player_count": sum(1 for p in identities.values() if p["status"] in {"unmatched", "team_identified_player_unmatched"}),
    }
    return {
        "schema_version": 1,
        "source_kind": source_kind,
        "teams": [{
            "id": team.get("id"), "name": team.get("name"),
            "abbreviation": team.get("abbreviation"),
            "aliases": list(team.get("aliases") or []),
        } for team in teams],
        "sections": sections,
        "facts": facts,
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
            "Team possession, offensive attribution, defensive credit, and penalty responsibility remain separate concepts.",
            "Source-reported facts are not automatically approved database values.",
        ],
    }

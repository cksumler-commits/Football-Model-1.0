"""Provider-neutral adapter between PBP source evidence and shared intelligence."""

import re
from datetime import datetime, timezone
from urllib.parse import urlparse
from uuid import uuid4

from roster_intelligence import ServiceIntelligenceProvider

PBP_INTELLIGENCE_CONTEXT = "college_football_pbp"
PBP_CANONICAL_FIELDS = frozenset({
    "quarter", "clock", "down", "distance", "yardline", "description",
    "result", "yards_gained", "possession_team_name", "play_type",
    "event_type", "source_sequence", "source_event_id",
})

# These aliases are intentionally scoped to a table already classified as
# play-by-play. Generic labels such as "YDS", "NO", and "TYPE" are omitted:
# their meaning changes across passing, rushing, receiving, and team tables.
_LOCAL_PBP_FIELD_ALIASES = {
    "qtr": "quarter",
    "quarter": "quarter",
    "period": "quarter",
    "time": "clock",
    "game time": "clock",
    "game clock": "clock",
    "clock": "clock",
    "down": "down",
    "downs": "down",
    "distance": "distance",
    "to go": "distance",
    "yards to go": "distance",
    "spot": "yardline",
    "field position": "yardline",
    "yard line": "yardline",
    "yardline": "yardline",
    "ball on": "yardline",
    "starting spot": "yardline",
    "play": "description",
    "description": "description",
    "play description": "description",
    "play text": "description",
    "result": "result",
    "play result": "result",
    "yards": "yards_gained",
    "yards gained": "yards_gained",
    "gain": "yards_gained",
    "team": "possession_team_name",
    "team name": "possession_team_name",
    "offense": "possession_team_name",
    "offensive team": "possession_team_name",
    "possession": "possession_team_name",
    "possession team": "possession_team_name",
    "play type": "play_type",
    "event type": "event_type",
    "sequence": "source_sequence",
    "play number": "source_sequence",
    "play no": "source_sequence",
    "event id": "source_event_id",
    "event identifier": "source_event_id",
}


def _normalized_label(value):
    return " ".join(str(value or "").casefold().split()).strip()


def _sample_values_fit_field(canonical_field, sample_values):
    """Reject a label interpretation when its observed values contradict it."""
    values = [str(value or "").strip() for value in (sample_values or [])]
    values = [value for value in values if value]
    if not values:
        return True

    if canonical_field == "quarter":
        return all(
            value.casefold() in {"1", "2", "3", "4", "1st", "2nd", "3rd", "4th",
                                 "q1", "q2", "q3", "q4", "first", "second",
                                 "third", "fourth"}
            for value in values
        )
    if canonical_field == "clock":
        return all(
            re.fullmatch(r"\d{1,2}:[0-5]\d", value) is not None
            for value in values
        )
    if canonical_field == "down":
        return all(
            re.fullmatch(r"[1-4](?:st|nd|rd|th)?", value, re.I)
            is not None for value in values
        )
    if canonical_field in {"distance", "yards_gained"}:
        return all(
            re.fullmatch(r"-?\d+(?:\.\d+)?\s*(?:yds?|yards?)?", value, re.I)
            is not None or (
                canonical_field == "distance" and value.casefold() in {"goal", "g"}
            )
            for value in values
        )
    if canonical_field == "yardline":
        return all(
            re.fullmatch(
                r"(?:(?:[A-Za-z]{2,5})\s*)?\d{1,2}", value
            ) is not None
            or re.fullmatch(
                r"(?:own|opp|opponent)\s+\d{1,2}", value, re.I
            ) is not None
            for value in values
        )
    if canonical_field == "possession_team_name":
        return all(not value.isdigit() for value in values)
    return True


def _local_field_interpretation(observation):
    label = observation["source_label"]
    canonical = _LOCAL_PBP_FIELD_ALIASES.get(_normalized_label(label))
    if canonical not in PBP_CANONICAL_FIELDS:
        return None
    if not _sample_values_fit_field(canonical, observation.get("sample_values")):
        return None
    return {
        "status": "recognized",
        "canonical_field": canonical,
        "confidence": 0.98,
        "source": "local_pbp_rules",
        "explanation": (
            "Recognized a play-by-play-specific header alias and verified that "
            "the observed sample values fit the field."
        ),
        "alternatives": [],
    }


def _collect_field_observations(records):
    observations = {}
    for record in records or []:
        for item in record.get("source_field_evidence") or []:
            label = str(item.get("source_label") or "").strip()
            key = _normalized_label(label)
            if not key or len(label) > 150:
                continue
            current = observations.setdefault(key, {
                "source_label": label, "sample_values": [], "nearby_headers": [],
                "element_tag": item.get("element_tag"),
                "element_classes": list(item.get("element_classes") or [])[:12],
                "occurrence_count": 0,
            })
            current["occurrence_count"] += 1
            for value in item.get("sample_values") or []:
                value = str(value or "").strip()
                if value and value not in current["sample_values"] and len(current["sample_values"]) < 12:
                    current["sample_values"].append(value[:300])
            for value in item.get("nearby_headers") or []:
                value = str(value or "").strip()
                if value and value not in current["nearby_headers"] and len(current["nearby_headers"]) < 12:
                    current["nearby_headers"].append(value[:150])
    return list(observations.values())


def apply_confirmed_pbp_field_mappings(records, report):
    """Apply only validated, context-approved PBP aliases; preserve source values."""
    mapping_by_label = {
        _normalized_label(item.get("source_label")): item
        for item in (report or {}).get("recognized_mappings", [])
        if item.get("canonical_field") in PBP_CANONICAL_FIELDS
        and float(item.get("confidence") or 0.0) >= 0.90
    }
    applied = 0
    for record in records or []:
        raw_values = record.get("source_field_values") or {}
        for label, value in raw_values.items():
            mapping = mapping_by_label.get(_normalized_label(label))
            if not mapping:
                continue
            field_name = mapping["canonical_field"]
            existing = record.get(field_name)
            can_replace_synthesized_description = (
                field_name == "description" and record.get("_source_description_synthesized")
            )
            if existing is None or not str(existing).strip() or can_replace_synthesized_description:
                record[field_name] = value
                applied += 1
        record.pop("source_field_values", None)
        record.pop("source_field_evidence", None)
        record.pop("_source_description_synthesized", None)
    if isinstance(report, dict):
        report["applied_mapping_count"] = applied
    return applied


def interpret_pbp_source_fields(
    records, *, source_type, source_url=None, organization_id=None,
    batch_id=None, provider=None,
):
    """Interpret source columns locally first, then consult shared intelligence.

    Local rules keep common, well-evidenced PBP fields usable offline. The
    shared service is reserved for unfamiliar labels and cannot override a
    local interpretation. Every remote interpretation is checked against the
    observed value shape before it is trusted.
    """
    observations = _collect_field_observations(records)
    report = {
        "context": PBP_INTELLIGENCE_CONTEXT,
        "status": "no_structured_fields" if not observations else "completed",
        "observed_field_count": len(observations), "recognized_count": 0,
        "local_recognized_count": 0, "service_recognized_count": 0,
        "review_count": 0, "recognized_mappings": [], "review_labels": [],
        "errors": [],
    }
    if not observations:
        return report

    batch_id = str(batch_id or uuid4())
    parsed_url = urlparse(str(source_url or ""))
    source_domain = parsed_url.hostname.lower().rstrip(".") if parsed_url.hostname else None
    intelligence = provider or ServiceIntelligenceProvider(
        organization_id=organization_id, timeout=1.5,
    )
    structural_context = {
        "record_type": "play_by_play_record",
        "source_kind": PBP_INTELLIGENCE_CONTEXT,
        "source_type": str(source_type or "unknown"),
        "extraction_stage": "source_column_detection",
    }

    service_unavailable = False

    for observation in observations[:60]:
        label = observation["source_label"]
        local_result = _local_field_interpretation(observation)
        if local_result:
            report["recognized_count"] += 1
            report["local_recognized_count"] += 1
            report["recognized_mappings"].append({
                "source_label": label,
                "canonical_field": local_result["canonical_field"],
                "confidence": local_result["confidence"],
                "source": local_result["source"],
                "explanation": local_result["explanation"],
            })
            continue

        if service_unavailable:
            report["review_count"] += 1
            report["review_labels"].append({
                "source_label": label, "status": "service_unavailable",
                "alternatives": [],
                "explanation": "No safe local rule matched; shared intelligence was unavailable.",
                "sample_values": observation["sample_values"],
                "nearby_headers": observation["nearby_headers"],
            })
            continue

        try:
            result = intelligence.interpret_field(
                label, sample_values=observation["sample_values"],
                nearby_headers=observation["nearby_headers"],
                element_tag=observation.get("element_tag"),
                element_classes=observation.get("element_classes"),
                source_url=source_url, batch_id=batch_id,
                context=PBP_INTELLIGENCE_CONTEXT,
                structural_context=structural_context,
            )
            status = str(result.get("status") or "unrecognized")
            canonical = result.get("canonical_field")
            confidence = float(result.get("confidence") or 0.0)
            shape_matches = (
                canonical in PBP_CANONICAL_FIELDS
                and _sample_values_fit_field(canonical, observation["sample_values"])
            )
            if (
                status == "recognized" and shape_matches
                and confidence >= 0.90
            ):
                report["recognized_count"] += 1
                report["service_recognized_count"] += 1
                report["recognized_mappings"].append({
                    "source_label": label, "canonical_field": canonical,
                    "confidence": confidence, "source": "shared_intelligence",
                    "explanation": str(result.get("explanation") or ""),
                })
                continue

            if status == "recognized":
                status = "ambiguous"
            intelligence.submit_candidate(
                label=label, batch_id=batch_id, source_domain=source_domain,
                occurrence_count=observation.get("occurrence_count", 1),
                context=PBP_INTELLIGENCE_CONTEXT,
            )
            report["review_count"] += 1
            report["review_labels"].append({
                "source_label": label, "status": status,
                "alternatives": list(result.get("alternatives") or []),
                "explanation": str(result.get("explanation") or ""),
                "sample_values": observation["sample_values"],
                "nearby_headers": observation["nearby_headers"],
            })
        except Exception as error:
            service_unavailable = True
            report["status"] = "partial" if report["recognized_count"] else "unavailable"
            report["errors"].append(f"{type(error).__name__}: {error}")
            report["review_count"] += 1
            report["review_labels"].append({
                "source_label": label, "status": "service_unavailable",
                "alternatives": [],
                "explanation": "No safe local rule matched; shared intelligence was unavailable.",
                "sample_values": observation["sample_values"],
                "nearby_headers": observation["nearby_headers"],
            })

    if service_unavailable and report["recognized_count"]:
        report["status"] = "partial"

    # Match the shared intelligence evidence contract used by roster imports:
    # one immutable source-label/value observation per sample, with the
    # interpretation decision and football-specific context attached.
    evidence_events = []
    recognized_by_label = {
        _normalized_label(item["source_label"]): item
        for item in report["recognized_mappings"]
    }
    review_by_label = {
        _normalized_label(item["source_label"]): item
        for item in report["review_labels"]
    }
    for item in observations[:60]:
        label_key = _normalized_label(item["source_label"])
        interpretation = recognized_by_label.get(label_key)
        review = review_by_label.get(label_key) or {}
        samples = item["sample_values"] or [""]
        for sample in samples:
            nearby = ", ".join(item["nearby_headers"])
            evidence_events.append({
                "source_label": item["source_label"],
                "source_value": sample,
                "source_url": str(source_url or ""),
                "source_domain": source_domain or "",
                "batch_id": batch_id,
                "stage": "source_column_detection",
                "status": "accepted" if interpretation else "unresolved",
                "reason": (
                    "PBP source column evidence; nearby headers: " + nearby
                    if nearby else "PBP source column evidence."
                ),
                "proposed_field": (
                    interpretation["canonical_field"] if interpretation else None
                ),
                "interpretation_status": (
                    "recognized" if interpretation else review.get("status", "unresolved")
                ),
                "interpretation_source": (
                    interpretation.get("source") if interpretation else None
                ),
                "interpretation_explanation": (
                    interpretation.get("explanation")
                    if interpretation else review.get("explanation", "")
                ),
                "record_type": "play_by_play_record",
                "context": PBP_INTELLIGENCE_CONTEXT,
                "captured_at": datetime.now(timezone.utc).isoformat(),
            })
    submit_evidence = getattr(intelligence, "submit_import_evidence", None)
    if callable(submit_evidence):
        try:
            evidence_result = submit_evidence(
                batch_id=batch_id, source_url=source_url, events=evidence_events,
            )
            report["evidence_submission"] = {
                "status": "submitted",
                "count": int(evidence_result.get("count") or 0),
                "event_ids": list(evidence_result.get("event_ids") or []),
            }
        except Exception as error:
            report["evidence_submission"] = {
                "status": "failed", "count": len(evidence_events),
            }
            report["errors"].append(
                f"Evidence submission failed: {type(error).__name__}: {error}"
            )
    else:
        report["evidence_submission"] = {"status": "unsupported", "count": 0}

    if len(observations) > 60:
        report["errors"].append(
            f"Only the first 60 of {len(observations)} unique source labels were interpreted."
        )
    report["intelligence_batch_id"] = batch_id
    report["source_domain"] = source_domain
    return report

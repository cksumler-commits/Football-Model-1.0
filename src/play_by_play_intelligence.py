"""Provider-neutral adapter between PBP source evidence and shared intelligence."""

import re
from datetime import datetime, timezone
from urllib.parse import urlparse
from uuid import uuid4

from roster_intelligence import ServiceIntelligenceProvider
from football_stat_catalog import STAT_BY_CODE, validate_stat_value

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


def _stat_header_signature(headers):
    """Stable ordered signature of a source stat table's normalized headers."""
    parts = [
        _normalized_label(value)
        for value in (headers or [])
        if _normalized_label(value)
    ]
    return "|".join(parts)[:500]


def _source_provider_context(records):
    """Collect provider/layout identity without assuming one provider per domain."""
    for record in records or []:
        if not isinstance(record, dict):
            continue
        family = str(record.get("source_provider_family") or "").strip().casefold()
        label = str(record.get("source_provider_label") or "").strip()
        kind = str(record.get("source_provider_kind") or "").strip().casefold()
        extraction_mode = str(record.get("source_extraction_mode") or "").strip()
        if family or label or kind or extraction_mode:
            return {
                "provider_family": family or "unknown",
                "provider_label": label or "Unknown provider",
                "provider_kind": kind or "unknown",
                "extraction_mode": extraction_mode or "unknown",
            }
    return {
        "provider_family": "unknown",
        "provider_label": "Unknown provider",
        "provider_kind": "unknown",
        "extraction_mode": "unknown",
    }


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
    provider_context = _source_provider_context(records)
    structural_context = {
        "record_type": "play_by_play_record",
        "source_kind": PBP_INTELLIGENCE_CONTEXT,
        "source_type": str(source_type or "unknown"),
        "extraction_stage": "source_column_detection",
        **provider_context,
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
                    "PBP source column evidence; provider="
                    + provider_context["provider_family"]
                    + "; extraction="
                    + provider_context["extraction_mode"]
                    + ("; nearby headers: " + nearby if nearby else "")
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
            event_ids = list(evidence_result.get("event_ids") or [])
            if len(event_ids) != len(evidence_events):
                raise RuntimeError(
                    "Shared intelligence returned an incomplete evidence-ID list: "
                    f"expected {len(evidence_events)}, received {len(event_ids)}."
                )
            report["evidence_submission"] = {
                "status": "submitted",
                "count": int(evidence_result.get("count") or 0),
                "event_ids": event_ids,
            }
            report["evidence_items"] = [
                {
                    "event_id": event_id,
                    "source_label": event["source_label"],
                    "source_value": event["source_value"],
                    "source_domain": source_domain,
                    "source_url": source_url,
                    "record_type": "play_by_play_record",
                }
                for event, event_id in zip(evidence_events, event_ids)
            ]
        except Exception as error:
            report["evidence_submission"] = {
                "status": "failed", "count": len(evidence_events),
            }
            report["evidence_items"] = []
            report["errors"].append(
                f"Evidence submission failed: {type(error).__name__}: {error}"
            )
    else:
        report["evidence_submission"] = {"status": "unsupported", "count": 0}
        report["evidence_items"] = []

    if len(observations) > 60:
        report["errors"].append(
            f"Only the first 60 of {len(observations)} unique source labels were interpreted."
        )
    report["intelligence_batch_id"] = batch_id
    report["source_domain"] = source_domain
    report["source_url"] = source_url
    return report


def _collect_pbp_stat_observations(records):
    """Collect unknown scalar stat labels with their player/team and group context."""
    # Import lazily to keep the adapter independent from the PBP parser at
    # module-import time while reusing its authoritative local stat catalog.
    from play_by_play_import import (
        _COMPOUND_SOURCE_STAT_COMPONENTS,
        _header_key,
        _source_stat_header_code,
        _team_stat_group_from_heading,
    )

    sections = records[0].get("source_sections") if records else None
    observations = {}
    if not isinstance(sections, list):
        return []

    identity_headers = {
        "team", "team name", "school", "opponent", "player", "player name",
        "name", "athlete", "#", "jersey", "jersey number", "player number",
        "pos", "position", "class", "year",
    }

    def add_observation(scope, group, label, samples, nearby_headers, section):
        label = str(label or "").strip()
        key = _header_key(label)
        normalized_group = str(group or "").strip().casefold() or None
        if not key or len(label) > 150:
            return
        # Compound headers already have explicit component definitions. Do not
        # ask the service to collapse them into a single scalar statistic.
        if (
            (scope, normalized_group, key) in _COMPOUND_SOURCE_STAT_COMPONENTS
            or (scope == "team" and ("team", None, key) in _COMPOUND_SOURCE_STAT_COMPONENTS)
        ):
            return
        sample_values = []
        for value in samples or []:
            value = str(value or "").strip()
            if value and value.casefold() not in {"-", "—", "–", "n/a", "na", "none", "null"}:
                if value not in sample_values and len(sample_values) < 12:
                    sample_values.append(value[:120])
        if not sample_values:
            return
        local_code = _source_stat_header_code(normalized_group, label, scope)
        source_table_index = section.get("source_table_index")
        try:
            source_table_index = (
                int(source_table_index) if source_table_index is not None else None
            )
        except (TypeError, ValueError):
            source_table_index = None
        header_signature = _stat_header_signature(nearby_headers)
        observation_key = (
            scope, normalized_group, key, header_signature, source_table_index,
        )
        item = observations.setdefault(observation_key, {
            "source_label": label,
            "stat_scope": scope,
            "stat_group": normalized_group,
            "sample_values": [],
            "nearby_headers": [],
            "occurrence_count": 0,
            "source_table_index": source_table_index,
            "header_signature": header_signature,
            "local_stat_code": local_code,
        })
        item["occurrence_count"] += 1
        for value in sample_values:
            if value not in item["sample_values"] and len(item["sample_values"]) < 12:
                item["sample_values"].append(value)
        for header in nearby_headers or []:
            header = str(header or "").strip()
            if header and header not in item["nearby_headers"] and len(item["nearby_headers"]) < 16:
                item["nearby_headers"].append(header[:150])
        if not item.get("local_stat_code") and local_code:
            item["local_stat_code"] = local_code

    for section in sections:
        section_type = str(section.get("section_type") or "").strip()
        if section_type not in {"player_statistics", "team_statistics"}:
            continue
        scope = "player" if section_type == "player_statistics" else "team"
        headers = list(section.get("headers") or [])
        rows = section.get("rows") or []
        group = str(section.get("stat_group") or "").strip().casefold() or None

        label_column = None
        if scope == "team":
            label_column = next((
                index for index, header in enumerate(headers)
                if _header_key(header) in {"statistic", "stat", "category"}
            ), None)

        if scope == "team" and label_column is not None:
            active_group = group
            for row in rows:
                values = list(row.get("values") or [])
                if label_column >= len(values):
                    continue
                label = str(values[label_column] or "").strip()
                if not label:
                    continue
                heading_group = _team_stat_group_from_heading(label)
                if heading_group:
                    active_group = heading_group
                    continue
                samples = [
                    value for index, value in enumerate(values)
                    if index != label_column
                ]
                add_observation(
                    scope, active_group, label, samples, headers, section,
                )
            continue

        for column_index, header in enumerate(headers):
            label = str(header or "").strip()
            if not label or _header_key(label) in identity_headers:
                continue
            samples = [
                (row.get("values") or [])[column_index]
                for row in rows
                if column_index < len(row.get("values") or [])
            ]
            add_observation(scope, group, label, samples, headers, section)

    return list(observations.values())


def _stat_samples_fit(canonical_stat_code, stat_scope, stat_group, sample_values):
    stat = STAT_BY_CODE.get(canonical_stat_code)
    if (
        stat is None
        or stat.scope != stat_scope
        or stat.derived
        or not sample_values
    ):
        return False
    group_categories = {
        "passing": {"Passing"},
        "rushing": {"Rushing"},
        "receiving": {"Receiving"},
        "defense": {"Defense", "Coverage"},
        "punting": {"Punting"},
        "kick_returns": {"Returns"},
        "punt_returns": {"Returns"},
        "kicking": {"Kicking"},
        "scoring": {"Scoring"},
    }
    expected_categories = group_categories.get(str(stat_group or "").casefold())
    if expected_categories and stat.category not in expected_categories:
        return False
    from play_by_play_import import _source_stat_numeric_value
    valid_count = 0
    for raw_value in sample_values:
        numeric_value = _source_stat_numeric_value(raw_value)
        if numeric_value is None:
            return False
        try:
            validate_stat_value(canonical_stat_code, numeric_value)
        except (KeyError, TypeError, ValueError):
            return False
        valid_count += 1
    return valid_count > 0


def interpret_pbp_source_stats(
    records, *, source_type, source_url=None, organization_id=None,
    batch_id=None, provider=None,
):
    """Interpret box-score stat labels using scope, stat group, and sample values.

    Existing local catalog aliases always take precedence. The shared service
    is consulted only for unfamiliar scalar labels, and its answer must resolve
    to a real catalog stat with the correct player/team scope and valid samples.
    """
    observations = _collect_pbp_stat_observations(records)
    report = {
        "context": PBP_INTELLIGENCE_CONTEXT,
        "status": "no_stat_sections" if not observations else "completed",
        "observed_stat_label_count": len(observations),
        "recognized_count": 0, "local_recognized_count": 0,
        "service_recognized_count": 0, "review_count": 0,
        "recognized_mappings": [], "review_labels": [], "errors": [],
    }
    if not observations:
        return report

    batch_id = str(batch_id or uuid4())
    parsed_url = urlparse(str(source_url or ""))
    source_domain = parsed_url.hostname.lower().rstrip(".") if parsed_url.hostname else None
    intelligence = provider or ServiceIntelligenceProvider(
        organization_id=organization_id, timeout=1.5,
    )
    provider_context = _source_provider_context(records)
    report["source_url"] = source_url
    report["source_domain"] = source_domain
    report["provider_context"] = dict(provider_context)
    service_unavailable = False

    for item in observations[:120]:
        label = item["source_label"]
        scope = item["stat_scope"]
        group = item["stat_group"]
        local_code = item.get("local_stat_code")
        if local_code in STAT_BY_CODE and STAT_BY_CODE[local_code].scope == scope:
            report["recognized_count"] += 1
            report["local_recognized_count"] += 1
            report["recognized_mappings"].append({
                "source_label": label, "stat_scope": scope, "stat_group": group,
                "canonical_stat_code": local_code, "confidence": 0.99,
                "source": "local_stat_catalog",
                "sample_values": item["sample_values"],
                "nearby_headers": item["nearby_headers"],
                "source_table_index": item.get("source_table_index"),
                "header_signature": item["header_signature"],
            })
            continue

        if service_unavailable:
            report["review_count"] += 1
            report["review_labels"].append({
                "source_label": label, "stat_scope": scope, "stat_group": group,
                "status": "service_unavailable", "sample_values": item["sample_values"],
                "nearby_headers": item["nearby_headers"],
                "source_table_index": item.get("source_table_index"),
                "header_signature": item["header_signature"],
                "explanation": "No safe local stat mapping matched; shared intelligence was unavailable.",
            })
            continue

        header_signature = item["header_signature"]
        structural_context = {
            "record_type": "source_stat_observation",
            "source_kind": PBP_INTELLIGENCE_CONTEXT,
            "source_type": str(source_type or "unknown"),
            "extraction_stage": "source_stat_label_interpretation",
            **provider_context,
            "stat_scope": scope,
            "stat_group": group,
            "header_signature": header_signature,
            "source_table_index": item.get("source_table_index"),
        }
        try:
            result = intelligence.interpret_field(
                label, sample_values=item["sample_values"],
                nearby_headers=item["nearby_headers"],
                source_url=source_url, batch_id=batch_id,
                context=PBP_INTELLIGENCE_CONTEXT,
                structural_context=structural_context,
            )
            status = str(result.get("status") or "unrecognized")
            canonical = result.get("canonical_field")
            confidence = float(result.get("confidence") or 0.0)
            if (
                status == "recognized"
                and canonical in STAT_BY_CODE
                and _stat_samples_fit(canonical, scope, group, item["sample_values"])
                and confidence >= 0.95
            ):
                report["recognized_count"] += 1
                report["service_recognized_count"] += 1
                report["recognized_mappings"].append({
                    "source_label": label, "stat_scope": scope, "stat_group": group,
                    "canonical_stat_code": canonical, "confidence": confidence,
                    "source": "shared_intelligence",
                    "explanation": str(result.get("explanation") or ""),
                    "sample_values": item["sample_values"],
                    "nearby_headers": item["nearby_headers"],
                    "source_table_index": item.get("source_table_index"),
                    "header_signature": item["header_signature"],
                })
                continue
            if status == "recognized":
                status = "ambiguous"
            if status != "rejected":
                intelligence.submit_candidate(
                    label=label, batch_id=batch_id, source_domain=source_domain,
                    occurrence_count=item["occurrence_count"],
                    context=PBP_INTELLIGENCE_CONTEXT,
                )
            report["review_count"] += 1
            report["review_labels"].append({
                "source_label": label, "stat_scope": scope, "stat_group": group,
                "status": status, "sample_values": item["sample_values"],
                "nearby_headers": item["nearby_headers"],
                "source_table_index": item.get("source_table_index"),
                "header_signature": item["header_signature"],
                "alternatives": list(result.get("alternatives") or []),
                "explanation": str(result.get("explanation") or ""),
            })
        except Exception as error:
            service_unavailable = True
            report["status"] = "partial" if report["recognized_count"] else "unavailable"
            report["errors"].append(f"{type(error).__name__}: {error}")
            report["review_count"] += 1
            report["review_labels"].append({
                "source_label": label, "stat_scope": scope, "stat_group": group,
                "status": "service_unavailable", "sample_values": item["sample_values"],
                "nearby_headers": item["nearby_headers"],
                "source_table_index": item.get("source_table_index"),
                "header_signature": item["header_signature"],
                "explanation": "No safe local stat mapping matched; shared intelligence was unavailable.",
            })

    if service_unavailable and report["recognized_count"]:
        report["status"] = "partial"

    evidence_events = []
    evidence_metadata = []
    recognized_by_key = {
        (
            item["stat_scope"], item.get("stat_group"),
            _normalized_label(item["source_label"]),
            item.get("header_signature"), item.get("source_table_index"),
        ): item
        for item in report["recognized_mappings"]
    }
    review_by_key = {
        (
            item["stat_scope"], item.get("stat_group"),
            _normalized_label(item["source_label"]),
            item.get("header_signature"), item.get("source_table_index"),
        ): item
        for item in report["review_labels"]
    }
    for item in observations[:120]:
        key = (
            item["stat_scope"], item.get("stat_group"),
            _normalized_label(item["source_label"]),
            item.get("header_signature"), item.get("source_table_index"),
        )
        interpretation = recognized_by_key.get(key)
        review = review_by_key.get(key) or {}
        for sample in item["sample_values"] or [""]:
            context_reason = (
                f"PBP stat evidence; scope={item['stat_scope']}; "
                f"group={item.get('stat_group') or 'unspecified'}; "
                f"nearby headers={', '.join(item['nearby_headers'])}"
            )
            evidence_events.append({
                "source_label": item["source_label"],
                "source_value": sample,
                "source_url": str(source_url or ""),
                "source_domain": source_domain or "",
                "batch_id": batch_id,
                "stage": "source_stat_label_interpretation",
                "status": "accepted" if interpretation else "unresolved",
                "reason": (
                    context_reason
                    + f"; provider={provider_context['provider_family']}"
                    + f"; extraction={provider_context['extraction_mode']}"
                ),
                "proposed_field": (
                    interpretation["canonical_stat_code"] if interpretation else None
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
                "record_type": "source_stat_observation",
                "context": PBP_INTELLIGENCE_CONTEXT,
                "stat_scope": item["stat_scope"],
                "stat_group": item.get("stat_group"),
                "provider_family": provider_context["provider_family"],
                "extraction_mode": provider_context["extraction_mode"],
                "header_signature": item["header_signature"],
                "source_table_index": item.get("source_table_index"),
                "captured_at": datetime.now(timezone.utc).isoformat(),
            })
            evidence_metadata.append({
                "source_label": item["source_label"],
                "source_value": sample,
                "stat_scope": item["stat_scope"],
                "stat_group": item.get("stat_group"),
                "source_domain": source_domain,
                "source_url": source_url,
                "record_type": "source_stat_observation",
                "provider_family": provider_context["provider_family"],
                "extraction_mode": provider_context["extraction_mode"],
                "header_signature": item["header_signature"],
                "source_table_index": item.get("source_table_index"),
            })
    submit_evidence = getattr(intelligence, "submit_import_evidence", None)
    if callable(submit_evidence):
        try:
            evidence_result = submit_evidence(
                batch_id=batch_id, source_url=source_url, events=evidence_events,
            )
            event_ids = list(evidence_result.get("event_ids") or [])
            if len(event_ids) != len(evidence_events):
                raise RuntimeError(
                    "Shared intelligence returned an incomplete evidence-ID list: "
                    f"expected {len(evidence_events)}, received {len(event_ids)}."
                )
            report["evidence_submission"] = {
                "status": "submitted",
                "count": int(evidence_result.get("count") or 0),
                "event_ids": event_ids,
            }
            report["evidence_items"] = [
                {**item, "event_id": event_id}
                for item, event_id in zip(evidence_metadata, event_ids)
            ]
        except Exception as error:
            report["evidence_submission"] = {
                "status": "failed", "count": len(evidence_events),
            }
            report["evidence_items"] = []
            report["errors"].append(
                f"Evidence submission failed: {type(error).__name__}: {error}"
            )
    else:
        report["evidence_submission"] = {"status": "unsupported", "count": 0}
        report["evidence_items"] = []

    if len(observations) > 120:
        report["errors"].append(
            f"Only the first 120 of {len(observations)} unique stat labels were interpreted."
        )
    report["intelligence_batch_id"] = batch_id
    report["source_domain"] = source_domain
    report["source_url"] = source_url
    return report

"""Provider-neutral adapter between PBP source evidence and shared intelligence."""

from urllib.parse import urlparse
from uuid import uuid4

from roster_intelligence import ServiceIntelligenceProvider

PBP_INTELLIGENCE_CONTEXT = "college_football_pbp"
PBP_CANONICAL_FIELDS = frozenset({
    "quarter", "clock", "down", "distance", "yardline", "description",
    "result", "yards_gained", "possession_team_name", "play_type",
    "event_type", "source_sequence", "source_event_id",
})


def _collect_field_observations(records):
    observations = {}
    for record in records or []:
        for item in record.get("source_field_evidence") or []:
            label = str(item.get("source_label") or "").strip()
            key = " ".join(label.casefold().split())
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
        " ".join(str(item.get("source_label") or "").casefold().split()): item
        for item in (report or {}).get("recognized_mappings", [])
        if item.get("canonical_field") in PBP_CANONICAL_FIELDS
        and float(item.get("confidence") or 0.0) >= 0.90
    }
    applied = 0
    for record in records or []:
        raw_values = record.get("source_field_values") or {}
        for label, value in raw_values.items():
            mapping = mapping_by_label.get(" ".join(str(label).casefold().split()))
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
    """Record source-column observations; never rewrite or auto-map source rows."""
    observations = _collect_field_observations(records)
    report = {
        "context": PBP_INTELLIGENCE_CONTEXT,
        "status": "no_structured_fields" if not observations else "completed",
        "observed_field_count": len(observations), "recognized_count": 0,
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
    for observation in observations[:60]:
        label = observation["source_label"]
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
            if status == "recognized" and canonical in PBP_CANONICAL_FIELDS:
                report["recognized_count"] += 1
                report["recognized_mappings"].append({
                    "source_label": label, "canonical_field": canonical,
                    "confidence": float(result.get("confidence") or 0.0),
                    "explanation": str(result.get("explanation") or ""),
                })
                continue
            if status == "recognized" and canonical not in PBP_CANONICAL_FIELDS:
                status = "ambiguous"
            intelligence.submit_candidate(
                    label=label, batch_id=batch_id, source_domain=source_domain,
                    occurrence_count=observation.get("occurrence_count", 1), context=PBP_INTELLIGENCE_CONTEXT,
                )
            report["review_count"] += 1
            report["review_labels"].append({
                "source_label": label, "status": status,
                "alternatives": list(result.get("alternatives") or []),
                "explanation": str(result.get("explanation") or ""),
            })
        except Exception as error:
            report["status"] = "unavailable"
            report["errors"].append(f"{type(error).__name__}: {error}")
            break
    if len(observations) > 60:
        report["errors"].append(
            f"Only the first 60 of {len(observations)} unique source labels were interpreted."
        )
    report["intelligence_batch_id"] = batch_id
    report["source_domain"] = source_domain
    return report

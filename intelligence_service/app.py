
import json
import re
from typing import Literal, Optional
from uuid import UUID
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from intelligence_service.database import get_intelligence_connection


SERVICE_NAME = "Football Intelligence Service"
SERVICE_VERSION = "0.2.2"
KNOWLEDGE_VERSION = "bootstrap-0"


app = FastAPI(
    title=SERVICE_NAME,
    description=(
        "Shared football intelligence API for interpreting "
        "roster terminology and supporting football data extraction."
    ),
    version=SERVICE_VERSION,
)


# ============================================================
# REQUEST AND RESPONSE MODELS
# ============================================================

class FieldInterpretationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_label: str = Field(
        min_length=1,
        max_length=150,
    )

    context: Optional[str] = Field(
        default="college_roster",
        max_length=100,
    )

    batch_id: Optional[UUID] = None
    source_url: Optional[str] = Field(default=None, max_length=2000)
    organization_id: Optional[str] = Field(default=None, max_length=128)
    sample_values: list[str] = Field(default_factory=list, max_length=12)
    nearby_headers: list[str] = Field(default_factory=list, max_length=30)
    surrounding_record: dict = Field(default_factory=dict)
    structural_context: dict = Field(default_factory=dict)
    page_section: Optional[str] = Field(default=None, max_length=300)
    element_tag: Optional[str] = Field(default=None, max_length=50)
    element_classes: list[str] = Field(default_factory=list, max_length=30)

    client_version: Optional[str] = Field(
        default=None,
        max_length=50,
    )

    client_knowledge_version: Optional[str] = Field(
        default=None,
        max_length=50,
    )


class FieldInterpretationResponse(BaseModel):
    source_label: str
    canonical_field: Optional[str] = None
    status: Literal[
        "recognized",
        "ambiguous",
        "unrecognized",
        "rejected",
    ]
    confidence: float = Field(ge=0.0, le=1.0)
    source: str
    knowledge_version: str
    alternatives: list[str] = Field(default_factory=list)
    explanation: str


class CandidateSubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_label: str = Field(
        min_length=1,
        max_length=150,
    )

    batch_id: UUID

    source_domain: Optional[str] = Field(
        default=None,
        max_length=255,
    )

    occurrence_count: int = Field(
        default=1,
        ge=1,
        le=10000,
    )

    context: str = Field(default="college_roster", min_length=1, max_length=100)


class ConceptProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    knowledge_key: str = Field(min_length=1, max_length=100)
    display_name: str = Field(min_length=1, max_length=150)
    category: str = Field(min_length=1, max_length=50)
    description: Optional[str] = Field(default=None, max_length=2000)


class ConceptCandidateApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: int = Field(gt=0)


class CandidateApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: int = Field(gt=0)

    knowledge_key: str = Field(
        min_length=1,
        max_length=150,
    )

    reason: Optional[str] = Field(default=None, max_length=1000)


class CandidateRejectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: int = Field(gt=0)
    reason: Optional[str] = Field(default=None, max_length=1000)

class RosterImportEvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: UUID
    source_url: Optional[str] = Field(default=None, max_length=2000)
    events: list[dict] = Field(default_factory=list, max_length=5000)


class RosterImportDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ids: list[int] = Field(min_length=1, max_length=500)
    decision_type: Literal["map", "ignore", "reject", "retry"] 
    selected_field: Optional[str] = Field(default=None, max_length=100)
    scope: Literal["import", "website", "page", "global"] = "import"
    source_path: Optional[str] = Field(default=None, max_length=1000)
    context: str = Field(default="college_roster", min_length=1, max_length=100)
    reason: Optional[str] = Field(default=None, max_length=1000)
    custom_field_name: Optional[str] = Field(default=None, max_length=80)
    organization_id: Optional[str] = Field(default=None, max_length=128)
    stat_scope: Optional[Literal["player", "team"]] = None
    stat_group: Optional[Literal[
        "passing", "rushing", "receiving", "defense", "punting",
        "kick_returns", "punt_returns", "kicking", "scoring",
    ]] = None
    provider_family: Optional[str] = Field(default=None, max_length=80)
    extraction_mode: Optional[str] = Field(default=None, max_length=100)
    header_signature: Optional[str] = Field(default=None, max_length=500)


class WebsiteMappingResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_url: str = Field(min_length=1, max_length=2000)
    source_label: str = Field(min_length=1, max_length=150)
    context: str = Field(default="college_roster", min_length=1, max_length=100)
    organization_id: Optional[str] = Field(default=None, max_length=128)


class WebsiteFieldMappingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_domain: str = Field(min_length=1, max_length=255)
    source_label: str = Field(min_length=1, max_length=150)
    source_path: Optional[str] = Field(default=None, max_length=1000)
    context: str = Field(default="college_roster", min_length=1, max_length=100)
    knowledge_key: Optional[str] = Field(default=None, max_length=100)
    custom_field_name: Optional[str] = Field(default=None, max_length=80)
    organization_id: Optional[str] = Field(default=None, max_length=128)


# ============================================================
# NORMALIZATION HELPERS
# ============================================================

def normalize_label(label: str) -> str:
    return " ".join(
        str(label or "").casefold().split()
    )


def normalize_source_domain(domain: Optional[str]):
    if domain is None:
        return None

    domain = domain.strip().lower().rstrip(".")

    if not domain:
        return None

    pattern = (
        r"^(?=.{1,253}$)"
        r"[a-z0-9]+"
        r"(?:[a-z0-9-]*[a-z0-9])?"
        r"(?:\.[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?)*$"
    )

    if not re.fullmatch(pattern, domain):
        raise HTTPException(
            status_code=422,
            detail=(
                "source_domain must contain only "
                "a valid hostname."
            ),
        )

    return domain


# ============================================================
# SERVICE HEALTH AND VERSION
# ============================================================

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": SERVICE_NAME,
        "service_version": SERVICE_VERSION,
    }


@app.get("/v1/version")
def get_version():
    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:

            cursor.execute(
                """
                SELECT COUNT(*)
                FROM knowledge_concepts
                WHERE status = 'active'
                """
            )

            concept_count = cursor.fetchone()[0]

            cursor.execute(
                """
                SELECT COUNT(*)
                FROM knowledge_aliases
                WHERE status = 'active'
                """
            )

            alias_count = cursor.fetchone()[0]

    return {
        "service": SERVICE_NAME,
        "service_version": SERVICE_VERSION,
        "knowledge_version": KNOWLEDGE_VERSION,
        "knowledge_registry": "connected",
        "active_concepts": concept_count,
        "active_aliases": alias_count,
    }


# ============================================================
# FIELD INTERPRETATION
# ============================================================

def _sample_supports_field(knowledge_key, sample_values):
    """Conservative value-shape checks; these are evidence, not definitions."""
    import re

    values = [
        str(value or "").strip()
        for value in sample_values
        if str(value or "").strip()
    ]
    if not values:
        return None, "No sample values were supplied."

    patterns = {
        "jersey_number": r"^#?\d{1,2}$",
        "height": r"^(?:[4-7]\s*[-'’]\s*\d{1,2}\s*(?:\"|in|'{1,2})?|\d{2,3}\s*cm)$",
        "weight": r"^\d{2,3}(?:\s*(?:lbs?|pounds?))?$",
        "position": r"^[A-Za-z0-9+./ -]{1,24}$",
        "class_year": r"^(?:fr|so|jr|sr|gr|rfr|rso|rjr|rsr|freshman|sophomore|junior|senior|graduate|5th(?:\s*year)?|fifth\s*year|redshirt\s*(?:freshman|sophomore|junior|senior))$",
        "name": r"^[A-Za-z][A-Za-z'. -]+\s+[A-Za-z][A-Za-z'. -]+$",
        "first_name": r"^[A-Za-z][A-Za-z'. -]*$",
        "last_name": r"^[A-Za-z][A-Za-z'. -]*$",
        "experience": r"^(?:\d+(?:\.\d+)?(?:\s*(?:years?|seasons?))?|[A-Za-z][A-Za-z0-9 .+/-]*)$",
        "social_links": r"(?:https?://\S+|www\.\S+|@[A-Za-z0-9_.-]+)",
    }
    pattern = patterns.get(knowledge_key)
    if pattern is None:
        if knowledge_key in {
            "hometown", "high_school", "previous_school", "experience",
            "staff_role", "job_title", "coach_title", "recruiting_role",
            "major", "transfer_status",
        }:
            valid_text = [
                any(character.isalpha() for character in value)
                and not value.startswith(("http://", "https://", "www."))
                and "@" not in value
                and not re.fullmatch(r"\d+", value)
                for value in values
            ]
            if all(valid_text):
                return True, (
                    "Sample values are plausible descriptive text for this field."
                )
            return False, (
                "Sample values do not look like descriptive field values."
            )
        return None, "This field has no safe value-only validation rule."

    valid = [
        bool(re.fullmatch(pattern, value, re.IGNORECASE))
        and not (
            knowledge_key == "position"
            and re.search(
                r"\b(?:coach|analyst|director|assistant|trainer|coordinator|manager|operations)\b",
                value,
                re.IGNORECASE,
            )
        )
        for value in values
    ]
    if all(valid):
        return True, "Sample values match the expected value shape."
    if not any(valid):
        return False, "Sample values conflict with the expected value shape."
    return None, "Sample values are mixed; contextual review is required."


PBP_INTELLIGENCE_CONTEXT = "college_football_pbp"
PBP_INTELLIGENCE_FIELDS = {
    "quarter", "clock", "down", "distance", "yardline", "description",
    "result", "yards_gained", "possession_team_name", "play_type",
    "event_type", "source_sequence", "source_event_id",
}


def _pbp_sample_supports_field(knowledge_key, sample_values):
    import re
    values = [str(value or "").strip() for value in sample_values if str(value or "").strip()]
    if not values:
        return None, "No sample values were supplied."
    patterns = {
        "quarter": r"^(?:[1-4]|q[1-4]|[1-4](?:st|nd|rd|th)?(?:\s+quarter)?)$",
        "clock": r"^(?:[0-9]{1,2}:?[0-5][0-9])$",
        "down": r"^(?:[1-4]|[1-4](?:st|nd|rd|th))$",
        "distance": r"^(?:[0-9]{1,2}|goal|goal\s+to\s+go)$",
        "yardline": r"^(?:[A-Za-z]{2,8}\s*)?(?:[0-9]{1,2}|50)(?:\s*(?:yard line|yd line))?$|^(?:own|opp|opponent)\s+[0-9]{1,2}$",
        "yards_gained": r"^-?[0-9]{1,3}$|^(?:no gain|loss of [0-9]{1,3})$",
        "source_sequence": r"^[A-Za-z0-9._-]{1,40}$",
        "source_event_id": r"^[A-Za-z0-9._:-]{1,80}$",
        "play_type": r"^(?:run|rush|pass|sack|punt|kickoff|field goal|pat|try|kneel|spike|unknown)$",
        "event_type": r"^(?:play|scrimmage|run|pass|punt|kickoff|field goal|pat|penalty|timeout|replay|quarter break|no play|administrative|unknown)$",
    }
    if knowledge_key in patterns:
        valid = [bool(re.fullmatch(patterns[knowledge_key], value, re.I)) for value in values]
        if all(valid):
            return True, "Sample values match the expected play-by-play field shape."
        if not any(valid):
            return False, "Sample values conflict with the expected play-by-play field shape."
        return None, "Sample values are mixed; review is required."
    if knowledge_key in {"description", "result", "possession_team_name"}:
        valid = [any(ch.isalpha() for ch in value) and len(value) <= 300 for value in values]
        if all(valid):
            return True, "Sample values contain plausible football event text."
        if not any(valid):
            return False, "Sample values do not resemble football event text."
        return None, "Sample values are mixed; review is required."
    return None, "This PBP field has no safe value-shape validator."


def _contextual_match_evidence(
    knowledge_key,
    source_label,
    context,
    nearby_headers,
    sample_values,
    structural_context,
):
    if context == PBP_INTELLIGENCE_CONTEXT:
        if knowledge_key not in PBP_INTELLIGENCE_FIELDS:
            return False, 0.0, "This concept is not part of the canonical play-by-play field set."
        if structural_context.get("record_type") != "play_by_play_record" or structural_context.get("source_kind") != PBP_INTELLIGENCE_CONTEXT:
            return None, 0.0, "The source does not provide the required play-by-play record structure."
        supported, reason = _pbp_sample_supports_field(knowledge_key, sample_values)
        if supported is True:
            return True, 0.93, reason
        if supported is False:
            return False, 0.0, reason
        return None, 0.0, reason

    headers = {
        normalize_label(value)
        for value in nearby_headers
        if str(value or "").strip()
        and normalize_label(value) != normalize_label(source_label)
    }
    normalized_key = (
        normalize_label(knowledge_key).replace(" ", "").replace("_", "")
    )

    # Semantic contexts are not interchangeable. A global alias may be
    # available in several contexts, but player-only concepts must never
    # become staff titles merely because a text value happens to fit.
    player_only_fields = {
        "jerseynumber", "height", "weight", "classyear",
        "hometown", "highschool", "previousschool",
        "playerposition", "position",
    }
    staff_only_fields = {
        "staffrole", "jobtitle", "coachtitle", "recruitingrole",
    }
    if context == "staff_directory" and normalized_key in player_only_fields:
        return False, 0.0, (
            "This concept describes player roster data and is not eligible "
            "for automatic mapping in a staff-directory context."
        )
    if context == "college_roster" and normalized_key in staff_only_fields:
        return False, 0.0, (
            "This concept describes staff-directory data and is not eligible "
            "for automatic mapping in a player-roster context."
        )

    header_match = any(
        normalized_key in header.replace(" ", "").replace("_", "")
        or header.replace(" ", "").replace("_", "") in normalized_key
        for header in headers
    )

    record_type = normalize_label(structural_context.get("record_type", ""))
    source_kind = normalize_label(structural_context.get("source_kind", ""))
    has_record_structure = bool(record_type or source_kind)

    value_match, value_explanation = _sample_supports_field(
        knowledge_key, sample_values
    )

    if value_match is False:
        return False, 0.0, value_explanation

    if header_match and has_record_structure:
        return True, 0.96, (
            "The surrounding header and roster structure support this mapping."
        )

    if value_match is True and has_record_structure:
        return True, 0.90, value_explanation

    return None, 0.0, (
        "The alias matched, but surrounding headers, values, and record "
        "structure do not establish the correct field."
    )


@app.post(
    "/v1/fields/interpret",
    response_model=FieldInterpretationResponse,
)
def interpret_field(request: FieldInterpretationRequest):
    import json

    label = str(request.source_label or "").strip()
    normalized = normalize_label(label)
    context = normalize_label(request.context or "").replace(" ", "_") or None

    if not normalized:
        return FieldInterpretationResponse(
            source_label=request.source_label,
            status="unrecognized",
            confidence=0.0,
            source="database_registry",
            knowledge_version=KNOWLEDGE_VERSION,
            explanation="The source label is empty.",
        )

    selected = None
    status = "unrecognized"
    confidence = 0.0
    explanation = "No matching active alias was found."
    alternatives = []

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            source_domain = (
                normalize_source_domain(urlparse(request.source_url).hostname)
                if request.source_url and urlparse(request.source_url).hostname
                else None
            )
            website_mapping_found = False
            structural = request.structural_context or {}
            if context == "college_football_pbp" and source_domain:
                stat_scope = str(structural.get("stat_scope") or "").casefold()
                stat_group = str(structural.get("stat_group") or "").casefold()
                provider_family = str(structural.get("provider_family") or "").casefold()
                extraction_mode = str(structural.get("extraction_mode") or "").casefold()
                header_signature = str(structural.get("header_signature") or "")
                if (
                    request.organization_id and stat_scope in {"player", "team"}
                    and stat_group and provider_family and extraction_mode
                    and header_signature
                ):
                    cursor.execute(
                        """
                        SELECT stat_code, status
                        FROM pbp_stat_mappings
                        WHERE organization_id = %s
                          AND source_domain = %s
                          AND (source_path = %s OR source_path = '*')
                          AND normalized_label = %s
                          AND provider_family = %s
                          AND extraction_mode = %s
                          AND stat_scope = %s
                          AND stat_group = %s
                          AND header_signature = %s
                          AND status IN ('active', 'inactive')
                        ORDER BY
                            CASE WHEN source_path = %s THEN 0 ELSE 1 END,
                            updated_at DESC
                        LIMIT 1
                        """,
                        (
                            request.organization_id, source_domain,
                            urlparse(request.source_url).path or "/",
                            normalized, provider_family, extraction_mode,
                            stat_scope, stat_group, header_signature,
                            urlparse(request.source_url).path or "/",
                        ),
                    )
                    pbp_stat_mapping = cursor.fetchone()
                    if pbp_stat_mapping:
                        stat_code, mapping_status = pbp_stat_mapping
                        website_mapping_found = True
                        if mapping_status == "active":
                            selected = (None, stat_code, stat_code, context)
                            status = "recognized"
                            confidence = 1.0
                            explanation = (
                                "Applied an approved PBP stat mapping for the exact "
                                "organization, source domain, provider, extraction mode, "
                                "table-header layout, player/team scope, and stat group."
                            )
                        else:
                            status = "rejected"
                            confidence = 1.0
                            explanation = (
                                "This source-stat label was explicitly rejected for "
                                "this exact organization/provider/layout/scope/group "
                                "context and will not be automatically mapped."
                            )
            if (
                context == "college_football_pbp"
                and source_domain
                and request.organization_id
                and not website_mapping_found
                and stat_scope in {"player", "team"}
                and stat_group and provider_family and extraction_mode
                and header_signature
            ):
                cursor.execute(
                    """
                    SELECT e.source_url, d.scope
                    FROM roster_import_events e
                    JOIN LATERAL (
                        SELECT decision_type, scope
                        FROM roster_import_decisions
                        WHERE event_id = e.id
                          AND scope IN ('website', 'page')
                        ORDER BY id DESC
                        LIMIT 1
                    ) d ON TRUE
                    WHERE e.source_domain = %s
                      AND e.context = 'college_football_pbp'
                      AND e.record_type = 'source_stat_observation'
                      AND e.status = 'unresolved'
                      AND lower(regexp_replace(btrim(e.source_label), '\\s+', ' ', 'g')) = %s
                      AND e.evidence->>'organization_id' = %s
                      AND e.evidence->>'stat_scope' = %s
                      AND e.evidence->>'stat_group' = %s
                      AND e.evidence->>'provider_family' = %s
                      AND e.evidence->>'extraction_mode' = %s
                      AND e.evidence->>'header_signature' = %s
                      AND d.decision_type = 'reject'
                      AND d.scope IN ('website', 'page')
                    ORDER BY e.id DESC
                    LIMIT 50
                    """,
                    (
                        source_domain, normalized, request.organization_id,
                        stat_scope, stat_group, provider_family,
                        extraction_mode, header_signature,
                    ),
                )
                rejected_evidence = cursor.fetchall()
                current_path = urlparse(request.source_url).path or "/"
                if any(
                    scope == "website"
                    or (scope == "page" and (urlparse(source_url or "").path or "/") == current_path)
                    for source_url, scope in rejected_evidence
                ):
                    website_mapping_found = True
                    status = "rejected"
                    confidence = 1.0
                    explanation = (
                        "This source-stat label was previously rejected for the "
                        "same organization, provider, extraction mode, table layout, "
                        "player/team scope, and stat group."
                    )
            if source_domain and not website_mapping_found:
                cursor.execute(
                    """
                    SELECT kc.id, kc.knowledge_key, kc.display_name,
                           kc.category, w.context
                    FROM website_field_mappings w
                    JOIN knowledge_concepts kc ON kc.id = w.concept_id
                    WHERE w.source_domain = %s
                      AND w.normalized_label = %s
                      AND w.context = %s
                      AND (w.source_path = %s OR w.source_path IS NULL)
                      AND (w.organization_id = %s OR w.organization_id IS NULL)
                      AND w.status = 'active'
                      AND kc.status = 'active'
                    ORDER BY
                        CASE WHEN w.source_path = %s THEN 0 ELSE 1 END,
                        CASE WHEN w.organization_id = %s THEN 0 ELSE 1 END
                    LIMIT 1
                    """,
                    (
                        source_domain, normalized, context or "college_roster",
                        urlparse(request.source_url).path if request.source_url else "",
                        request.organization_id,
                        urlparse(request.source_url).path if request.source_url else "",
                        request.organization_id,
                    ),
                )
                website_match = cursor.fetchone()
                if website_match:
                    website_mapping_found = True
                    supported, score, reason = _contextual_match_evidence(
                        website_match[1], label, context,
                        request.nearby_headers, request.sample_values,
                        request.structural_context,
                    )
                    if supported is True:
                        selected = website_match
                        confidence = score
                        status = "recognized"
                        explanation = (
                            "Applied the approved website-specific mapping. "
                            + reason
                        )
                    else:
                        status = "ambiguous"
                        explanation = (
                            "A website-specific mapping exists but the current "
                            "value/context does not validate it. Global mappings "
                            "were not used as a fallback. " + reason
                        )

            if not website_mapping_found:
                cursor.execute(
                    """
                    SELECT DISTINCT
                        kc.id,
                        kc.knowledge_key,
                        kc.display_name,
                        kc.category,
                        ka.context
                    FROM knowledge_aliases ka
                    JOIN knowledge_concepts kc ON kc.id = ka.concept_id
                    WHERE ka.normalized_alias = %s
                      AND ka.status = 'active'
                      AND kc.status = 'active'
                      AND (%s IS DISTINCT FROM 'college_football_pbp' OR ka.context = %s)
                      AND (
                          ka.context = %s
                          OR (
                              ka.context IS NULL
                              AND (
                                  %s::text IS NULL
                                  OR NOT EXISTS (
                                      SELECT 1
                                      FROM knowledge_aliases scoped_alias
                                      WHERE scoped_alias.normalized_alias = ka.normalized_alias
                                        AND scoped_alias.context = %s
                                        AND scoped_alias.status = 'active'
                                        AND NOT EXISTS (
                                            SELECT 1
                                            FROM knowledge_decisions scoped_rejection
                                            JOIN knowledge_observations scoped_observation
                                              ON scoped_observation.id = scoped_rejection.observation_id
                                            WHERE scoped_rejection.decision_type = 'mapping_rejected'
                                              AND scoped_observation.normalized_label = scoped_alias.normalized_alias
                                              AND COALESCE(scoped_observation.context, '') = COALESCE(%s, '')
                                              AND scoped_rejection.selected_concept_id = scoped_alias.concept_id
                                        )
                                  )
                              )
                          )
                      )
                      AND NOT EXISTS (
                          SELECT 1
                          FROM knowledge_decisions kd
                          JOIN knowledge_observations rejected_observation
                            ON rejected_observation.id = kd.observation_id
                          WHERE kd.decision_type = 'mapping_rejected'
                            AND rejected_observation.normalized_label = ka.normalized_alias
                            AND COALESCE(rejected_observation.context, '') = COALESCE(%s, '')
                            AND kd.selected_concept_id = kc.id
                      )
                    ORDER BY kc.display_name
                    """,
                    (normalized, context, context, context, context, context, context, context),
                )
                matches = cursor.fetchall()
                evaluated = []
    
                for match in matches:
                    supported, score, reason = _contextual_match_evidence(
                        match[1],
                        label,
                        context,
                        request.nearby_headers,
                        request.sample_values,
                        request.structural_context,
                    )
                    evaluated.append((match, supported, score, reason))
    
                supported_matches = [
                    item for item in evaluated if item[1] is True
                ]
    
                if len(supported_matches) == 1:
                    selected, _, confidence, explanation = supported_matches[0]
                    status = "recognized"
                elif len(supported_matches) > 1:
                    status = "ambiguous"
                    alternatives = [
                        f"{item[0][2]} ({item[0][1]})"
                        for item in supported_matches
                    ]
                    explanation = (
                        "More than one concept is supported by the supplied "
                        "context. No mapping was selected automatically."
                    )
                elif evaluated:
                    status = "ambiguous"
                    alternatives = [
                        f"{item[0][2]} ({item[0][1]})"
                        for item in evaluated
                    ]
                    explanation = "; ".join(
                        dict.fromkeys(item[3] for item in evaluated)
                    )
    
            if request.batch_id is not None:
                candidate_id = None
                cursor.execute(
                    """
                    SELECT id
                    FROM knowledge_candidates
                    WHERE normalized_alias = %s
                      AND context = %s
                      AND candidate_type = 'alias'
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (normalized, context),
                )
                candidate_row = cursor.fetchone()
                if candidate_row:
                    candidate_id = candidate_row[0]

                observation_status = (
                    "auto_applied" if status == "recognized"
                    else "needs_review" if status == "ambiguous"
                    else "unmapped"
                )
                cursor.execute(
                    """
                    INSERT INTO knowledge_observations (
                        candidate_id, batch_id, source_label, normalized_label,
                        context, source_url, source_domain, extraction_method,
                        page_section, element_tag, element_classes,
                        nearby_headers, sample_values, surrounding_record,
                        structural_context,
                        proposed_concept_id, proposed_knowledge_key,
                        interpretation_status
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, 'roster_extractor',
                        %s, %s, %s,
                        %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb,
                        %s, %s, %s
                    )
                    RETURNING id
                    """,
                    (
                        candidate_id,
                        request.batch_id,
                        label,
                        normalized,
                        context,
                        request.source_url,
                        source_domain,
                        request.page_section,
                        request.element_tag,
                        request.element_classes,
                        json.dumps(request.nearby_headers),
                        json.dumps(request.sample_values),
                        json.dumps(request.surrounding_record),
                        json.dumps(request.structural_context),
                        selected[0] if selected else None,
                        selected[1] if selected else None,
                        observation_status,
                    ),
                )
                observation_id = cursor.fetchone()[0]

                if selected:
                    cursor.execute(
                        """
                        INSERT INTO knowledge_evidence (
                            observation_id, evidence_type,
                            evidence_text, evidence_data
                        )
                        VALUES (%s, 'contextual_interpretation', %s, %s::jsonb)
                        """,
                        (
                            observation_id,
                            explanation,
                            json.dumps({
                                "context": context,
                                "confidence": confidence,
                                "nearby_headers": request.nearby_headers,
                                "sample_values": request.sample_values,
                                "surrounding_record": request.surrounding_record,
                                "page_section": request.page_section,
                                "element_tag": request.element_tag,
                                "element_classes": request.element_classes,
                                "structural_context": request.structural_context,
                            }),
                        ),
                    )

    if selected:
        return FieldInterpretationResponse(
            source_label=label,
            canonical_field=selected[1],
            status="recognized",
            confidence=confidence,
            source="contextual_database_registry",
            knowledge_version=KNOWLEDGE_VERSION,
            explanation=explanation,
        )

    return FieldInterpretationResponse(
        source_label=label,
        status=status,
        confidence=0.0,
        source="contextual_database_registry",
        knowledge_version=KNOWLEDGE_VERSION,
        alternatives=alternatives,
        explanation=explanation,
    )


# CANDIDATE SUBMISSION
# ============================================================

def looks_like_person_name_label(label: str) -> bool:
    """
    Keep likely player/staff names out of the shared terminology registry
    when malformed extraction submits a value as a field label.
    """
    tokens = re.findall(
        r"[A-Za-z]+(?:['-][A-Za-z]+)*",
        str(label or "").strip(),
    )

    if len(tokens) not in (2, 3):
        return False

    header_vocabulary = {
        "player", "athlete", "name", "position", "pos", "height", "ht",
        "weight", "wt", "class", "year", "hometown", "home", "city",
        "state", "school", "previous", "prev", "experience", "jersey",
        "number", "no", "major", "academic", "classification",
        "eligibility", "redshirt", "transfer", "status", "high",
        "college", "social", "media", "instagram", "twitter", "facebook",
        "email", "phone", "awards", "honors", "bio", "conference",
        "recruiting", "nil", "valuation", "gpa", "ncaa", "all", "american", "first", "second", "third", "team", "big", "ten", "twelve", "power", "five", "red", "zone", "bowl", "division", "championship",
    }

    if any(token.casefold() in header_vocabulary for token in tokens):
        return False

    # Capitalization alone is not enough: legitimate custom headers such as
    # "Athletic Training" are also title-cased. Require a common given-name
    # signal before treating a short label as a likely person's name.
    common_given_names = {
        "aaron", "adam", "adrian", "aiden", "alex", "alexander", "andrew",
        "anthony", "ashley", "austin", "benjamin", "blake", "brandon",
        "brian", "caleb", "cameron", "carlos", "charles", "christian",
        "christopher", "daniel", "david", "devin", "dominick", "dylan",
        "elijah", "ethan", "evan", "gabriel", "gavin", "george", "isaiah",
        "jack", "jackson", "jacob", "james", "jason", "jayden", "jeremiah",
        "john", "jonathan", "jordan", "joseph", "joshua", "julian", "justin",
        "kevin", "landon", "leo", "liam", "logan", "lucas", "luke", "marcus",
        "mason", "matthew", "michael", "miles", "nathan", "noah", "oliver",
        "owen", "parker", "patrick", "paul", "peter", "robert", "ryan",
        "samuel", "sean", "sebastian", "thomas", "tyler", "william", "xavier",
        "zachary", "amanda", "anna", "ashley", "brittany", "catherine",
        "elizabeth", "emily", "jennifer", "jessica", "lauren", "maria",
        "michelle", "nicole", "sarah", "stephanie",
    }
    if tokens[0].casefold() not in common_given_names:
        return False

    title_case = all(
        token[0].isupper() and token[1:].islower()
        for token in tokens
    )
    upper_case = all(token.isupper() for token in tokens)

    return title_case or upper_case


@app.post("/v1/candidates/submit")
def submit_candidate(
    request: CandidateSubmissionRequest,
):
    label = str(request.source_label or "").strip()

    if not label:
        raise HTTPException(
            status_code=422,
            detail="The source label cannot be empty.",
        )

    if looks_like_person_name_label(label):
        return {
            "result": "ignored",
            "reason": "source_label_looks_like_person_name",
            "source_label": label,
            "explanation": (
                "The submitted label resembles an individual person's "
                "name, so it was not added to shared terminology."
            ),
        }

    normalized = normalize_label(label)
    candidate_context = (
        normalize_label(request.context).replace(" ", "_")
    )

    source_domain = normalize_source_domain(
        request.source_domain
    )

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:

            # Find or create the terminology candidate.
            cursor.execute(
                """
                INSERT INTO knowledge_candidates (
                    candidate_type,
                    proposed_alias,
                    normalized_alias,
                    context
                )
                VALUES (
                    'alias',
                    %s,
                    %s,
                    %s
                )
                ON CONFLICT (
                    normalized_alias,
                    (COALESCE(context, ''))
                )
                DO UPDATE SET
                    updated_at = NOW()
                RETURNING id, status
                """,
                (label, normalized, candidate_context),
            )

            candidate_id, candidate_status = (
                cursor.fetchone()
            )

            # Record evidence for this extraction batch.
            # Repeated submissions in the same batch do not
            # artificially increase the occurrence count.
            cursor.execute(
                """
                INSERT INTO knowledge_candidate_evidence (
                    candidate_id,
                    batch_id,
                    source_domain,
                    occurrence_count
                )
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (candidate_id, batch_id)
                DO UPDATE SET
                    occurrence_count = GREATEST(
                        knowledge_candidate_evidence.occurrence_count,
                        EXCLUDED.occurrence_count
                    ),
                    source_domain = COALESCE(
                        knowledge_candidate_evidence.source_domain,
                        EXCLUDED.source_domain
                    )
                RETURNING id
                """,
                (
                    candidate_id,
                    request.batch_id,
                    source_domain,
                    request.occurrence_count,
                ),
            )

            evidence_id = cursor.fetchone()[0]

            # Interpretations are recorded before the batch's unknown
            # candidates are submitted. Link those observations now so a
            # reviewer sees the actual source context for each proposal.
            cursor.execute(
                """
                UPDATE knowledge_observations
                SET candidate_id = %s
                WHERE batch_id = %s
                  AND normalized_label = %s
                  AND context = %s
                  AND candidate_id IS NULL
                """,
                (
                    candidate_id,
                    request.batch_id,
                    normalized,
                    candidate_context,
                ),
            )

    return {
        "result": "recorded",
        "candidate_id": candidate_id,
        "evidence_id": evidence_id,
        "candidate_status": candidate_status,
        "source_label": label,
        "knowledge_version": KNOWLEDGE_VERSION,
        "explanation": (
            "Terminology and extraction evidence recorded. "
            "No trusted knowledge was changed."
        ),
    }


# ============================================================
# CANDIDATE REVIEW
# ============================================================

@app.get("/v1/candidates/pending")
def get_pending_candidates(
    limit: int = Query(default=100, ge=1, le=500),
    status: Literal["pending_review", "rejected", "all"] = Query(default="pending_review"),
):
    """
    Retrieve all unreviewed terminology and concept candidates.
    """

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:

            cursor.execute(
                """
                SELECT
                    c.id,
                    c.proposed_alias,
                    c.normalized_alias,
                    c.context,
                    c.candidate_type,
                    c.proposed_knowledge_key,
                    c.proposed_display_name,
                    c.proposed_category,
                    c.proposed_description,
                    c.status,
                    c.created_at,
                    c.updated_at,

                    COALESCE(
                        (
                            SELECT jsonb_agg(
                                jsonb_build_object(
                                    'source_domain',
                                    e.source_domain,
                                    'batch_id',
                                    e.batch_id,
                                    'occurrence_count',
                                    e.occurrence_count,
                                    'created_at',
                                    e.created_at
                                )
                                ORDER BY e.created_at DESC
                            )
                            FROM knowledge_candidate_evidence e
                            WHERE e.candidate_id = c.id
                        ),
                        '[]'::jsonb
                    ) AS evidence,

                    COALESCE(
                        (
                            SELECT jsonb_agg(
                                jsonb_build_object(
                                    'observation_id', o.id,
                                    'source_label', o.source_label,
                                    'context', o.context,
                                    'source_url', o.source_url,
                                    'source_domain', o.source_domain,
                                    'page_section', o.page_section,
                                    'element_tag', o.element_tag,
                                    'element_classes', o.element_classes,
                                    'nearby_headers', o.nearby_headers,
                                    'sample_values', o.sample_values,
                                    'surrounding_record', o.surrounding_record,
                                    'structural_context', o.structural_context,
                                    'proposed_knowledge_key', o.proposed_knowledge_key,
                                    'interpretation_status', o.interpretation_status,
                                    'observed_at', o.observed_at
                                )
                                ORDER BY o.observed_at DESC
                            )
                            FROM knowledge_observations o
                            WHERE o.candidate_id = c.id
                        ),
                        '[]'::jsonb
                    ) AS observations

                FROM knowledge_candidates c

                WHERE (%s = 'all' OR c.status = %s)

                ORDER BY c.created_at ASC, c.id ASC

                LIMIT %s
                """,
                (status, status, limit),
            )

            rows = cursor.fetchall()

    candidates = []

    for row in rows:
        candidates.append({
            "candidate_id": row[0],
            "proposed_alias": row[1],
            "normalized_alias": row[2],
            "context": row[3],
            "candidate_type": row[4],
            "proposed_knowledge_key": row[5],
            "proposed_display_name": row[6],
            "proposed_category": row[7],
            "proposed_description": row[8],
            "status": row[9],
            "created_at": row[10],
            "updated_at": row[11],
            "evidence": row[12],
            "observations": row[13],
        })

    return {
        "result": "success",
        "count": len(candidates),
        "candidates": candidates,
    }


@app.get("/v1/concepts")
def get_active_concepts():
    """
    Retrieve existing trusted concepts available for mapping.
    """

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:

            cursor.execute(
                """
                SELECT
                    id,
                    knowledge_key,
                    display_name,
                    category,
                    description

                FROM knowledge_concepts

                WHERE status = 'active'

                ORDER BY category, display_name
                """
            )

            rows = cursor.fetchall()

    return {
        "result": "success",
        "count": len(rows),
        "concepts": [
            {
                "id": row[0],
                "knowledge_key": row[1],
                "display_name": row[2],
                "category": row[3],
                "description": row[4],
            }
            for row in rows
        ],
    }


@app.post("/v1/candidates/propose-concept")
def propose_concept(request: ConceptProposalRequest):
    """Submit a proposed global concept for human review; do not trust it yet."""
    import re

    key = request.knowledge_key.strip().casefold()
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,99}", key):
        raise HTTPException(
            status_code=422,
            detail="knowledge_key must be a lowercase snake_case identifier.",
        )

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id
                FROM knowledge_concepts
                WHERE knowledge_key = %s
                """,
                (key,),
            )
            if cursor.fetchone():
                raise HTTPException(
                    status_code=409,
                    detail="That concept already exists. Submit an alias mapping instead.",
                )

            cursor.execute(
                """
                SELECT id, status
                FROM knowledge_candidates
                WHERE candidate_type = 'concept'
                  AND proposed_knowledge_key = %s
                ORDER BY id DESC
                LIMIT 1
                FOR UPDATE
                """,
                (key,),
            )
            existing = cursor.fetchone()
            if existing and existing[1] == "pending_review":
                return {
                    "result": "already_pending",
                    "candidate_id": existing[0],
                    "knowledge_key": key,
                }

            cursor.execute(
                """
                INSERT INTO knowledge_candidates (
                    candidate_type,
                    proposed_knowledge_key,
                    proposed_display_name,
                    proposed_category,
                    proposed_description,
                    status
                )
                VALUES ('concept', %s, %s, %s, %s, 'pending_review')
                RETURNING id
                """,
                (
                    key,
                    request.display_name.strip(),
                    request.category.strip(),
                    request.description,
                ),
            )
            candidate_id = cursor.fetchone()[0]

    return {
        "result": "submitted_for_review",
        "candidate_id": candidate_id,
        "knowledge_key": key,
        "explanation": (
            "The proposed concept is pending human approval and is not "
            "available for automatic interpretation yet."
        ),
    }


@app.post("/v1/concepts/approve-candidate")
def approve_concept_candidate(request: ConceptCandidateApprovalRequest):
    """Create a trusted global concept only after explicit human approval."""
    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    id,
                    proposed_knowledge_key,
                    proposed_display_name,
                    proposed_category,
                    proposed_description,
                    candidate_type,
                    status
                FROM knowledge_candidates
                WHERE id = %s
                FOR UPDATE
                """,
                (request.candidate_id,),
            )
            candidate = cursor.fetchone()
            if candidate is None:
                raise HTTPException(status_code=404, detail="Candidate not found.")

            (
                candidate_id, key, display_name, category,
                description, candidate_type, candidate_status,
            ) = candidate

            if candidate_type != "concept":
                raise HTTPException(
                    status_code=400,
                    detail="This candidate proposes an alias, not a new concept.",
                )
            if candidate_status != "pending_review":
                raise HTTPException(
                    status_code=409,
                    detail=f"Candidate is already {candidate_status}.",
                )

            cursor.execute(
                """
                INSERT INTO knowledge_concepts (
                    knowledge_key, display_name, category, description
                )
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (key, display_name, category, description),
            )
            concept_id = cursor.fetchone()[0]

            cursor.execute(
                """
                UPDATE knowledge_candidates
                SET status = 'approved', updated_at = NOW()
                WHERE id = %s
                """,
                (candidate_id,),
            )
            cursor.execute(
                """
                INSERT INTO knowledge_decisions (
                    candidate_id, decision_type, selected_concept_id,
                    actor_type, evidence_snapshot
                )
                VALUES (%s, 'concept_approved', %s, 'human', %s::jsonb)
                """,
                (
                    candidate_id,
                    concept_id,
                    __import__("json").dumps({
                        "knowledge_key": key,
                        "display_name": display_name,
                        "category": category,
                    }),
                ),
            )

    return {
        "result": "concept_approved",
        "candidate_id": candidate_id,
        "concept_id": concept_id,
        "knowledge_key": key,
        "display_name": display_name,
    }


class MappingRejectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observation_id: int = Field(gt=0)
    selected_concept_id: int = Field(gt=0)
    reason: Optional[str] = Field(default=None, max_length=1000)


class MappingCorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observation_id: int = Field(gt=0)
    selected_concept_id: int = Field(gt=0)
    reason: Optional[str] = Field(default=None, max_length=1000)


@app.post("/v1/mappings/correct")
def correct_mapping(request: MappingCorrectionRequest):
    """Apply a human-corrected alias in the observation's semantic context."""
    import json

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, source_label, normalized_label, context, candidate_id, source_domain
                FROM knowledge_observations
                WHERE id = %s
                FOR UPDATE
                """,
                (request.observation_id,),
            )
            observation = cursor.fetchone()
            if observation is None:
                raise HTTPException(status_code=404, detail="Observation not found.")

            cursor.execute(
                """
                SELECT id, knowledge_key, display_name
                FROM knowledge_concepts
                WHERE id = %s AND status = 'active'
                """,
                (request.selected_concept_id,),
            )
            concept = cursor.fetchone()
            if concept is None:
                raise HTTPException(status_code=404, detail="Active concept not found.")

            observation_id, source_label, normalized_label, context, candidate_id, source_domain = observation
            if context == PBP_INTELLIGENCE_CONTEXT and concept[1] not in PBP_INTELLIGENCE_FIELDS:
                raise HTTPException(
                    status_code=422,
                    detail="College Football PBP corrections must target a canonical PBP field.",
                )
            if context == PBP_INTELLIGENCE_CONTEXT and source_domain:
                cursor.execute(
                    """
                    SELECT COUNT(DISTINCT source_domain)
                    FROM knowledge_observations
                    WHERE normalized_label = %s AND context = %s
                      AND source_domain IS NOT NULL
                    """,
                    (normalized_label, context),
                )
                if cursor.fetchone()[0] < 2:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            "This PBP label has evidence from only one provider. "
                            "Save it as a website-scoped mapping instead of a global alias."
                        ),
                    )

            cursor.execute(
                """
                SELECT id, concept_id
                FROM knowledge_aliases
                WHERE normalized_alias = %s
                  AND context IS NOT DISTINCT FROM %s
                FOR UPDATE
                """,
                (normalized_label, context),
            )
            scoped_aliases = cursor.fetchall()

            conflicting = [
                row for row in scoped_aliases
                if row[1] != request.selected_concept_id
            ]
            if conflicting:
                cursor.execute(
                    """
                    UPDATE knowledge_aliases
                    SET status = 'inactive'
                    WHERE id = ANY(%s)
                    """,
                    ([row[0] for row in conflicting],),
                )

            matching = next(
                (
                    row for row in scoped_aliases
                    if row[1] == request.selected_concept_id
                ),
                None,
            )
            if matching:
                cursor.execute(
                    """
                    UPDATE knowledge_aliases
                    SET status = 'active'
                    WHERE id = %s
                    RETURNING id
                    """,
                    (matching[0],),
                )
                alias_id = cursor.fetchone()[0]
                action = "reactivated"
            else:
                cursor.execute(
                    """
                    INSERT INTO knowledge_aliases (
                        concept_id, alias, normalized_alias, context, status
                    )
                    VALUES (%s, %s, %s, %s, 'active')
                    RETURNING id
                    """,
                    (
                        request.selected_concept_id,
                        source_label,
                        normalized_label,
                        context,
                    ),
                )
                alias_id = cursor.fetchone()[0]
                action = "created"

            cursor.execute(
                """
                UPDATE knowledge_observations
                SET
                    proposed_concept_id = %s,
                    proposed_knowledge_key = %s,
                    interpretation_status = 'manually_mapped'
                WHERE id = %s
                """,
                (concept[0], concept[1], observation_id),
            )
            cursor.execute(
                """
                INSERT INTO knowledge_decisions (
                    observation_id, decision_type, selected_concept_id,
                    actor_type, reason, evidence_snapshot
                )
                VALUES (%s, 'mapping_corrected', %s, 'human', %s, %s::jsonb)
                """,
                (
                    observation_id,
                    concept[0],
                    request.reason,
                    json.dumps({
                        "normalized_label": normalized_label,
                        "context": context,
                        "source_label": source_label,
                        "previous_scoped_aliases": [
                            {"alias_id": row[0], "concept_id": row[1]}
                            for row in scoped_aliases
                        ],
                    }),
                ),
            )

            # A corrected observation resolves its linked alias candidate
            # in the same transaction. The candidate is already scoped to
            # this semantic context, so this does not create global knowledge.
            if candidate_id is not None:
                cursor.execute(
                    """
                    UPDATE knowledge_candidates
                    SET status = 'approved', updated_at = NOW()
                    WHERE id = %s
                      AND candidate_type = 'alias'
                      AND status = 'pending_review'
                    RETURNING id
                    """,
                    (candidate_id,),
                )
                resolved_candidate = cursor.fetchone()
                if resolved_candidate:
                    cursor.execute(
                        """
                        INSERT INTO knowledge_decisions (
                            candidate_id, decision_type, selected_concept_id,
                            actor_type, reason, evidence_snapshot
                        )
                        VALUES (%s, 'alias_approved', %s, 'human', %s, %s::jsonb)
                        """,
                        (
                            candidate_id,
                            concept[0],
                            request.reason,
                            json.dumps({
                                "source": "mapping_correction",
                                "observation_id": observation_id,
                                "normalized_label": normalized_label,
                                "context": context,
                                "knowledge_key": concept[1],
                            }),
                        ),
                    )

    return {
        "result": "mapping_corrected",
        "observation_id": observation_id,
        "alias_id": alias_id,
        "knowledge_key": concept[1],
        "concept_name": concept[2],
        "context": context,
        "alias_action": action,
    }


@app.post("/v1/mappings/reject")
def reject_mapping(request: MappingRejectionRequest):
    """Reject one label-to-concept relationship in one semantic context."""
    import json

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, normalized_label, context
                FROM knowledge_observations
                WHERE id = %s
                FOR UPDATE
                """,
                (request.observation_id,),
            )
            observation = cursor.fetchone()
            if observation is None:
                raise HTTPException(status_code=404, detail="Observation not found.")

            cursor.execute(
                """
                SELECT id
                FROM knowledge_concepts
                WHERE id = %s AND status = 'active'
                """,
                (request.selected_concept_id,),
            )
            if cursor.fetchone() is None:
                raise HTTPException(status_code=404, detail="Active concept not found.")

            cursor.execute(
                """
                INSERT INTO knowledge_decisions (
                    observation_id, decision_type, selected_concept_id,
                    actor_type, reason, evidence_snapshot
                )
                VALUES (%s, 'mapping_rejected', %s, 'human', %s, %s::jsonb)
                """,
                (
                    request.observation_id,
                    request.selected_concept_id,
                    request.reason,
                    json.dumps({
                        "normalized_label": observation[1],
                        "context": observation[2],
                    }),
                ),
            )
            cursor.execute(
                """
                UPDATE knowledge_observations
                SET interpretation_status = 'needs_review'
                WHERE id = %s
                """,
                (request.observation_id,),
            )

    return {
        "result": "mapping_rejected",
        "observation_id": request.observation_id,
        "selected_concept_id": request.selected_concept_id,
        "context": observation[2],
        "explanation": (
            "Only this label-to-concept relationship in this semantic "
            "context was rejected. Other concepts and contexts remain eligible."
        ),
    }


# ============================================================
# CANDIDATE APPROVAL
# ============================================================

@app.post("/v1/candidates/approve")
def approve_candidate(
    request: CandidateApprovalRequest,
):
    """
    Approve an alias candidate and connect it to an existing
    active knowledge concept.

    The candidate and alias changes occur in one transaction.
    """

    knowledge_key = request.knowledge_key.strip()

    if not knowledge_key:
        raise HTTPException(
            status_code=422,
            detail="A knowledge key is required.",
        )

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:

            # Lock the candidate so simultaneous reviews cannot
            # approve or reject it at the same time.
            cursor.execute(
                """
                SELECT
                    id,
                    proposed_alias,
                    normalized_alias,
                    context,
                    candidate_type,
                    status

                FROM knowledge_candidates

                WHERE id = %s

                FOR UPDATE
                """,
                (request.candidate_id,),
            )

            candidate = cursor.fetchone()

            if candidate is None:
                raise HTTPException(
                    status_code=404,
                    detail="Candidate not found.",
                )

            (
                candidate_id,
                proposed_alias,
                normalized_alias,
                candidate_context,
                candidate_type,
                candidate_status,
            ) = candidate

            if candidate_status != "pending_review":
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This candidate has already been reviewed. "
                        f"Current status: {candidate_status}."
                    ),
                )

            if candidate_type != "alias":
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "This endpoint only supports alias candidates."
                    ),
                )

            # Verify that the selected concept exists and is active.
            cursor.execute(
                """
                SELECT id, knowledge_key, display_name

                FROM knowledge_concepts

                WHERE knowledge_key = %s
                  AND status = 'active'

                FOR SHARE
                """,
                (knowledge_key,),
            )

            concept = cursor.fetchone()

            if concept is None:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        "The selected active knowledge concept "
                        "does not exist."
                    ),
                )

            concept_id, concept_key, concept_name = concept
            if candidate_context == PBP_INTELLIGENCE_CONTEXT and concept_key not in PBP_INTELLIGENCE_FIELDS:
                raise HTTPException(
                    status_code=422,
                    detail="College Football PBP aliases can only map to canonical PBP fields.",
                )
            if candidate_context == PBP_INTELLIGENCE_CONTEXT:
                cursor.execute(
                    """
                    SELECT COUNT(DISTINCT source_domain)
                    FROM knowledge_candidate_evidence
                    WHERE candidate_id = %s AND source_domain IS NOT NULL
                    """,
                    (candidate_id,),
                )
                if cursor.fetchone()[0] == 1:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            "This PBP label has evidence from only one provider. "
                            "Save it as a website-scoped mapping instead of a global alias."
                        ),
                    )

            # Serialize approvals for the same normalized alias
            # and context. This protects against duplicate inserts
            # even though the aliases table has no unique index.
            lock_context = candidate_context or ""

            cursor.execute(
                """
                SELECT pg_advisory_xact_lock(
                    hashtext(%s),
                    hashtext(%s)
                )
                """,
                (normalized_alias, lock_context),
            )

            # Check both global aliases and aliases applicable
            # to this candidate's specific context.
            cursor.execute(
                """
                SELECT
                    id,
                    concept_id,
                    context,
                    status

                FROM knowledge_aliases

                WHERE normalized_alias = %s
                  AND (
                      context IS NULL
                      OR context = %s
                  )

                ORDER BY
                    CASE
                        WHEN context = %s THEN 0
                        ELSE 1
                    END,
                    id

                FOR UPDATE
                """,
                (
                    normalized_alias,
                    candidate_context,
                    candidate_context,
                ),
            )

            existing_aliases = cursor.fetchall()

            # Never silently redirect an existing alias to another
            # concept. A human must resolve that conflict.
            conflicting_aliases = [
                alias
                for alias in existing_aliases
                if alias[1] != concept_id
            ]

            if conflicting_aliases:
                conflict_details = [
                    {
                        "alias_id": alias[0],
                        "existing_concept_id": alias[1],
                        "context": alias[2],
                        "status": alias[3],
                    }
                    for alias in conflicting_aliases
                ]

                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": (
                            "This alias already points to another "
                            "concept in an applicable context. "
                            "No knowledge was changed."
                        ),
                        "conflicts": conflict_details,
                    },
                )

            alias_id = None
            alias_action = "already_registered"

            if existing_aliases:
                # An alias for the same concept already exists.
                # Reactivate it if it was previously inactive or
                # historical.
                existing_alias = existing_aliases[0]

                alias_id = existing_alias[0]

                if existing_alias[3] != "active":
                    cursor.execute(
                        """
                        UPDATE knowledge_aliases

                        SET status = 'active'

                        WHERE id = %s

                        RETURNING id
                        """,
                        (alias_id,),
                    )

                    alias_id = cursor.fetchone()[0]
                    alias_action = "reactivated"

            else:
                # No applicable alias exists. Create the trusted
                # mapping only after explicit approval.
                cursor.execute(
                    """
                    INSERT INTO knowledge_aliases (
                        concept_id,
                        alias,
                        normalized_alias,
                        context,
                        status
                    )

                    VALUES (%s, %s, %s, %s, 'active')

                    RETURNING id
                    """,
                    (
                        concept_id,
                        proposed_alias,
                        normalized_alias,
                        candidate_context,
                    ),
                )

                alias_id = cursor.fetchone()[0]
                alias_action = "created"

            # Mark the candidate approved only after the alias
            # operation has succeeded.
            cursor.execute(
                """
                UPDATE knowledge_candidates

                SET
                    status = 'approved',
                    updated_at = NOW()

                WHERE id = %s

                RETURNING id
                """,
                (candidate_id,),
            )

            cursor.fetchone()

            cursor.execute(
                """
                INSERT INTO knowledge_decisions (
                    candidate_id,
                    decision_type,
                    selected_concept_id,
                    actor_type,
                    reason,
                    evidence_snapshot
                )
                VALUES (%s, 'alias_approved', %s, 'human', %s, %s::jsonb)
                """,
                (
                    candidate_id,
                    concept_id,
                    request.reason,
                    __import__("json").dumps({
                        "alias": proposed_alias,
                        "normalized_alias": normalized_alias,
                        "context": candidate_context,
                        "knowledge_key": concept_key,
                    }),
                ),
            )

    return {
        "result": "approved",
        "candidate_id": candidate_id,
        "alias_id": alias_id,
        "alias": proposed_alias,
        "knowledge_key": concept_key,
        "concept_name": concept_name,
        "context": candidate_context,
        "alias_action": alias_action,
        "explanation": (
            "The candidate was approved and is now connected "
            "to the selected active knowledge concept."
        ),
    }


# ============================================================
# CANDIDATE REJECTION
# ============================================================

@app.post("/v1/candidates/reject")
def reject_candidate(
    request: CandidateRejectionRequest,
):
    """
    Reject a pending candidate without changing trusted knowledge.
    """

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:

            cursor.execute(
                """
                UPDATE knowledge_candidates

                SET
                    status = 'rejected',
                    updated_at = NOW()

                WHERE id = %s
                  AND status = 'pending_review'

                RETURNING id, proposed_alias
                """,
                (request.candidate_id,),
            )

            rejected = cursor.fetchone()

            if rejected is not None:
                cursor.execute(
                    """
                    INSERT INTO knowledge_decisions (
                        candidate_id,
                        decision_type,
                        actor_type,
                        reason,
                        evidence_snapshot
                    )
                    VALUES (%s, 'candidate_rejected', 'human', %s, %s::jsonb)
                    """,
                    (
                        rejected[0],
                        request.reason,
                        __import__("json").dumps({
                            "proposed_alias": rejected[1],
                        }),
                    ),
                )

            if rejected is None:
                cursor.execute(
                    """
                    SELECT status

                    FROM knowledge_candidates

                    WHERE id = %s
                    """,
                    (request.candidate_id,),
                )

                existing = cursor.fetchone()

                if existing is None:
                    raise HTTPException(
                        status_code=404,
                        detail="Candidate not found.",
                    )

                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Only pending candidates can be rejected. "
                        f"Current status: {existing[0]}."
                    ),
                )

    return {
        "result": "rejected",
        "candidate_id": rejected[0],
        "proposed_alias": rejected[1],
        "explanation": (
            "The candidate was rejected. No trusted alias "
            "or concept was changed."
        ),
    }
# ============================================================
# WEBSITE-SCOPED MAPPINGS AND IMPORT EVIDENCE
# ============================================================

@app.post("/v1/imports/evidence")
def submit_roster_import_evidence(request: RosterImportEvidenceRequest):
    source_url = str(request.source_url or "").strip() or None
    source_domain = (
        normalize_source_domain(urlparse(source_url).hostname)
        if source_url and urlparse(source_url).hostname
        else None
    )
    inserted_ids = []
    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            for event in request.events:
                label = str(event.get("source_label") or "").strip()
                if not label:
                    continue
                event_url = str(event.get("source_url") or source_url or "").strip() or None
                event_domain = event.get("source_domain") or (
                    urlparse(event_url).hostname if event_url else source_domain
                )
                event_domain = normalize_source_domain(event_domain) if event_domain else None
                status = str(event.get("status") or "unresolved").strip().casefold()
                if status not in {"accepted", "rejected", "unresolved", "ignored"}:
                    status = "unresolved"
                cursor.execute(
                    """
                    INSERT INTO roster_import_events (
                        batch_id, source_domain, source_url, record_type, context,
                        source_label, source_value, stage, status, reason,
                        proposed_field, interpretation_status,
                        interpretation_source, interpretation_explanation,
                        evidence
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb
                    )
                    RETURNING id
                    """,
                    (
                        request.batch_id, event_domain, event_url,
                        str(event.get("record_type") or "player")[:30],
                        str(event.get("context") or "college_roster")[:100],
                        label[:150], str(event.get("source_value") or ""),
                        str(event.get("stage") or "unknown")[:80], status,
                        str(event.get("reason") or ""),
                        str(event.get("proposed_field") or "")[:100] or None,
                        str(event.get("interpretation_status") or "")[:30] or None,
                        str(event.get("interpretation_source") or "")[:80] or None,
                        str(event.get("interpretation_explanation") or ""),
                        __import__("json").dumps(event),
                    ),
                )
                inserted_ids.append(cursor.fetchone()[0])
    return {
        "result": "recorded",
        "batch_id": str(request.batch_id),
        "count": len(inserted_ids),
        "event_ids": inserted_ids,
    }


@app.get("/v1/imports/evidence")
def get_roster_import_evidence(
    source_domain: Optional[str] = Query(default=None, max_length=255),
    status: Optional[Literal["accepted", "rejected", "unresolved", "ignored"]] = None,
    stage: Optional[str] = Query(default=None, max_length=80),
    batch_id: Optional[UUID] = None,
    search: Optional[str] = Query(default=None, max_length=150),
    limit: int = Query(default=500, ge=1, le=2000),
):
    domain = normalize_source_domain(source_domain) if source_domain else None
    conditions = []
    params = []
    if domain:
        conditions.append("source_domain = %s")
        params.append(domain)
    if status:
        conditions.append("status = %s")
        params.append(status)
    if stage:
        conditions.append("stage = %s")
        params.append(stage)
    if batch_id:
        conditions.append("batch_id = %s")
        params.append(batch_id)
    if search:
        conditions.append("(roster_import_events.source_label ILIKE %s OR roster_import_events.source_value ILIKE %s OR COALESCE(roster_import_events.reason, '') ILIKE %s)")
        params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])
    where_sql = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT roster_import_events.id, roster_import_events.batch_id,
                       roster_import_events.source_domain, roster_import_events.source_url,
                       roster_import_events.record_type, roster_import_events.context,
                       roster_import_events.source_label, roster_import_events.source_value,
                       roster_import_events.stage, roster_import_events.status,
                       roster_import_events.reason, roster_import_events.proposed_field,
                       roster_import_events.interpretation_status,
                       roster_import_events.interpretation_source,
                       roster_import_events.interpretation_explanation,
                       roster_import_events.evidence, roster_import_events.created_at,
                       latest_decision.decision_type,
                       latest_decision.selected_field,
                       latest_decision.scope,
                       latest_decision.reason
                FROM roster_import_events
                LEFT JOIN LATERAL (
                    SELECT decision_type, selected_field, scope, reason
                    FROM roster_import_decisions
                    WHERE event_id = roster_import_events.id
                    ORDER BY id DESC
                    LIMIT 1
                ) AS latest_decision ON TRUE
                {where_sql}
                ORDER BY roster_import_events.created_at DESC, roster_import_events.id DESC
                LIMIT %s
                """,
                tuple(params + [limit]),
            )
            rows = cursor.fetchall()
    keys = [
        "event_id", "batch_id", "source_domain", "source_url", "record_type", "context",
        "source_label", "source_value", "stage", "status", "reason",
        "proposed_field", "interpretation_status", "interpretation_source",
        "interpretation_explanation", "evidence", "created_at",
        "latest_decision", "decision_field", "decision_scope", "decision_reason",
    ]
    return {"count": len(rows), "events": [dict(zip(keys, row)) for row in rows]}


@app.post("/v1/imports/evidence/decisions")
def decide_roster_import_evidence(request: RosterImportDecisionRequest):
    if request.decision_type == "map" and not request.selected_field:
        raise HTTPException(status_code=422, detail="selected_field is required for map decisions.")
    stat_mapping_saved = False
    stat_mapping_deactivated = False
    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, source_domain, source_label, batch_id, source_url,
                       source_value, record_type, context, evidence
                FROM roster_import_events
                WHERE id = ANY(%s)
                """,
                (request.event_ids,),
            )
            events = cursor.fetchall()
            if len(events) != len(set(request.event_ids)):
                raise HTTPException(status_code=404, detail="One or more evidence event IDs were not found.")
            stat_context_fields = (
                request.stat_scope, request.stat_group,
                request.provider_family, request.extraction_mode,
            )
            has_stat_context = any(value is not None for value in stat_context_fields)
            if has_stat_context and (
                request.context != "college_football_pbp"
                or request.decision_type not in {"map", "reject"}
                or request.scope not in {"page", "website"}
                or not all(stat_context_fields)
                or not request.header_signature
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Contextual PBP stat mappings require a website/page-scoped map decision and complete stat/provider/layout context.",
                )

            if has_stat_context:
                if not request.organization_id or (
                    request.scope == "page" and not request.source_path
                ):
                    raise HTTPException(
                        status_code=422,
                        detail="Organization and source page are required for reusable PBP stat mappings.",
                    )
                if request.decision_type == "map" and not re.fullmatch(
                    r"[a-z][a-z0-9_]{1,99}", str(request.selected_field or "")
                ):
                    raise HTTPException(
                        status_code=422,
                        detail="selected_field must be a canonical stat code.",
                    )
                domains = {row[1] for row in events}
                labels = {normalize_label(row[2]) for row in events}
                paths = {
                    (urlparse(str(row[4] or "")).path or "/")
                    for row in events
                }
                if (
                    len(domains) != 1 or None in domains
                    or len(labels) != 1 or len(paths) != 1
                    or (
                        request.scope == "page"
                        and next(iter(paths)) != request.source_path
                    )
                ):
                    raise HTTPException(
                        status_code=422,
                        detail="Reusable PBP stat mapping evidence must come from one exact page, domain, and source label.",
                    )
                if any(
                    row[6] != "source_stat_observation"
                    or row[7] != "college_football_pbp"
                    for row in events
                ):
                    raise HTTPException(
                        status_code=422,
                        detail="Only PBP source-stat evidence can create contextual PBP stat mappings.",
                    )
                evidence_table_indices = set()
                for event in events:
                    evidence = event[8]
                    if isinstance(evidence, str):
                        try:
                            evidence = json.loads(evidence)
                        except (TypeError, ValueError):
                            evidence = {}
                    if (
                        not isinstance(evidence, dict)
                        or evidence.get("stat_scope") != request.stat_scope
                        or evidence.get("stat_group") != request.stat_group
                        or evidence.get("provider_family") != request.provider_family
                        or evidence.get("extraction_mode") != request.extraction_mode
                        or evidence.get("header_signature") != request.header_signature
                        or evidence.get("organization_id") != request.organization_id
                    ):
                        raise HTTPException(
                            status_code=422,
                            detail="The selected stat/provider/layout context does not match the submitted evidence.",
                        )
                    evidence_table_indices.add(evidence.get("source_table_index"))
                if (
                    len(evidence_table_indices) != 1
                    or None in evidence_table_indices
                    or not isinstance(next(iter(evidence_table_indices)), int)
                ):
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            "A reusable PBP stat mapping decision must refer to one "
                            "identified source table; missing or ambiguous table identity "
                            "cannot be learned as a reusable mapping."
                        ),
                    )
                mapping_source_path = (
                    request.source_path if request.scope == "page" else "*"
                )
                if request.decision_type == "map":
                    cursor.execute(
                        """
                        INSERT INTO pbp_stat_mappings (
                            organization_id, source_domain, source_path,
                            source_label, normalized_label, provider_family,
                            extraction_mode, stat_scope, stat_group, stat_code,
                            header_signature
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (
                            organization_id, source_domain, source_path,
                            normalized_label, provider_family, extraction_mode,
                            stat_scope, stat_group, header_signature
                        )
                        DO UPDATE SET source_label = EXCLUDED.source_label,
                                      stat_code = EXCLUDED.stat_code,
                                      status = 'active',
                                      updated_at = NOW()
                        """,
                        (
                            request.organization_id, next(iter(domains)),
                            mapping_source_path, events[0][2], next(iter(labels)),
                            request.provider_family, request.extraction_mode,
                            request.stat_scope, request.stat_group,
                            request.selected_field, request.header_signature,
                        ),
                    )
                    stat_mapping_saved = True
                else:
                    cursor.execute(
                        """
                        UPDATE pbp_stat_mappings
                        SET status = 'inactive', updated_at = NOW()
                        WHERE organization_id = %s
                          AND source_domain = %s
                          AND source_path = %s
                          AND normalized_label = %s
                          AND provider_family = %s
                          AND extraction_mode = %s
                          AND stat_scope = %s
                          AND stat_group = %s
                          AND header_signature = %s
                          AND status = 'active'
                        """,
                        (
                            request.organization_id, next(iter(domains)),
                            mapping_source_path, next(iter(labels)),
                            request.provider_family, request.extraction_mode,
                            request.stat_scope, request.stat_group,
                            request.header_signature,
                        ),
                    )
                    stat_mapping_deactivated = cursor.rowcount > 0
                    if request.scope == "page" and not stat_mapping_deactivated:
                        # A page-specific rejection must override an existing
                        # website-wide mapping for this page without changing
                        # the reusable mapping for other pages.
                        cursor.execute(
                            """
                            INSERT INTO pbp_stat_mappings (
                                organization_id, source_domain, source_path,
                                source_label, normalized_label, provider_family,
                                extraction_mode, stat_scope, stat_group, stat_code,
                                header_signature, status
                            )
                            SELECT organization_id, source_domain, %s,
                                   source_label, normalized_label, provider_family,
                                   extraction_mode, stat_scope, stat_group, stat_code,
                                   header_signature, 'inactive'
                            FROM pbp_stat_mappings
                            WHERE organization_id = %s
                              AND source_domain = %s
                              AND source_path = '*'
                              AND normalized_label = %s
                              AND provider_family = %s
                              AND extraction_mode = %s
                              AND stat_scope = %s
                              AND stat_group = %s
                              AND header_signature = %s
                              AND status = 'active'
                            ON CONFLICT (
                                organization_id, source_domain, source_path,
                                normalized_label, provider_family, extraction_mode,
                                stat_scope, stat_group, header_signature
                            )
                            DO UPDATE SET stat_code = EXCLUDED.stat_code,
                                          status = 'inactive',
                                          updated_at = NOW()
                            """,
                            (
                                request.source_path, request.organization_id,
                                next(iter(domains)), next(iter(labels)),
                                request.provider_family, request.extraction_mode,
                                request.stat_scope, request.stat_group,
                                request.header_signature,
                            ),
                        )
                        stat_mapping_deactivated = cursor.rowcount > 0
            elif request.scope in {"website", "page"} and request.decision_type == "map":
                domains = {row[1] for row in events}
                labels = {normalize_label(row[2]) for row in events}
                if len(domains) != 1 or None in domains or len(labels) != 1:
                    raise HTTPException(
                        status_code=422,
                        detail="Website-level bulk mapping requires one source domain and one normalized source label.",
                    )
                custom_name = (
                    request.custom_field_name
                    or (
                        request.selected_field.split(":", 1)[1]
                        if str(request.selected_field).startswith("custom_field:")
                        else None
                    )
                )
                concept_id = None
                if custom_name:
                    if not request.organization_id:
                        raise HTTPException(
                            status_code=422,
                            detail="Organization context is required to save a custom roster field mapping.",
                        )
                else:
                    cursor.execute(
                        "SELECT id FROM knowledge_concepts WHERE knowledge_key = %s AND status = 'active'",
                        (request.selected_field,),
                    )
                    concept = cursor.fetchone()
                    if not concept:
                        raise HTTPException(status_code=404, detail="The selected knowledge concept does not exist.")
                    concept_id = concept[0]
                cursor.execute(
                    """
                    INSERT INTO website_field_mappings (
                        source_domain, source_path, source_label, normalized_label,
                        context, concept_id, custom_field_name, organization_id
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (
                        source_domain, (COALESCE(source_path, '')),
                        normalized_label, context, (COALESCE(organization_id, ''))
                    )
                    DO UPDATE SET concept_id = EXCLUDED.concept_id,
                                  custom_field_name = EXCLUDED.custom_field_name,
                                  source_label = EXCLUDED.source_label,
                                  status = 'active', updated_at = NOW()
                    """,
                    (
                        next(iter(domains)),
                        (request.source_path if request.scope == "page" else None),
                        events[0][2], next(iter(labels)), request.context,
                        concept_id, custom_name, request.organization_id,
                    ),
                )
            for event_id in request.event_ids:
                cursor.execute(
                    """
                    INSERT INTO roster_import_decisions (
                        event_id, decision_type, selected_field, scope, reason
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (event_id, request.decision_type, request.selected_field, request.scope, request.reason),
                )
    return {
        "result": "recorded",
        "decision_count": len(request.event_ids),
        "stat_mapping_saved": stat_mapping_saved,
        "stat_mapping_deactivated": stat_mapping_deactivated,
    }


@app.post("/v1/website-mappings/resolve")
def resolve_website_field_mapping(request: WebsiteMappingResolveRequest):
    parsed = urlparse(request.source_url)
    if not parsed.hostname:
        raise HTTPException(status_code=422, detail="source_url must contain a valid hostname.")
    domain = normalize_source_domain(parsed.hostname)
    normalized = normalize_label(request.source_label)
    context = normalize_label(request.context).replace(" ", "_")
    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT w.knowledge_key, w.custom_field_name
                FROM (
                    SELECT m.*, kc.knowledge_key
                    FROM website_field_mappings m
                    LEFT JOIN knowledge_concepts kc ON kc.id = m.concept_id
                    WHERE m.source_domain = %s
                      AND m.normalized_label = %s
                      AND m.context = %s
                      AND (m.source_path = %s OR m.source_path IS NULL)
                      AND (m.organization_id = %s OR m.organization_id IS NULL)
                      AND m.status = 'active'
                ) AS w
                ORDER BY
                    CASE WHEN w.source_path = %s THEN 0 ELSE 1 END,
                    CASE WHEN w.organization_id = %s THEN 0 ELSE 1 END,
                    w.updated_at DESC
                LIMIT 1
                """,
                (
                    domain, normalized, context, parsed.path or "",
                    request.organization_id, parsed.path or "",
                    request.organization_id,
                ),
            )
            row = cursor.fetchone()
    if not row:
        return {"mapped": False}
    knowledge_key, custom_field_name = row
    if not knowledge_key and not custom_field_name:
        return {"mapped": False}
    return {
        "mapped": True,
        "knowledge_key": knowledge_key,
        "custom_field_name": custom_field_name,
        "source_domain": domain,
        "source_path": parsed.path or None,
    }


@app.get("/v1/website-mappings")
def get_website_field_mappings(
    source_domain: str = Query(min_length=1, max_length=255),
    context: str = Query(default="college_roster", max_length=100),
    organization_id: Optional[str] = Query(default=None, max_length=128),
):
    domain = normalize_source_domain(source_domain)
    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT w.id, w.source_domain, w.source_path, w.source_label, w.normalized_label,
                       w.context, kc.knowledge_key, COALESCE(w.custom_field_name, kc.display_name),
                       w.status, w.updated_at
                FROM website_field_mappings w
                LEFT JOIN knowledge_concepts kc ON kc.id = w.concept_id
                WHERE w.source_domain = %s
                  AND w.context = %s
                  AND (w.organization_id = %s OR w.organization_id IS NULL)
                ORDER BY w.source_label
                """,
                (domain, context, organization_id),
            )
            rows = cursor.fetchall()
    keys = [
        "mapping_id", "source_domain", "source_path", "source_label", "normalized_label",
        "context", "knowledge_key", "display_name", "status", "updated_at",
    ]
    return {"count": len(rows), "mappings": [dict(zip(keys, row)) for row in rows]}


@app.post("/v1/website-mappings")
def create_website_field_mapping(request: WebsiteFieldMappingRequest):
    domain = normalize_source_domain(request.source_domain)
    normalized = normalize_label(request.source_label)
    context = normalize_label(request.context).replace(" ", "_")
    custom_name = str(request.custom_field_name or "").strip() or None
    concept_id = None
    if context == PBP_INTELLIGENCE_CONTEXT and custom_name:
        raise HTTPException(
            status_code=422,
            detail="PBP source mappings must target a canonical play-by-play field.",
        )
    if custom_name:
        if not request.organization_id:
            raise HTTPException(
                status_code=422,
                detail="Organization context is required to save a custom roster field mapping.",
            )
    elif request.knowledge_key:
        with get_intelligence_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT id, knowledge_key FROM knowledge_concepts WHERE knowledge_key = %s AND status = 'active'",
                    (request.knowledge_key,),
                )
                concept = cursor.fetchone()
                if not concept:
                    raise HTTPException(status_code=404, detail="The selected knowledge concept does not exist.")
                if context == PBP_INTELLIGENCE_CONTEXT:
                    if concept[1] not in PBP_INTELLIGENCE_FIELDS:
                        raise HTTPException(
                            status_code=422,
                            detail="PBP website mappings must target a canonical play-by-play field.",
                        )
                concept_id = concept[0]
    else:
        raise HTTPException(
            status_code=422,
            detail="Choose either a standard destination or a custom field name.",
        )
    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO website_field_mappings (
                    source_domain, source_path, source_label, normalized_label,
                    context, concept_id, custom_field_name, organization_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (
                    source_domain, (COALESCE(source_path, '')),
                    normalized_label, context, (COALESCE(organization_id, ''))
                )
                DO UPDATE SET source_label = EXCLUDED.source_label,
                              concept_id = EXCLUDED.concept_id,
                              custom_field_name = EXCLUDED.custom_field_name,
                              status = 'active', updated_at = NOW()
                RETURNING id
                """,
                (
                    domain, request.source_path, request.source_label.strip(),
                    normalized, context, concept_id, custom_name,
                    request.organization_id,
                ),
            )
            mapping_id = cursor.fetchone()[0]
    return {"result": "saved", "mapping_id": mapping_id, "source_domain": domain}

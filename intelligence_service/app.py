
import re
from typing import Literal, Optional
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from intelligence_service.database import get_intelligence_connection


SERVICE_NAME = "Football Intelligence Service"
SERVICE_VERSION = "0.2.1"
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
        default=None,
        max_length=500,
    )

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

@app.post(
    "/v1/fields/interpret",
    response_model=FieldInterpretationResponse,
)
def interpret_field(
    request: FieldInterpretationRequest,
):
    label = str(request.source_label or "").strip()
    normalized = normalize_label(label)

    if not normalized:
        return FieldInterpretationResponse(
            source_label=request.source_label,
            status="unrecognized",
            confidence=0.0,
            source="database_registry",
            knowledge_version=KNOWLEDGE_VERSION,
            explanation="The source label is empty.",
        )

    with get_intelligence_connection() as conn:
        with conn.cursor() as cursor:

            cursor.execute(
                """
                SELECT DISTINCT
                    kc.knowledge_key,
                    kc.display_name
                FROM knowledge_aliases ka
                JOIN knowledge_concepts kc
                    ON kc.id = ka.concept_id
                WHERE ka.normalized_alias = %s
                  AND ka.status = 'active'
                  AND kc.status = 'active'
                  AND (
                      ka.context IS NULL
                      OR ka.context = 'college_roster'
                  )
                ORDER BY kc.display_name
                """,
                (normalized,),
            )

            matches = cursor.fetchall()

    if not matches:
        return FieldInterpretationResponse(
            source_label=label,
            status="unrecognized",
            confidence=0.0,
            source="database_registry",
            knowledge_version=KNOWLEDGE_VERSION,
            explanation=(
                "No matching active alias was found in the "
                "college roster knowledge registry."
            ),
        )

    if len(matches) > 1:
        return FieldInterpretationResponse(
            source_label=label,
            status="ambiguous",
            confidence=0.0,
            source="database_registry",
            knowledge_version=KNOWLEDGE_VERSION,
            alternatives=[
                f"{display_name} ({knowledge_key})"
                for knowledge_key, display_name in matches
            ],
            explanation=(
                "Multiple active concepts match this label. "
                "The service will not choose one automatically."
            ),
        )

    knowledge_key, display_name = matches[0]

    return FieldInterpretationResponse(
        source_label=label,
        canonical_field=knowledge_key,
        status="recognized",
        confidence=1.0,
        source="database_registry",
        knowledge_version=KNOWLEDGE_VERSION,
        explanation=(
            f"Matched the registered alias for {display_name} "
            "in the college roster knowledge registry."
        ),
    )


# ============================================================
# CANDIDATE SUBMISSION
# ============================================================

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

    normalized = normalize_label(label)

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
                    'college_roster'
                )
                ON CONFLICT (
                    normalized_alias,
                    (COALESCE(context, ''))
                )
                DO UPDATE SET
                    updated_at = NOW()
                RETURNING id, status
                """,
                (label, normalized),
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

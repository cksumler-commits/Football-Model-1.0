from cProfile import label
import json
import os

from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from uuid import uuid4


@dataclass
class FieldInterpretation:
    source_label: str
    canonical_field: Optional[str] = None
    status: str = "unrecognized"
    confidence: float = 0.0
    source: str = "local_rules"
    knowledge_version: str = "local-1"
    alternatives: list = field(default_factory=list)
    explanation: str = ""


class ServiceIntelligenceProvider:
    """Communicates with the Football Intelligence API."""

    def __init__(
        self,
        base_url=None,
        timeout=2.0,
    ):
        self.base_url = (
            base_url
            or os.getenv(
                "FOOTBALL_INTELLIGENCE_API_URL",
                "http://127.0.0.1:8000",
            )
        ).rstrip("/")

        self.timeout = timeout

    def _post_json(self, endpoint, payload):
        request = Request(
            f"{self.base_url}{endpoint}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )

        with urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def interpret_field(
        self,
        label,
        sample_values=None,
        batch_id=None,
        source_url=None,
        nearby_headers=None,
    ):
        payload = {
            "source_label": label,
            "context": "college_roster",
            "sample_values": list(sample_values or [])[:12],
            "nearby_headers": list(nearby_headers or [])[:30],
            "batch_id": batch_id,
            "source_url": source_url,
            "structural_context": {
                "record_type": "roster_record",
                "source_kind": "college_roster_page",
            },
        }

        return self._post_json(
            "/v1/fields/interpret",
            payload,
        )

    def submit_candidate(
        self,
        label,
        batch_id,
        source_domain,
        occurrence_count,
    ):
        payload = {
            "source_label": label,
            "batch_id": str(batch_id),
            "source_domain": source_domain,
            "occurrence_count": occurrence_count,
        }

        return self._post_json(
            "/v1/candidates/submit",
            payload,
        )


class RosterIntelligence:
    def __init__(
        self,
        local_field_resolver: Callable[[str], str],
        hosted_provider=None,
    ):
        if not callable(local_field_resolver):
            raise TypeError("local_field_resolver must be callable.")

        self.local_field_resolver = local_field_resolver
        self.hosted_provider = hosted_provider

        self._cache = {}

        # Candidate observations belong to one extraction batch.
        self._batch_id = None
        self._source_domain = None
        self._source_url = None
        self._candidate_observations = {}

    @staticmethod
    def normalize_label(label):
        return " ".join(str(label or "").casefold().split())

    def begin_extraction_batch(self, source_url):
        """
        Start a new evidence batch.

        Only the batch ID, source hostname, unknown labels, and
        occurrence counts can be submitted to the shared service.
        """

        self._batch_id = str(uuid4())
        self._source_url = str(source_url or "").strip() or None

        parsed_url = urlparse(
            str(source_url or "").strip()
        )

        self._source_domain = (
            parsed_url.hostname.lower().rstrip(".")
            if parsed_url.hostname
            else None
        )

        self._candidate_observations = {}

        return self._batch_id

    def record_unknown_header(self, label):
        """
    Record an unknown label only when it has been identified
    as a potential roster column header.

    Reject empty, oversized, numeric-only, URL-like, and
    already-recognized labels before collecting evidence.
    """

        if not self._batch_id:
            return

        label = str(label or "").strip()

        if not label or len(label) > 80:
            return

        if not any(character.isalpha() for character in label):
            return

        if "://" in label or "@" in label:
            return

        normalized = self.normalize_label(label)

        if not normalized:
            return

        try:
            if self.local_field_resolver(label):
                return
        except Exception:
            # If we cannot verify the label, do not collect it.
            return

        observation = self._candidate_observations.get(normalized)

        if observation is None:
            self._candidate_observations[normalized] = {
                "label": label,
                "occurrence_count": 1,
            }
        else:
            observation["occurrence_count"] += 1



    def submit_unknown_candidates(self):
        """
        Submit each unique unknown label once for this batch.

        Submission failures are returned as results instead of
        interrupting roster extraction.
        """

        if not self._batch_id:
            return []

        if self.hosted_provider is None:
            return []

        results = []

        for observation in self._candidate_observations.values():
            label = observation["label"]
            occurrence_count = observation["occurrence_count"]

            try:
                response = self.hosted_provider.submit_candidate(
                    label=label,
                    batch_id=self._batch_id,
                    source_domain=self._source_domain,
                    occurrence_count=occurrence_count,
                )

                results.append({
                    "label": label,
                    "status": "submitted",
                    "response": response,
                })

            except Exception as error:
                results.append({
                    "label": label,
                    "status": "failed",
                    "error": (
                        f"{type(error).__name__}: {error}"
                    ),
                })

        # Prevent accidental reuse of this batch.
        self._batch_id = None
        self._source_domain = None
        self._source_url = None
        self._candidate_observations = {}

        return results

    @staticmethod
    def _contextual_field_inference(label, sample_values=None):
        """Interpret labels from their semantics plus observed value evidence."""
        import re

        compact = "".join(
            character for character in str(label or "").casefold()
            if character.isalnum()
        )
        values = [
            str(value or "").strip()
            for value in (sample_values or [])
            if str(value or "").strip()
        ]

        if compact in {
            "numberjerseynumber", "jerseynumbernumber",
            "jerseynum", "jerseyno",
        } or ("jersey" in compact and "number" in compact):
            return (
                "jersey_number", 0.99,
                "The header explicitly combines jersey and number terminology.",
            )

        class_pattern = (
            r"^(?:fr|so|jr|sr|gr|rfr|rso|rjr|rsr|"
            r"freshman|sophomore|junior|senior|graduate|"
            r"redshirt\s*(?:freshman|sophomore|junior|senior)|"
            r"r[- ]?(?:fr|so|jr|sr)\.?)$"
        )
        class_values = [
            value for value in values
            if re.fullmatch(
                class_pattern,
                value.casefold().replace(".", "").strip(),
            )
        ]

        if compact in {"cl", "clclass", "classyr"} and class_values:
            return (
                "class_year", 0.96,
                "The abbreviated class header is supported by academic classification values.",
            )

        if ("class" in compact or "academic" in compact) and class_values:
            return (
                "class_year", 0.98,
                "The header describes academic class and its values match known classifications.",
            )

        # Do not infer class year from a generic "year" header.
        return None

    def interpret_field(
        self,
        label,
        sample_values=None,
        nearby_headers=None,
    ):
        label = str(label or "").strip()

        if not label:
            return FieldInterpretation(
                source_label=label,
                explanation="The source label is empty.",
            )

        contextual = self._contextual_field_inference(
            label,
            sample_values=sample_values,
        )
        if contextual:
            canonical_field, confidence, explanation = contextual
            return FieldInterpretation(
                source_label=label,
                canonical_field=canonical_field,
                status="recognized",
                confidence=confidence,
                source="contextual_rules",
                knowledge_version="contextual-1",
                explanation=explanation,
            )

        sample_signature = tuple(
            self.normalize_label(value)
            for value in (sample_values or [])[:5]
        )
        header_signature = tuple(
            self.normalize_label(value)
            for value in (nearby_headers or [])[:12]
        )
        cache_key = (
            self.normalize_label(label),
            sample_signature,
            header_signature,
        )

        if cache_key in self._cache:
            cached = self._cache[cache_key]

            return FieldInterpretation(
                **{
                    **cached.__dict__,
                    "source_label": label,
                    "alternatives": list(cached.alternatives),
                }
            )

        local_error = None

        try:
            canonical_field = self.local_field_resolver(label)
        except Exception as error:
            canonical_field = None
            local_error = (
                f"{type(error).__name__}: {error}"
            )

        # Existing deterministic rules take priority.
        if canonical_field:
            result = FieldInterpretation(
                source_label=label,
                canonical_field=canonical_field,
                status="recognized",
                confidence=1.0,
                source="local_rules",
                knowledge_version="local-1",
                explanation=(
                    "Matched an existing deterministic field alias."
                ),
            )

            self._cache[cache_key] = result
            return result

        # Ask the intelligence service when local rules cannot decide.
        if self.hosted_provider is not None:
            try:
                response = self.hosted_provider.interpret_field(
                    label=label,
                    sample_values=sample_values,
                    batch_id=self._batch_id,
                    source_url=self._source_url,
                    nearby_headers=nearby_headers,
                )

                status = response.get("status", "unrecognized")

                if status not in (
                    "recognized",
                    "ambiguous",
                    "unrecognized",
                ):
                    raise ValueError(
                        "The intelligence service returned "
                        "an unsupported interpretation status."
                    )

                result = FieldInterpretation(
                    source_label=label,
                    canonical_field=response.get("canonical_field"),
                    status=status,
                    confidence=float(
                        response.get("confidence", 0.0)
                    ),
                    source=response.get(
                        "source",
                        "intelligence_service",
                    ),
                    knowledge_version=response.get(
                        "knowledge_version",
                        "unknown",
                    ),
                    alternatives=response.get("alternatives", []),
                    explanation=response.get(
                        "explanation",
                        "No explanation was provided.",
                    ),
                )

                self._cache[cache_key] = result
                return result

            except Exception as error:
                service_error = (
                    f"{type(error).__name__}: {error}"
                )

                return FieldInterpretation(
                    source_label=label,
                    status="unrecognized",
                    confidence=0.0,
                    source="service_unavailable",
                    knowledge_version="unknown",
                    explanation=(
                        "Local rules did not recognize this label. "
                        "The intelligence service could not be reached: "
                        f"{service_error}"
                    ),
                )

        explanation = (
            "No existing field alias matched this label."
        )

        if local_error:
            explanation = (
                f"Local interpretation failed: {local_error}"
            )

        return FieldInterpretation(
            source_label=label,
            status="unrecognized",
            confidence=0.0,
            source="local_rules",
            explanation=explanation,
        )



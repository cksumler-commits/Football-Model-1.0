from cProfile import label
import json
import os

from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import urlparse
from urllib.request import HTTPError, Request, urlopen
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
        organization_id=None,
    ):
        self.organization_id = (
            str(organization_id) if organization_id is not None else None
        )
        self.base_url = (
            base_url
            or os.getenv(
                "FOOTBALL_INTELLIGENCE_API_URL",
                "http://127.0.0.1:8000",
            )
        ).rstrip("/")

        self.timeout = timeout

    def _request_json(self, method, endpoint, payload=None):
        data = (
            json.dumps(payload).encode("utf-8")
            if payload is not None
            else None
        )
        request = Request(
            f"{self.base_url}{endpoint}",
            data=data,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method=method,
        )

        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            # Preserve FastAPI's validation detail so the review UI can show
            # the actual reason for a rejected mapping instead of only
            # "HTTP Error 422".
            try:
                body = error.read().decode("utf-8", errors="replace")
                payload = json.loads(body) if body else {}
                detail = payload.get("detail", body or error.reason)
            except Exception:
                detail = error.reason
            raise RuntimeError(
                f"Intelligence API returned HTTP {error.code}: {detail}"
            ) from error

    def _get_json(self, endpoint):
        return self._request_json("GET", endpoint)

    def _post_json(self, endpoint, payload):
        return self._request_json("POST", endpoint, payload)

    def get_pending_candidates(self, limit=200, status="pending_review"):
        from urllib.parse import quote
        return self._get_json(
            f"/v1/candidates/pending?limit={int(limit)}&status={quote(str(status))}"
        )

    def get_active_concepts(self):
        return self._get_json("/v1/concepts")

    def get_import_evidence(
        self, source_domain=None, status=None, stage=None,
        batch_id=None, search=None, limit=500,
    ):
        from urllib.parse import urlencode
        params = {"limit": int(limit)}
        if source_domain:
            params["source_domain"] = source_domain
        if status:
            params["status"] = status
        if stage:
            params["stage"] = stage
        if batch_id:
            params["batch_id"] = batch_id
        if search:
            params["search"] = search
        return self._get_json("/v1/imports/evidence?" + urlencode(params))

    def decide_import_evidence(
        self, event_ids, decision_type, selected_field=None,
        scope="import", source_path=None, context="college_roster", reason=None,
        custom_field_name=None, stat_scope=None, stat_group=None,
        provider_family=None, extraction_mode=None, header_signature=None,
    ):
        return self._post_json("/v1/imports/evidence/decisions", {
            "event_ids": [int(value) for value in event_ids],
            "decision_type": decision_type,
            "selected_field": selected_field,
            "scope": scope,
            "source_path": source_path,
            "context": context,
            "reason": reason,
            "custom_field_name": custom_field_name,
            "organization_id": self.organization_id,
            "stat_scope": stat_scope,
            "stat_group": stat_group,
            "provider_family": provider_family,
            "extraction_mode": extraction_mode,
            "header_signature": header_signature,
        })

    def get_website_mappings(self, source_domain, context="college_roster"):
        from urllib.parse import urlencode
        query = urlencode({
            "source_domain": source_domain,
            "context": context,
            "organization_id": self.organization_id or "",
        })
        return self._get_json(f"/v1/website-mappings?{query}")

    def save_website_mapping(
        self, source_domain, source_label, knowledge_key=None,
        source_path=None, context="college_roster",
        custom_field_name=None, organization_id=None,
    ):
        return self._post_json("/v1/website-mappings", {
            "source_domain": source_domain,
            "source_path": source_path,
            "source_label": source_label,
            "knowledge_key": knowledge_key,
            "custom_field_name": custom_field_name,
            "organization_id": (
                str(organization_id) if organization_id is not None
                else self.organization_id
            ),
            "context": context,
        })

    def resolve_website_mapping(
        self, source_url, source_label, context="college_roster",
        organization_id=None,
    ):
        return self._post_json("/v1/website-mappings/resolve", {
            "source_url": source_url,
            "source_label": source_label,
            "context": context,
            "organization_id": (
                str(organization_id) if organization_id is not None
                else self.organization_id
            ),
        })

    def approve_candidate(self, candidate_id, knowledge_key, reason=None):
        return self._post_json("/v1/candidates/approve", {
            "candidate_id": int(candidate_id),
            "knowledge_key": knowledge_key,
            "reason": reason,
        })

    def approve_concept_candidate(self, candidate_id):
        return self._post_json("/v1/concepts/approve-candidate", {
            "candidate_id": int(candidate_id),
        })

    def reject_candidate(self, candidate_id, reason=None):
        return self._post_json("/v1/candidates/reject", {
            "candidate_id": int(candidate_id),
            "reason": reason,
        })

    def correct_mapping(self, observation_id, selected_concept_id, reason=None):
        return self._post_json("/v1/mappings/correct", {
            "observation_id": int(observation_id),
            "selected_concept_id": int(selected_concept_id),
            "reason": reason,
        })

    def reject_mapping(self, observation_id, selected_concept_id, reason=None):
        return self._post_json("/v1/mappings/reject", {
            "observation_id": int(observation_id),
            "selected_concept_id": int(selected_concept_id),
            "reason": reason,
        })

    def propose_concept(
        self, knowledge_key, display_name, category, description=None
    ):
        return self._post_json("/v1/candidates/propose-concept", {
            "knowledge_key": knowledge_key,
            "display_name": display_name,
            "category": category,
            "description": description,
        })

    def interpret_field(
        self,
        label,
        sample_values=None,
        batch_id=None,
        source_url=None,
        nearby_headers=None,
        surrounding_record=None,
        element_tag=None,
        element_classes=None,
        page_section=None,
        context="college_roster",
        structural_context=None,
    ):
        payload = {
            "source_label": label,
            "context": context,
            "sample_values": list(sample_values or [])[:12],
            "nearby_headers": list(nearby_headers or [])[:30],
            "surrounding_record": dict(surrounding_record or {}),
            "element_tag": element_tag,
            "element_classes": list(element_classes or [])[:30],
            "page_section": page_section,
            "batch_id": batch_id,
            "source_url": source_url,
            "organization_id": self.organization_id,
            "structural_context": dict(structural_context or {
                "record_type": "roster_record",
                "source_kind": "college_roster_page",
            }),
        }

        return self._post_json(
            "/v1/fields/interpret",
            payload,
        )

    def submit_import_evidence(self, batch_id, source_url, events):
        events = list(events or [])
        event_ids = []
        for offset in range(0, len(events), 5000):
            response = self._post_json("/v1/imports/evidence", {
                "batch_id": str(batch_id),
                "source_url": source_url,
                "events": events[offset:offset + 5000],
            })
            event_ids.extend(response.get("event_ids") or [])
        return {
            "result": "recorded",
            "count": len(event_ids),
            "event_ids": event_ids,
        }

    def submit_candidate(
        self,
        label,
        batch_id,
        source_domain,
        occurrence_count,
        context="college_roster",
    ):
        payload = {
            "source_label": label,
            "batch_id": str(batch_id),
            "source_domain": source_domain,
            "occurrence_count": occurrence_count,
            "context": context,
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
        self._website_mapping_cache = {}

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

        # Interpretation results can depend on website-specific mappings.
        # A mapping may be saved between uploads, so never carry cached
        # service interpretations into a new extraction batch.
        self._cache.clear()
        self._website_mapping_cache.clear()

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

    def update_source_url(self, source_url):
        """Use the final redirected roster URL for subsequent mapping lookups."""
        source_url = str(source_url or "").strip()
        if not source_url:
            return
        self._source_url = source_url
        self._website_mapping_cache.clear()
        parsed_url = urlparse(source_url)
        self._source_domain = (
            parsed_url.hostname.lower().rstrip(".")
            if parsed_url.hostname
            else None
        )

    def record_unknown_header(self, label, context="college_roster"):
        """
        Record an unknown source label within its semantic context.

        Reject empty, oversized, numeric-only, and URL-like labels.
        Known player-roster aliases remain eligible for review in other
        contexts because their meanings are not automatically transferable.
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

        context = str(context or "college_roster").strip().casefold()

        # A field recognized in player-roster context may still be unknown
        # terminology in another semantic context (e.g. "Position" in a
        # staff directory). Only apply the local resolver in its own context.
        if context == "college_roster":
            try:
                if self.local_field_resolver(label):
                    return
            except Exception:
                # If we cannot verify the label, do not collect it.
                return

        observation_key = (context, normalized)
        observation = self._candidate_observations.get(observation_key)

        if observation is None:
            self._candidate_observations[observation_key] = {
                "label": label,
                "context": context,
                "occurrence_count": 1,
            }
        else:
            observation["occurrence_count"] += 1



    def submit_import_evidence(self, records):
        """Send this extraction batch's immutable field evidence to the service."""
        if not self._batch_id or self.hosted_provider is None:
            return {"status": "not_submitted", "count": 0}
        events = []
        event_locations = []
        for record_index, record in enumerate(records or []):
            for event_index, event in enumerate(record.get("source_evidence") or []):
                events.append(event)
                event_locations.append((record_index, event_index))
        if not events:
            return {"status": "empty", "count": 0}
        try:
            result = self.hosted_provider.submit_import_evidence(
                batch_id=self._batch_id,
                source_url=self._source_url,
                events=events,
            )
            event_ids = result.get("event_ids") or []
            for (record_index, event_index), event_id in zip(event_locations, event_ids):
                records[record_index].setdefault("central_evidence_ids", {})[
                    str(event_index)
                ] = event_id
            return {"status": "submitted", "count": result.get("count", 0)}
        except Exception as error:
            return {
                "status": "failed",
                "count": len(events),
                "error": f"{type(error).__name__}: {error}",
            }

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
                    context=observation.get("context", "college_roster"),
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
            r"freshman|sophomore|junior|senior|graduate|5th(?:\s*year)?|fifth\s*year|"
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

    @staticmethod
    def _validate_local_field_value(field_name, sample_values):
        """Check a known local field against the observed value before mapping."""
        import re

        values = [
            str(value or "").strip()
            for value in (sample_values or [])
            if str(value or "").strip()
        ]
        if not values:
            return None, "No sample value was supplied for contextual validation."

        patterns = {
            "jersey_number": r"^#?\d{1,2}$",
            "height": r"^(?:[4-7]\s*[-'’]\s*\d{1,2}\s*(?:\x22|in|'{1,2})?|\d{2,3}\s*cm)$",
            "weight": r"^\d{2,3}(?:\s*(?:lbs?|pounds?))?$",
            "class_year": (
                r"^(?:fr\.?|so\.?|jr\.?|sr\.?|gr\.?|rfr|rso|rjr|rsr|freshman|"
                r"sophomore|junior|senior|graduate|5th(?:\s*year)?|fifth\s*year|redshirt\s*"
                r"(?:freshman|sophomore|junior|senior)|r[- ]?(?:fr|so|jr|sr)\.?)$"
            ),
            "name": r"^[A-Za-z][A-Za-z'. -]+\s+[A-Za-z][A-Za-z'. -]+$",
            "first_name": r"^[A-Za-z][A-Za-z'. -]*$",
            "last_name": r"^[A-Za-z][A-Za-z'. -]*$",
            "experience": r"^(?:\d+(?:\.\d+)?(?:\s*(?:years?|seasons?))?|[A-Za-z][A-Za-z0-9 .+/-]*)$",
            "position": r"^[A-Za-z0-9+./ -]{1,24}$",
        }

        pattern = patterns.get(field_name)
        if pattern is not None:
            valid = [
                bool(re.fullmatch(pattern, value, re.IGNORECASE))
                and not (
                    field_name == "position"
                    and re.search(
                        r"\b(?:coach|analyst|director|assistant|trainer|"
                        r"coordinator|manager|operations)\b",
                        value,
                        re.IGNORECASE,
                    )
                )
                for value in values
            ]
            if all(valid):
                return True, "Observed values match the expected field shape."
            if not any(valid):
                return False, "Observed values conflict with the expected field shape."
            return None, "Observed values are inconsistent."

        if field_name == "social_links":
            valid = [
                bool(re.fullmatch(r"(?:https?://\S+|www\.\S+|@[A-Za-z0-9_.-]+)", value))
                for value in values
            ]
            if all(valid):
                return True, "Observed values look like social profile links."
            return False, "Observed values do not look like social profile links."

        # Descriptive roster fields should contain meaningful text rather
        # than a bare number, URL, or contact detail.
        if field_name in {
            "hometown", "high_school", "previous_school", "experience",
            "major", "transfer_status", "staff_role"
        }:
            valid = [
                any(character.isalpha() for character in value)
                and not value.startswith(("http://", "https://", "www."))
                and "@" not in value
                for value in values
            ]
            if all(valid):
                return True, "Observed values are plausible descriptive roster data."
            return False, "Observed values do not look like descriptive roster data."

        return None, "No safe local value-shape rule exists for this field."

    def interpret_field(
        self,
        label,
        sample_values=None,
        nearby_headers=None,
        surrounding_record=None,
        element_tag=None,
        element_classes=None,
        page_section=None,
        context="college_roster",
        structural_context=None,
    ):
        label = str(label or "").strip()
        context = str(context or "college_roster").strip().casefold()
        structural_context = dict(structural_context or {})

        if not label:
            return FieldInterpretation(
                source_label=label,
                explanation="The source label is empty.",
            )

        # A human-approved website/page mapping is authoritative and must
        # run before deterministic aliases or automatic interpretation.
        if self.hosted_provider is not None and self._source_url:
            try:
                mapping_key = (
                    self._source_url,
                    self.normalize_label(label),
                    context,
                    getattr(self.hosted_provider, "organization_id", None),
                )
                if mapping_key not in self._website_mapping_cache:
                    self._website_mapping_cache[mapping_key] = (
                        self.hosted_provider.resolve_website_mapping(
                            source_url=self._source_url,
                            source_label=label,
                            context=context,
                            organization_id=getattr(self.hosted_provider, "organization_id", None),
                        )
                    )
                website_mapping = self._website_mapping_cache[mapping_key]
                if website_mapping.get("mapped"):
                    custom_name = website_mapping.get("custom_field_name")
                    canonical = (
                        f"custom_field:{custom_name}"
                        if custom_name
                        else website_mapping.get("knowledge_key")
                    )
                    if canonical:
                        return FieldInterpretation(
                            source_label=label,
                            canonical_field=canonical,
                            status="recognized",
                            confidence=1.0,
                            source="website_field_mapping",
                            knowledge_version="website-mappings-1",
                            explanation=(
                                "Applied the saved website-specific mapping. "
                                "The approved manual mapping takes precedence over automatic field inference."
                            ),
                        )
            except Exception:
                # A mapping lookup outage must not prevent ordinary extraction.
                pass

        # Player roster aliases must not leak into staff-directory semantics.
        # Staff titles are interpreted only against staff-context knowledge.
        use_local_roster_rules = context == "college_roster"

        contextual = (
            self._contextual_field_inference(
                label,
                sample_values=sample_values,
            )
            if use_local_roster_rules
            else None
        )
        if contextual:
            canonical_field, confidence, explanation = contextual
            supported, validation_reason = self._validate_local_field_value(
                canonical_field,
                sample_values,
            )
            if supported is False or supported is None:
                return FieldInterpretation(
                    source_label=label,
                    status="ambiguous",
                    confidence=0.0,
                    source="contextual_rules",
                    knowledge_version="contextual-2",
                    explanation=validation_reason,
                )
            return FieldInterpretation(
                source_label=label,
                canonical_field=canonical_field,
                status="recognized",
                confidence=min(confidence, 0.96),
                source="contextual_rules",
                knowledge_version="contextual-2",
                explanation=explanation + " " + validation_reason,
            )

        sample_signature = tuple(
            self.normalize_label(value)
            for value in (sample_values or [])[:5]
        )
        header_signature = tuple(
            self.normalize_label(value)
            for value in (nearby_headers or [])[:12]
        )
        structure_signature = (
            self.normalize_label(element_tag or ""),
            tuple(
                self.normalize_label(value)
                for value in (element_classes or [])[:12]
            ),
            self.normalize_label(page_section or ""),
            tuple(sorted(
                (
                    self.normalize_label(key),
                    self.normalize_label(value),
                )
                for key, value in (surrounding_record or {}).items()
            )[:20]),
        )
        cache_key = (
            context,
            self.normalize_label(label),
            sample_signature,
            header_signature,
            structure_signature,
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
            canonical_field = (
                self.local_field_resolver(label)
                if use_local_roster_rules
                else None
            )
        except Exception as error:
            canonical_field = None
            local_error = (
                f"{type(error).__name__}: {error}"
            )

        # Existing deterministic aliases remain useful, but their values
        # must still agree with the expected field shape.
        if canonical_field:
            supported, validation_reason = self._validate_local_field_value(
                canonical_field,
                sample_values,
            )

            if supported is True:
                result = FieldInterpretation(
                    source_label=label,
                    canonical_field=canonical_field,
                    status="recognized",
                    confidence=0.96,
                    source="local_rules_with_context",
                    knowledge_version="local-2",
                    explanation=(
                        "Matched a deterministic field alias and validated "
                        "its observed value. " + validation_reason
                    ),
                )
            else:
                result = FieldInterpretation(
                    source_label=label,
                    status="ambiguous",
                    confidence=0.0,
                    source="local_rules_with_context",
                    knowledge_version="local-2",
                    explanation=validation_reason,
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
                    surrounding_record=surrounding_record,
                    element_tag=element_tag,
                    element_classes=element_classes,
                    page_section=page_section,
                    context=context,
                    structural_context=structural_context or {
                        "record_type": (
                            "staff_record"
                            if context == "staff_directory"
                            else "roster_record"
                        ),
                        "source_kind": (
                            "staff_directory"
                            if context == "staff_directory"
                            else "college_roster_page"
                        ),
                    },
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




import json
import os
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.error import URLError
from urllib.request import Request, urlopen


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

    def interpret_field(self, label):
        payload = {
            "source_label": label,
            "context": "College football roster field",
        }

        request = Request(
            f"{self.base_url}/v1/fields/interpret",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )

        with urlopen(request, timeout=self.timeout) as response:
            result = json.loads(response.read().decode("utf-8"))

        return result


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

        # Avoid repeatedly asking the API about the same label.
        self._cache = {}

    @staticmethod
    def normalize_label(label):
        return " ".join(str(label or "").casefold().split())

    def interpret_field(self, label):
        label = str(label or "").strip()

        if not label:
            return FieldInterpretation(
                source_label=label,
                explanation="The source label is empty.",
            )

        cache_key = self.normalize_label(label)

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
                response = self.hosted_provider.interpret_field(label)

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



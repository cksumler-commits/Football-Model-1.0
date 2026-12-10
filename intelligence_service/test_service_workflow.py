"""PostgreSQL-backed tests for contextual knowledge decisions.

Run after applying migrations:
    python -m unittest intelligence_service.test_service_workflow
"""
import unittest
from uuid import uuid4

from intelligence_service.app import (
    CandidateApprovalRequest,
    CandidateSubmissionRequest,
    FieldInterpretationRequest,
    MappingCorrectionRequest,
    MappingRejectionRequest,
    approve_candidate,
    correct_mapping,
    get_intelligence_connection,
    interpret_field,
    reject_mapping,
    submit_candidate,
)


class ContextualKnowledgeWorkflowTests(unittest.TestCase):
    def test_rejection_is_context_specific_and_correction_is_learned(self):
        label = "STAR"
        normalized = label.casefold()
        roster_key = "position"
        role_key = "defensive_role"

        with get_intelligence_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT id FROM knowledge_concepts WHERE knowledge_key = %s",
                    (roster_key,),
                )
                position_row = cursor.fetchone()
                if position_row:
                    position_id = position_row[0]
                else:
                    cursor.execute(
                        """
                        INSERT INTO knowledge_concepts (
                            knowledge_key, display_name, category
                        )
                        VALUES (%s, 'Test Position', 'roster_field')
                        RETURNING id
                        """,
                        (roster_key,),
                    )
                    position_id = cursor.fetchone()[0]

                cursor.execute(
                    """
                    INSERT INTO knowledge_concepts (
                        knowledge_key, display_name, category
                    )
                    VALUES (%s, 'Test Defensive Role', 'roster_field')
                    RETURNING id
                    """,
                    (role_key,),
                )
                role_id = cursor.fetchone()[0]

                staff_key = "staff_role"
                cursor.execute(
                    "SELECT id FROM knowledge_concepts WHERE knowledge_key = %s",
                    (staff_key,),
                )
                staff_role_row = cursor.fetchone()
                if staff_role_row:
                    staff_role_id = staff_role_row[0]
                else:
                    cursor.execute(
                        """
                        INSERT INTO knowledge_concepts (
                            knowledge_key, display_name, category
                        )
                        VALUES (%s, 'Test Staff Role', 'personnel')
                        RETURNING id
                        """,
                        (staff_key,),
                    )
                    staff_role_id = cursor.fetchone()[0]

                cursor.execute(
                    """
                    INSERT INTO knowledge_aliases (
                        concept_id, alias, normalized_alias, context, status
                    )
                    VALUES (%s, %s, %s, 'college_roster', 'active')
                    """,
                    (position_id, label, normalized),
                )

        roster_batch = uuid4()
        initial = interpret_field(
            FieldInterpretationRequest(
                source_label=label,
                context="college_roster",
                batch_id=roster_batch,
                sample_values=["CB"],
                structural_context={
                    "record_type": "roster_record",
                    "source_kind": "college_roster_page",
                },
            )
        )
        self.assertEqual(initial.status, "recognized")
        self.assertEqual(initial.canonical_field, roster_key)

        with get_intelligence_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id
                    FROM knowledge_observations
                    WHERE batch_id = %s
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (roster_batch,),
                )
                observation_id = cursor.fetchone()[0]

        reject_mapping(
            MappingRejectionRequest(
                observation_id=observation_id,
                selected_concept_id=position_id,
                reason="Test: wrong interpretation in this context.",
            )
        )

        rejected_result = interpret_field(
            FieldInterpretationRequest(
                source_label=label,
                context="college_roster",
                batch_id=uuid4(),
                sample_values=["CB"],
                structural_context={
                    "record_type": "roster_record",
                    "source_kind": "college_roster_page",
                },
            )
        )
        self.assertEqual(rejected_result.status, "unrecognized")

        # The same label can still be approved for another valid context.
        staff_batch = uuid4()
        candidate = submit_candidate(
            CandidateSubmissionRequest(
                source_label=label,
                batch_id=staff_batch,
                source_domain="example.edu",
                context="staff_directory",
            )
        )
        approve_candidate(
            CandidateApprovalRequest(
                candidate_id=candidate["candidate_id"],
                knowledge_key=staff_key,
                reason="Test: this label has a different meaning in this context.",
            )
        )

        staff_result = interpret_field(
            FieldInterpretationRequest(
                source_label=label,
                context="staff_directory",
                batch_id=uuid4(),
                sample_values=["Head Coach"],
                nearby_headers=["Staff Role", "Name"],
                structural_context={
                    "record_type": "staff_directory",
                    "source_kind": "staff_directory_page",
                },
            )
        )
        self.assertEqual(staff_result.status, "recognized")
        self.assertEqual(staff_result.canonical_field, staff_key)

        # Correct the original roster observation to another concept.
        correct_mapping(
            MappingCorrectionRequest(
                observation_id=observation_id,
                selected_concept_id=role_id,
                reason="Test: corrected relationship.",
            )
        )

        corrected_result = interpret_field(
            FieldInterpretationRequest(
                source_label=label,
                context="college_roster",
                batch_id=uuid4(),
                sample_values=["STAR"],
                nearby_headers=["Defensive Role", "Name"],
                structural_context={
                    "record_type": "roster_record",
                    "source_kind": "college_roster_page",
                },
            )
        )
        self.assertEqual(corrected_result.status, "recognized")
        self.assertEqual(corrected_result.canonical_field, role_key)


if __name__ == "__main__":
    unittest.main()

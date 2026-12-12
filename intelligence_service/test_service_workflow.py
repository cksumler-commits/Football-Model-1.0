"""PostgreSQL-backed tests for contextual knowledge decisions.

Run after applying migrations:
    python -m unittest intelligence_service.test_service_workflow
"""
import unittest
from uuid import uuid4

from fastapi import HTTPException

from intelligence_service.app import (
    CandidateApprovalRequest,
    CandidateSubmissionRequest,
    FieldInterpretationRequest,
    MappingCorrectionRequest,
    MappingRejectionRequest,
    RosterImportDecisionRequest,
    RosterImportEvidenceRequest,
    approve_candidate,
    correct_mapping,
    decide_roster_import_evidence,
    get_intelligence_connection,
    interpret_field,
    reject_mapping,
    submit_candidate,
    submit_roster_import_evidence,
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


class ContextualPbpStatMappingTests(unittest.TestCase):
    def test_reviewed_stat_mapping_reuses_only_exact_context(self):
        organization_id = f"pbp-stat-test-{uuid4()}"
        batch_id = uuid4()
        label = f"Unusual Passing Yardage {uuid4().hex[:8]}"
        source_url = "https://stats.example.edu/sports/football/boxscore/12345"
        source_domain = "stats.example.edu"
        provider_family = "sidearm"
        extraction_mode = "html_tables_sidearm"
        evidence_event = {
            "source_label": label,
            "source_value": "35",
            "source_url": source_url,
            "source_domain": source_domain,
            "record_type": "source_stat_observation",
            "context": "college_football_pbp",
            "organization_id": organization_id,
            "stat_scope": "player",
            "stat_group": "passing",
            "provider_family": provider_family,
            "extraction_mode": extraction_mode,
            "header_signature": "team|player|cmp|att|yds|td|int",
            "source_table_index": 4,
            "stage": "source_stat_label_interpretation",
            "status": "unresolved",
            "reason": "Reviewed contextual PBP stat evidence.",
        }
        evidence = submit_roster_import_evidence(
            RosterImportEvidenceRequest(
                batch_id=batch_id,
                source_url=source_url,
                events=[evidence_event],
            )
        )
        self.assertEqual(evidence["count"], 1)

        decision = decide_roster_import_evidence(
            RosterImportDecisionRequest(
                event_ids=evidence["event_ids"],
                decision_type="map",
                selected_field="pass_yards",
                scope="website",
                context="college_football_pbp",
                reason="Test: approved exact-context passing stat mapping.",
                organization_id=organization_id,
                stat_scope="player",
                stat_group="passing",
                provider_family=provider_family,
                extraction_mode=extraction_mode,
                header_signature="team|player|cmp|att|yds|td|int",
            )
        )
        self.assertTrue(decision["stat_mapping_saved"])

        # A label without a concrete table identity must never create a reusable
        # mapping, even if its provider, header signature, and stat context match.
        missing_table_event = dict(evidence_event)
        missing_table_event.pop("source_table_index")
        missing_table_evidence = submit_roster_import_evidence(
            RosterImportEvidenceRequest(
                batch_id=uuid4(),
                source_url=source_url,
                events=[missing_table_event],
            )
        )
        with self.assertRaises(HTTPException) as missing_table_error:
            decide_roster_import_evidence(
                RosterImportDecisionRequest(
                    event_ids=missing_table_evidence["event_ids"],
                    decision_type="map",
                    selected_field="pass_yards",
                    scope="website",
                    context="college_football_pbp",
                    reason="Must reject evidence without table identity.",
                    organization_id=organization_id,
                    stat_scope="player",
                    stat_group="passing",
                    provider_family=provider_family,
                    extraction_mode=extraction_mode,
                    header_signature="team|player|cmp|att|yds|td|int",
                )
            )
        self.assertEqual(missing_table_error.exception.status_code, 422)

        def interpret_with(**overrides):
            structural_context = {
                "record_type": "source_stat_observation",
                "source_kind": "college_football_pbp",
                "provider_family": provider_family,
                "extraction_mode": extraction_mode,
                "stat_scope": "player",
                "stat_group": "passing",
                "header_signature": "team|player|cmp|att|yds|td|int",
            }
            structural_context.update(overrides.pop("structural_context", {}))
            return interpret_field(
                FieldInterpretationRequest(
                    source_label=label,
                    context="college_football_pbp",
                    source_url=source_url,
                    organization_id=organization_id,
                    sample_values=["35"],
                    structural_context=structural_context,
                    **overrides,
                )
            )

        exact = interpret_with()
        self.assertEqual(exact.status, "recognized")
        self.assertEqual(exact.canonical_field, "pass_yards")
        self.assertEqual(exact.confidence, 1.0)

        wrong_group = interpret_with(
            structural_context={"stat_group": "rushing"},
        )
        self.assertEqual(wrong_group.status, "unrecognized")

        wrong_scope = interpret_with(
            structural_context={"stat_scope": "team"},
        )
        self.assertEqual(wrong_scope.status, "unrecognized")

        wrong_provider = interpret_with(
            structural_context={"provider_family": "prestosports"},
        )
        self.assertEqual(wrong_provider.status, "unrecognized")

        wrong_extraction = interpret_with(
            structural_context={"extraction_mode": "pdf_text_layout"},
        )
        self.assertEqual(wrong_extraction.status, "unrecognized")

        wrong_organization = interpret_field(
            FieldInterpretationRequest(
                source_label=label,
                context="college_football_pbp",
                source_url=source_url,
                organization_id=f"other-org-{uuid4()}",
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(wrong_organization.status, "unrecognized")

        wrong_domain = interpret_field(
            FieldInterpretationRequest(
                source_label=label,
                context="college_football_pbp",
                source_url="https://other.example.edu/sports/football/boxscore/12345",
                organization_id=organization_id,
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(wrong_domain.status, "unrecognized")

        different_game_page = interpret_field(
            FieldInterpretationRequest(
                source_label=label,
                context="college_football_pbp",
                source_url="https://stats.example.edu/sports/football/boxscore/99999",
                organization_id=organization_id,
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(different_game_page.status, "recognized")
        self.assertEqual(different_game_page.canonical_field, "pass_yards")

        wrong_header_layout = interpret_with(
            structural_context={"header_signature": "player|att|yds|car|td"},
        )
        self.assertEqual(wrong_header_layout.status, "unrecognized")


        rejection_evidence = submit_roster_import_evidence(
            RosterImportEvidenceRequest(
                batch_id=uuid4(),
                source_url=source_url,
                events=[evidence_event],
            )
        )
        rejection = decide_roster_import_evidence(
            RosterImportDecisionRequest(
                event_ids=rejection_evidence["event_ids"],
                decision_type="reject",
                scope="website",
                context="college_football_pbp",
                reason="Test: disable a previously approved contextual stat mapping.",
                organization_id=organization_id,
                stat_scope="player",
                stat_group="passing",
                provider_family=provider_family,
                extraction_mode=extraction_mode,
                header_signature="team|player|cmp|att|yds|td|int",
            )
        )
        self.assertTrue(rejection["stat_mapping_deactivated"])
        rejected_mapping = interpret_with()
        self.assertEqual(rejected_mapping.status, "rejected")
        self.assertIsNone(rejected_mapping.canonical_field)

        # A later explicit approval must reactivate the same exact-context rule.
        reapproval = decide_roster_import_evidence(
            RosterImportDecisionRequest(
                event_ids=evidence["event_ids"],
                decision_type="map",
                selected_field="pass_yards",
                scope="website",
                context="college_football_pbp",
                reason="Test: reviewer corrected the earlier rejection.",
                organization_id=organization_id,
                stat_scope="player",
                stat_group="passing",
                provider_family=provider_family,
                extraction_mode=extraction_mode,
                header_signature="team|player|cmp|att|yds|td|int",
            )
        )
        self.assertTrue(reapproval["stat_mapping_saved"])
        reactivated_mapping = interpret_with()
        self.assertEqual(reactivated_mapping.status, "recognized")
        self.assertEqual(reactivated_mapping.canonical_field, "pass_yards")

        # A page rejection overrides a website mapping on that page only.
        page_override_event = dict(evidence_event)
        page_override_evidence = submit_roster_import_evidence(
            RosterImportEvidenceRequest(
                batch_id=uuid4(),
                source_url=source_url,
                events=[page_override_event],
            )
        )
        page_override = decide_roster_import_evidence(
            RosterImportDecisionRequest(
                event_ids=page_override_evidence["event_ids"],
                decision_type="reject",
                scope="page",
                source_path="/sports/football/boxscore/12345",
                context="college_football_pbp",
                reason="Test: this specific page uses the label differently.",
                organization_id=organization_id,
                stat_scope="player",
                stat_group="passing",
                provider_family=provider_family,
                extraction_mode=extraction_mode,
                header_signature="team|player|cmp|att|yds|td|int",
            )
        )
        self.assertTrue(page_override["stat_mapping_deactivated"])
        page_override_result = interpret_with()
        self.assertEqual(page_override_result.status, "rejected")
        other_page_still_mapped = interpret_field(
            FieldInterpretationRequest(
                source_label=label,
                context="college_football_pbp",
                source_url="https://stats.example.edu/sports/football/boxscore/99999",
                organization_id=organization_id,
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(other_page_still_mapped.status, "recognized")
        self.assertEqual(other_page_still_mapped.canonical_field, "pass_yards")

        # A rejection with no earlier approved mapping is retained in the
        # append-only evidence/decision history and reused in the same context.
        never_approved_label = f"Rejected Passing Label {uuid4().hex[:8]}"
        never_approved_event = dict(evidence_event)
        never_approved_event["source_label"] = never_approved_label
        never_approved_evidence = submit_roster_import_evidence(
            RosterImportEvidenceRequest(
                batch_id=uuid4(),
                source_url=source_url,
                events=[never_approved_event],
            )
        )
        negative_decision = decide_roster_import_evidence(
            RosterImportDecisionRequest(
                event_ids=never_approved_evidence["event_ids"],
                decision_type="reject",
                scope="website",
                context="college_football_pbp",
                reason="Test: this unfamiliar label is not a football statistic.",
                organization_id=organization_id,
                stat_scope="player",
                stat_group="passing",
                provider_family=provider_family,
                extraction_mode=extraction_mode,
                header_signature="team|player|cmp|att|yds|td|int",
            )
        )
        self.assertEqual(negative_decision["decision_count"], 1)
        negative_interpretation = interpret_field(
            FieldInterpretationRequest(
                source_label=never_approved_label,
                context="college_football_pbp",
                source_url=source_url,
                organization_id=organization_id,
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(negative_interpretation.status, "rejected")
        self.assertIsNone(negative_interpretation.canonical_field)

        negative_wrong_org = interpret_field(
            FieldInterpretationRequest(
                source_label=never_approved_label,
                context="college_football_pbp",
                source_url=source_url,
                organization_id=f"other-org-{uuid4()}",
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(negative_wrong_org.status, "unrecognized")

        negative_wrong_provider = interpret_field(
            FieldInterpretationRequest(
                source_label=never_approved_label,
                context="college_football_pbp",
                source_url=source_url,
                organization_id=organization_id,
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": "prestosports",
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(negative_wrong_provider.status, "unrecognized")

        # A later import-only decision must not erase a reusable website rejection.
        import_only_evidence = submit_roster_import_evidence(
            RosterImportEvidenceRequest(
                batch_id=uuid4(),
                source_url=source_url,
                events=[never_approved_event],
            )
        )
        decide_roster_import_evidence(
            RosterImportDecisionRequest(
                event_ids=import_only_evidence["event_ids"],
                decision_type="map",
                selected_field="pass_yards",
                scope="import",
                context="college_football_pbp",
                reason="Test: this one import was manually corrected.",
                organization_id=organization_id,
            )
        )
        website_rejection_remains = interpret_field(
            FieldInterpretationRequest(
                source_label=never_approved_label,
                context="college_football_pbp",
                source_url=source_url,
                organization_id=organization_id,
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(website_rejection_remains.status, "rejected")

        # Page-scoped rejection must not leak to another game page on the same
        # domain, even when provider, group, scope, and headers are identical.
        page_label = f"Page Only Passing Label {uuid4().hex[:8]}"
        page_event = dict(evidence_event)
        page_event["source_label"] = page_label
        page_evidence = submit_roster_import_evidence(
            RosterImportEvidenceRequest(
                batch_id=uuid4(),
                source_url=source_url,
                events=[page_event],
            )
        )
        decide_roster_import_evidence(
            RosterImportDecisionRequest(
                event_ids=page_evidence["event_ids"],
                decision_type="reject",
                scope="page",
                source_path="/sports/football/boxscore/12345",
                context="college_football_pbp",
                reason="Test: reject only this source page.",
                organization_id=organization_id,
                stat_scope="player",
                stat_group="passing",
                provider_family=provider_family,
                extraction_mode=extraction_mode,
                header_signature="team|player|cmp|att|yds|td|int",
            )
        )
        page_rejected = interpret_field(
            FieldInterpretationRequest(
                source_label=page_label,
                context="college_football_pbp",
                source_url=source_url,
                organization_id=organization_id,
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(page_rejected.status, "rejected")
        page_not_rejected = interpret_field(
            FieldInterpretationRequest(
                source_label=page_label,
                context="college_football_pbp",
                source_url="https://stats.example.edu/sports/football/boxscore/99999",
                organization_id=organization_id,
                sample_values=["35"],
                structural_context={
                    "record_type": "source_stat_observation",
                    "source_kind": "college_football_pbp",
                    "provider_family": provider_family,
                    "extraction_mode": extraction_mode,
                    "stat_scope": "player",
                    "stat_group": "passing",
                    "header_signature": "team|player|cmp|att|yds|td|int",
                },
            )
        )
        self.assertEqual(page_not_rejected.status, "unrecognized")



if __name__ == "__main__":
    unittest.main()

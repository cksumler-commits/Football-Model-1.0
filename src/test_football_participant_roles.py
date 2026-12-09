import unittest

from football_participant_roles import (
    normalize_participation_role,
    participant_role_options,
    role_side_of_ball,
)


class ParticipantRoleTests(unittest.TestCase):
    def test_quarterback_is_normalized_to_contextual_passer_role(self):
        self.assertEqual(normalize_participation_role("QB"), "passer")
        self.assertEqual(normalize_participation_role("Quarterback"), "passer")

    def test_common_role_aliases(self):
        self.assertEqual(normalize_participation_role("carrier"), "ball_carrier")
        self.assertEqual(normalize_participation_role("assist tackle"), "assisted_tackler")

    def test_role_side_is_not_player_position(self):
        self.assertEqual(role_side_of_ball("passer"), "offense")
        self.assertEqual(role_side_of_ball("tackler"), "defense")

    def test_custom_roles_can_be_preserved(self):
        self.assertEqual(
            normalize_participation_role("spy contain assignment"),
            "spy_contain_assignment",
        )

    def test_custom_roles_can_be_rejected(self):
        with self.assertRaises(ValueError):
            normalize_participation_role("spy contain assignment", allow_custom=False)

    def test_side_filtered_options(self):
        offense = participant_role_options("offense")
        self.assertIn(("Passer / Quarterback", "passer"), offense)
        self.assertNotIn(("Tackler", "tackler"), offense)


if __name__ == "__main__":
    unittest.main()

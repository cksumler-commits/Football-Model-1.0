import unittest

from team_identity import detect_team_mentions, normalize_team_name


class TeamIdentityTests(unittest.TestCase):
    def test_normalization_unifies_uapb_and_golden_lions_alias_keys(self):
        self.assertEqual(normalize_team_name("U.A.P.B."), "uapb")
        self.assertEqual(normalize_team_name("Golden Lions"), "goldenlions")
        self.assertEqual(
            normalize_team_name("University of Arkansas at Pine Bluff"),
            "universityofarkansasatpinebluff",
        )

    def test_detect_team_mentions_matches_canonical_and_alias(self):
        teams = [
            {
                "id": 7,
                "name": "University of Arkansas at Pine Bluff",
                "abbreviation": "UAPB",
                "aliases": ["Golden Lions"],
            },
            {"id": 8, "name": "Alcorn State", "abbreviation": "ALCN", "aliases": []},
        ]
        self.assertEqual(detect_team_mentions("UAPB vs Alcorn State", teams), [7, 8])
        self.assertEqual(detect_team_mentions("Golden Lions", teams), [7])


if __name__ == "__main__":
    unittest.main()

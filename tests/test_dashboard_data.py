import unittest

import pandas as pd

from app.analytics import player_matches, team_record
from app.fixtures import reconcile_fixtures


def dimension(key, hour, score):
    return {
        "fixtureKey": key, "fixtureDateTime": f"2026-12-03T{hour}",
        "fixtureName": "Polish Power", "fixtureScore": score, "fixtureStatus": "Played",
    }


def staged(hour="21:00:00"):
    return {
        "fixtureId": 100, "fixtureDateTime": f"2026-12-03T{hour}", "fixtureStatus": "APPROVED",
        "homeTeam": "Polish Power", "awayTeam": "Longest 30", "homeScore": 6, "awayScore": 1,
    }


class DashboardDataTests(unittest.TestCase):
    def test_matches_use_scraped_away_score_and_keep_history_alias(self):
        fixtures = reconcile_fixtures(
            [dimension(45, "00:00:00", "7-1"), dimension(60, "21:00:00", "1-6")], [staged()],
        )
        self.assertEqual(len(fixtures), 1)
        self.assertEqual(fixtures[0].keys, (45, 60))
        self.assertEqual(fixtures[0].score, (1, 6))
        self.assertEqual(fixtures[0].outcome, "Loss")

    def test_does_not_merge_distinct_kickoffs_or_guess_between_them(self):
        fixtures = reconcile_fixtures([
            dimension(45, "00:00:00", "7-1"), dimension(60, "21:00:00", "1-6"),
            dimension(61, "21:30:00", "3-0"),
        ], [staged()])
        self.assertEqual({fixture.keys for fixture in fixtures}, {(45,), (60,), (61,)})

    def test_aliases_count_once_and_latest_explicit_unknown_is_preserved(self):
        fixtures = reconcile_fixtures(
            [dimension(45, "00:00:00", "7-1"), dimension(60, "21:00:00", "1-6")], [staged()],
        )
        metrics = [{"metricKey": 1, "metricName": "Appearance"}, {"metricKey": 2, "metricName": "Rating"}]
        facts = [
            {"ratingsId": i, "fixtureKey": key, "playerKey": 7, "metricKey": metric, "metricValue": value}
            for i, key, metric, value in [(1, 45, 1, 1), (2, 45, 2, 8), (3, 60, 1, 1), (4, 60, 2, None)]
        ]
        result = player_matches(facts, metrics, fixtures)
        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["Appearances"], 1)
        self.assertTrue(pd.isna(result.iloc[0]["Average Rating"]))

    def test_team_record_uses_two_points_for_a_win_and_skips_missing_scores(self):
        fixtures = reconcile_fixtures([
            dimension(1, "19:00:00", "4-0"), dimension(2, "19:30:00", "2-2"),
            dimension(3, "20:00:00", "1-6"), dimension(4, "20:30:00", None),
            dimension(5, "21:00:00", "2-1"),
        ], [])
        record = team_record(fixtures)
        self.assertEqual(record["Scored Matches"], 4)
        self.assertEqual(record["Points Per Game"], 1.25)
        self.assertEqual(record["Team Goals For"], 9)
        self.assertEqual(record["Team Goals Against"], 9)
        self.assertEqual(record["Clean Sheets"], 1)

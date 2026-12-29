"""Player statistics over eligible matches, using reconciled fixture identities."""

import pandas as pd

from app.fixtures import OUTCOME_POINTS


PLAYER_METRICS = ("Appearances", "Goals", "Assists", "Average Rating")
METRIC_LABELS = dict(zip(("appearance", "goals", "assists", "rating"), PLAYER_METRICS, strict=True))


def player_matches(history, metrics, fixtures):
    """Pivot current fact rows and count an imported/scraped match only once."""
    if not history:
        return pd.DataFrame(columns=["fixtureKey", "playerKey", *PLAYER_METRICS])
    labels = {row["metricKey"]: METRIC_LABELS.get((row["metricName"] or "").strip().casefold()) for row in metrics}
    aliases = {key: fixture.keys[0] for fixture in fixtures for key in fixture.keys}
    rows = pd.DataFrame(history)
    rows["Metric"] = rows["metricKey"].map(labels)
    rows["fixtureKey"] = rows["fixtureKey"].replace(aliases)
    rows["metricValue"] = pd.to_numeric(rows["metricValue"], errors="coerce")
    rows = rows.dropna(subset=["fixtureKey", "playerKey", "Metric"])
    grain = ["fixtureKey", "playerKey", "Metric"]
    # When two aliases both have facts, keep the latest published value for
    # each player and metric. An explicit unknown stays unknown.
    rows = rows.sort_values("ratingsId").drop_duplicates(grain, keep="last")
    return (
        rows.pivot(index=["fixtureKey", "playerKey"], columns="Metric", values="metricValue")
        .reindex(columns=PLAYER_METRICS)
        .reset_index()
        .rename_axis(columns=None)
    )


def player_totals(matches):
    by_player = matches.groupby("playerKey")
    totals = by_player[list(PLAYER_METRICS[:3])].sum(min_count=1)
    totals["Average Rating"] = by_player["Average Rating"].mean()
    return totals


def team_record(fixtures):
    """Score the team's record for a set of matches with usable final scores."""
    results = [fixture for fixture in fixtures if fixture.outcome is not None]
    count = len(results)
    goals_for = sum(fixture.score[0] for fixture in results)
    goals_against = sum(fixture.score[1] for fixture in results)
    points = sum(OUTCOME_POINTS[fixture.outcome] for fixture in results)
    return {
        "Scored Matches": count,
        "Wins": sum(fixture.outcome == "Win" for fixture in results),
        "Draws": sum(fixture.outcome == "Draw" for fixture in results),
        "Losses": sum(fixture.outcome == "Loss" for fixture in results),
        "Team Goals For": goals_for if count else None,
        "Team Goals Against": goals_against if count else None,
        "Goal Difference": goals_for - goals_against if count else None,
        "Clean Sheets": sum(fixture.score[1] == 0 for fixture in results) if count else None,
        "Points Per Game": points / count if count else None,
    }

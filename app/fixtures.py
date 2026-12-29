"""Read-side match reconciliation and Longest 30 score conventions."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time
from zoneinfo import ZoneInfo


TEAM_NAME = "Longest 30"
LONDON = ZoneInfo("Europe/London")
OUTCOME_COLORS = {"Win": "green", "Draw": "orange", "Loss": "red"}
OUTCOME_POINTS = {"Win": 2, "Draw": 1, "Loss": 0}


def kickoff_time(value):
    if not value:
        return None
    kickoff = datetime.fromisoformat(value)
    return kickoff.astimezone(LONDON).replace(tzinfo=None) if kickoff.tzinfo else kickoff


def format_kickoff(kickoff):
    if kickoff is None:
        return "Date TBC"
    date = kickoff.strftime("%a %d %b %Y")
    # Midnight on an old import is a date placeholder, not a kickoff time.
    return f"{date} · {kickoff:%H:%M}" if kickoff.time() != time.min else date


def fixture_label(fixture):
    kickoff = format_kickoff(kickoff_time(fixture["fixtureDateTime"]))
    opponent = fixture["fixtureName"] or "Opponent TBC"
    score = fixture["fixtureScore"]
    return f"{kickoff} · {opponent}" + (f" · {score}" if score else "")


def is_played(fixture):
    return (fixture.get("fixtureStatus") or "").strip().casefold() in {"played", "approved"}


def parse_score(score):
    match = re.fullmatch(r"\s*(\d+)\s*[-–—:]\s*(\d+)\s*", score or "")
    return tuple(map(int, match.groups())) if match else None


def normalized(name):
    return " ".join((name or "").casefold().split())


@dataclass(frozen=True)
class Fixture:
    keys: tuple[int, ...]
    kickoff: datetime | None
    opponent: str
    status: str
    played: bool
    score: tuple[int, int] | None

    @property
    def outcome(self):
        if not self.played or self.score is None:
            return None
        team, opponent = self.score
        return "Win" if team > opponent else "Loss" if team < opponent else "Draw"

    @property
    def score_label(self):
        return f"{self.score[0]}–{self.score[1]}" if self.score is not None else "—"


def reconcile_fixtures(dimension, staging):
    """Use scraped matches when identifiable and keep every linked dimension key.

    A midnight-only dimension record can be paired by opponent and calendar
    date only if that day has a single timed kickoff for the opponent and the
    kickoff is corroborated by staging. Distinct timed matches stay separate.
    """
    official = {}
    for row in sorted(staging, key=lambda r: (r.get("createdAt") or "", r["fixtureId"])):
        home = normalized(row["homeTeam"]) == normalized(TEAM_NAME)
        away = normalized(row["awayTeam"]) == normalized(TEAM_NAME)
        kickoff = kickoff_time(row["fixtureDateTime"])
        opponent = (row["awayTeam"] if home else row["homeTeam"]) or ""
        if home == away or not kickoff or not normalized(opponent):
            continue
        score = (row["homeScore"], row["awayScore"]) if home else (row["awayScore"], row["homeScore"])
        official[kickoff, normalized(opponent)] = Fixture(
            (), kickoff, opponent.strip(), (row["fixtureStatus"] or "Upcoming").title(),
            is_played(row), score if None not in score else None,
        )

    timed = defaultdict(set)
    for kickoff, opponent in official:
        if kickoff.time() != time.min:
            timed[kickoff.date(), opponent].add(kickoff)
    for row in dimension:
        kickoff = kickoff_time(row["fixtureDateTime"])
        opponent = normalized(row["fixtureName"])
        if kickoff and opponent and kickoff.time() != time.min:
            timed[kickoff.date(), opponent].add(kickoff)

    groups = defaultdict(list)
    for row in dimension:
        kickoff = kickoff_time(row["fixtureDateTime"])
        opponent = normalized(row["fixtureName"])
        key = (kickoff, opponent)
        if kickoff and opponent and kickoff.time() == time.min and key not in official:
            candidates = timed[kickoff.date(), opponent]
            if len(candidates) == 1:
                candidate = (next(iter(candidates)), opponent)
                if candidate in official:
                    key = candidate
        # Unknown dates or opponents are not enough evidence to merge anything.
        groups[key if kickoff and opponent else (None, row["fixtureKey"])].append(row)

    fixtures = []
    for identity in groups.keys() | official.keys():
        rows = groups.get(identity, [])
        keys = tuple(sorted(row["fixtureKey"] for row in rows))
        if match := official.get(identity):
            fixtures.append(Fixture(keys, match.kickoff, match.opponent, match.status, match.played, match.score))
        else:
            row = max(rows, key=lambda r: (is_played(r), parse_score(r["fixtureScore"]) is not None, r["fixtureKey"]))
            fixtures.append(Fixture(
                keys, kickoff_time(row["fixtureDateTime"]), row["fixtureName"] or "Opponent TBC",
                (row["fixtureStatus"] or "Scheduled").strip().title(), is_played(row), parse_score(row["fixtureScore"]),
            ))
    return sorted(
        fixtures,
        key=lambda f: (f.kickoff or datetime.min, normalized(f.opponent), f.keys),
        reverse=True,
    )

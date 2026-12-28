import argparse
from pathlib import Path
from urllib.parse import urlsplit

import requests
from dotenv import dotenv_values

from scrape_fixtures import scrape_fixtures
from scrape_league import scrape_league


ENV_FILE = Path(__file__).resolve().parents[1] / "environment" / ".env"
SCHEMA = "public"
TIMEOUT = (10, 30)

FIXTURE_COLUMNS = {
    "fixtureId": "fixture_id",
    "fixtureDateTime": "datetime",
    "fixtureStatus": "status",
    "homeTeam": "home_team",
    "homeScore": "home_score",
    "awayTeam": "away_team",
    "awayScore": "away_score",
    "venue": "venue",
    "division": "division",
    "pitch": "pitch",
}
DIVISION_COLUMNS = {
    "position": "position",
    "teamId": "team_id",
    "teamName": "team",
    "gamesPlayed": "played",
    "gamesWon": "won",
    "gamesDrawn": "drawn",
    "gamesLost": "lost",
    "goalsFor": "goals_for",
    "goalsAgainst": "goals_against",
    "goalDifference": "goal_difference",
    "points": "points",
}


def supabase_config():
    config = dotenv_values(ENV_FILE)
    url = (config.get("SUPABASE_URL") or "").strip().rstrip("/")
    key = (config.get("SUPABASE_SECRET_KEY") or "").strip()
    parsed_url = urlsplit(url)
    if (
        parsed_url.scheme != "https"
        or not parsed_url.hostname
        or parsed_url.username is not None
        or parsed_url.path
        or parsed_url.query
        or parsed_url.fragment
        or not key
    ):
        raise ValueError(
            "Set SUPABASE_URL to the HTTPS project URL and set SUPABASE_SECRET_KEY in environment/.env."
        )

    headers = {"apikey": key}
    if key.count(".") == 2:  # Legacy service_role JWT
        headers["Authorization"] = f"Bearer {key}"
    return f"{url}/rest/v1", headers


def check_response(response, action, table, conflict_columns):
    if 200 <= response.status_code < 300:
        return

    try:
        error = response.json()
    except ValueError:
        error = {}

    code = error.get("code")
    detail = error.get("message") or f"HTTP {response.status_code}"
    if code == "PGRST106":
        detail = f"Schema {SCHEMA} is unavailable in the Supabase Data API. Check Exposed schemas."
    elif code == "42P10":
        columns = ", ".join(conflict_columns)
        detail = f"Upsert requires a matching unique constraint or primary key on ({columns})."
    elif code == "42501":
        detail = f"Check service_role grants on schema {SCHEMA} and table {table}."

    raise RuntimeError(f'{action} {SCHEMA}."{table}" failed: {detail}')


def map_columns(rows, columns):
    return [{target: row[source] for target, source in columns.items()} for row in rows]


def validate_keys(table, rows, conflict_columns):
    seen = set()
    for row in rows:
        key = tuple(row.get(column) for column in conflict_columns)
        if None in key or key in seen:
            columns = ", ".join(conflict_columns)
            raise ValueError(
                f'The scrape for {SCHEMA}."{table}" has missing or duplicate keys on ({columns}).'
            )
        seen.add(key)


def load_tables(rest_url, headers, batches, dry_run):
    with requests.Session() as session:
        session.headers.update(headers)

        # Check both table names and their payload columns before any writes.
        for table, rows, conflict_columns in batches:
            response = session.get(
                f"{rest_url}/{table}",
                params={"select": ",".join(rows[0]), "limit": 0},
                headers={"Accept-Profile": SCHEMA},
                timeout=TIMEOUT,
                allow_redirects=False,
            )
            check_response(response, "Checking", table, conflict_columns)

        if dry_run:
            return

        for table, rows, conflict_columns in batches:
            response = session.post(
                f"{rest_url}/{table}",
                params={"on_conflict": ",".join(conflict_columns)},
                headers={
                    "Content-Profile": SCHEMA,
                    "Prefer": "resolution=merge-duplicates,return=minimal",
                },
                json=rows,
                timeout=TIMEOUT,
                allow_redirects=False,
            )
            check_response(response, "Upserting", table, conflict_columns)
            print(f'Upserted {len(rows)} rows into {SCHEMA}."{table}".')


def main():
    parser = argparse.ArgumentParser(description="Load Leisure Leagues fixtures and standings into Supabase.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Scrape and check the Supabase table columns without writing rows."
    )
    args = parser.parse_args()

    rest_url, headers = supabase_config()

    fixtures, failed_dates = scrape_fixtures()
    if failed_dates:
        dates = ", ".join(map(str, failed_dates))
        raise RuntimeError(f"Fixture scrape incomplete for {dates}. No staging rows were written.")

    standings = scrape_league()
    if len({row["division"] for row in standings}) > 1:
        raise ValueError('Table public."stg.Division" uses position as its primary key and can hold only one division.')

    batches = [
        ("stg.Division", map_columns(standings, DIVISION_COLUMNS), ("position",)),
        ("stg.Fixtures", map_columns(fixtures, FIXTURE_COLUMNS), ("fixtureId",)),
    ]
    for table, rows, conflict_columns in batches:
        validate_keys(table, rows, conflict_columns)
        print(f'Prepared {len(rows)} rows for {SCHEMA}."{table}".')

    load_tables(rest_url, headers, [batch for batch in batches if batch[1]], args.dry_run)
    if args.dry_run:
        print("Dry run complete. No rows were written.")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, RuntimeError, requests.RequestException) as error:
        raise SystemExit(f"Load failed: {error}") from None

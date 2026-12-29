"""Fetch a team's fixtures for a Leisure Leagues season."""

import time

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# The league and season scope the API requests. The team ID filters the results.
LEAGUE_ID = 123
SEASON_ID = 18930
TEAM_ID = 159489

BASE_URL = (
    f"https://www.leisureleagues.net/api/league/public/"
    f"{LEAGUE_ID}/seasons/{SEASON_ID}"
)


def get_json(session, url, **kwargs):
    """Fetch an API response, check its HTTP status, and decode the JSON body."""
    response = session.get(
        url,
        timeout=(10, 30),  # connection timeout, response timeout
        **kwargs,
    )
    response.raise_for_status()
    return response.json()


def scrape_fixtures():
    """Return the matching fixture records and the dates that failed to load."""
    # Retry temporary network errors, rate limits, and server errors on GET.
    # Use a growing delay between retries and honor Retry-After when supplied.
    retry_policy = Retry(
        total=4,
        connect=4,
        read=4,
        status=4,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    rows = []
    failed_dates = []

    # Reuse one HTTP session for the date list and all subsequent fixture requests.
    with requests.Session() as session:
        session.headers.update({"User-Agent": "Mozilla/5.0"})
        session.mount("https://", HTTPAdapter(max_retries=retry_policy))
        # The dates endpoint supplies the dates to request from the fixtures endpoint.
        fixture_dates = get_json(session, f"{BASE_URL}/dates")["data"]

        for fixture_date in fixture_dates:
            try:
                data = get_json(
                    session,
                    f"{BASE_URL}/fixtures",
                    params={"date": fixture_date},
                )
            except requests.RequestException as error:
                # Continue with later dates. The loader uses this list to reject
                # an incomplete scrape before writing to either Supabase table.
                print(f"Could not retrieve {fixture_date}: {error}")
                failed_dates.append(fixture_date)
            else:
                for fixture in data["data"]:
                    home = fixture["home_team"]
                    away = fixture["away_team"]

                    # Each date can include matches for other teams.
                    if TEAM_ID not in (home["id"], away["id"]):
                        continue

                    # Flatten the nested API fields into one record per fixture.
                    # Venue describes this team's role in the match, while pitch
                    # holds the pitch name from the API.
                    rows.append(
                        {
                            "fixture_id": fixture["id"],
                            "datetime": fixture["date"],
                            "status": fixture["status"],
                            "home_team": home["name"],
                            "home_score": home["score"],
                            "away_team": away["name"],
                            "away_score": away["score"],
                            "venue": "Home" if home["id"] == TEAM_ID else "Away",
                            "division": fixture["group"]["name"],
                            "pitch": fixture["pitch"]["name"],
                        }
                    )

            # Avoid hitting the server too quickly.
            time.sleep(0.25)

    return rows, failed_dates


def main():
    """Print the fixtures in date order and report any incomplete dates."""
    rows, failed_dates = scrape_fixtures()
    df = pd.DataFrame(rows)

    # Convert dates for chronological display. The loader receives the original
    # records directly from scrape_fixtures().
    if not df.empty:
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df.sort_values("datetime").reset_index(drop=True)

    print(df)

    if failed_dates:
        print("\nDates that could not be downloaded:")
        print(failed_dates)


# Let the loader import scrape_fixtures() without starting a scrape.
if __name__ == "__main__":
    main()

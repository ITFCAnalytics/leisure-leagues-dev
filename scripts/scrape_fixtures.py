import time

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


LEAGUE_ID = 123
SEASON_ID = 18930
TEAM_ID = 159489

BASE_URL = (
    f"https://www.leisureleagues.net/api/league/public/"
    f"{LEAGUE_ID}/seasons/{SEASON_ID}"
)

def get_json(session, url, **kwargs):
    response = session.get(
        url,
        timeout=(10, 30),  # connection timeout, response timeout
        **kwargs,
    )
    response.raise_for_status()
    return response.json()


def scrape_fixtures():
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

    with requests.Session() as session:
        session.headers.update({"User-Agent": "Mozilla/5.0"})
        session.mount("https://", HTTPAdapter(max_retries=retry_policy))
        fixture_dates = get_json(session, f"{BASE_URL}/dates")["data"]

        for fixture_date in fixture_dates:
            try:
                data = get_json(
                    session,
                    f"{BASE_URL}/fixtures",
                    params={"date": fixture_date},
                )
            except requests.RequestException as error:
                print(f"Could not retrieve {fixture_date}: {error}")
                failed_dates.append(fixture_date)
            else:
                for fixture in data["data"]:
                    home = fixture["home_team"]
                    away = fixture["away_team"]

                    if TEAM_ID not in (home["id"], away["id"]):
                        continue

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
    rows, failed_dates = scrape_fixtures()
    df = pd.DataFrame(rows)

    if not df.empty:
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df.sort_values("datetime").reset_index(drop=True)

    print(df)

    if failed_dates:
        print("\nDates that could not be downloaded:")
        print(failed_dates)


if __name__ == "__main__":
    main()

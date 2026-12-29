"""Fetch Leisure Leagues standings and print them when run as a script."""

import pandas as pd
import requests


# The league and season IDs select the standings tables returned by the API.
LEAGUE_ID = 123
SEASON_ID = 18930

GROUP_TABLES_URL = (
    f"https://www.leisureleagues.net/api/league/public/"
    f"{LEAGUE_ID}/seasons/{SEASON_ID}/group-tables"
)


def scrape_league():
    """Return one standings record per team in each division in the season."""
    response = requests.get(
        GROUP_TABLES_URL,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=30,
    )
    # Stop on an HTTP error before trying to read the standings from the response.
    response.raise_for_status()

    standings = []
    # Each group represents a division. Copy its name onto each team row so the
    # records retain their division when flattened for the loader or the terminal.
    for group in response.json()["data"]:
        for team in group["table"]:
            standings.append(
                {
                    "position": team["position"],
                    "team_id": team["id"],
                    "team": team["name"],
                    "played": team["played"],
                    "won": team["wins"],
                    "drawn": team["draws"],
                    "lost": team["losses"],
                    "goals_for": team["goals_for"],
                    "goals_against": team["goals_against"],
                    "goal_difference": team["goals_difference"],
                    "points": team["points"],
                    "division": group["name"],
                }
            )

    return standings


def main():
    """Display the standings in division and rank order for a terminal run."""
    standings_df = pd.DataFrame(scrape_league())
    # An empty result has no columns to sort by.
    if not standings_df.empty:
        standings_df = standings_df.sort_values(["division", "position"]).reset_index(drop=True)
    print(standings_df)


# Let the loader import scrape_league() without making a request or printing a table.
if __name__ == "__main__":
    main()

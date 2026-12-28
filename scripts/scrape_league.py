import pandas as pd
import requests


LEAGUE_ID = 123
SEASON_ID = 18930

GROUP_TABLES_URL = (
    f"https://www.leisureleagues.net/api/league/public/"
    f"{LEAGUE_ID}/seasons/{SEASON_ID}/group-tables"
)

def scrape_league():
    response = requests.get(
        GROUP_TABLES_URL,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=30,
    )
    response.raise_for_status()

    standings = []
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
    standings_df = pd.DataFrame(scrape_league())
    if not standings_df.empty:
        standings_df = standings_df.sort_values(["division", "position"]).reset_index(drop=True)
    print(standings_df)


if __name__ == "__main__":
    main()

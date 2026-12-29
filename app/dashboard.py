"""Mobile-first fixtures, league standings, and player dashboards."""

from datetime import datetime
from math import ceil

import pandas as pd
import streamlit as st

from app.analytics import PLAYER_METRICS, player_matches, player_totals, team_record
from app.fixtures import LONDON, OUTCOME_COLORS, TEAM_NAME, fixture_label, format_kickoff, reconcile_fixtures


OUTCOME_FILLS = {"Win": "#14382D", "Draw": "#41291A", "Loss": "#471F2A"}
COLUMN_FILLS = ("#1A2130", "#202C43", "#243754", "#294470", "#28538F")
DIVISION_COLUMNS = {
    "position": "Pos", "teamName": "Team", "gamesPlayed": "P", "gamesWon": "W",
    "gamesDrawn": "D", "gamesLost": "L", "goalsFor": "GF", "goalsAgainst": "GA",
    "goalDifference": "GD", "points": "Pts",
}


@st.cache_data(ttl=30, show_spinner=False)
def fixture_catalog(_db, project):
    return reconcile_fixtures(_db.fixtures(), _db.scraped_fixtures())


@st.cache_data(ttl=30, show_spinner=False)
def league_standings(_db, project):
    return _db.rows("stg.Division", ",".join(DIVISION_COLUMNS), "position.asc")


@st.cache_data(ttl=30, show_spinner=False)
def history_data(_db, project):
    return (
        _db.seasons(), _db.players(), _db.rows("dim.Metrics", "metricKey,metricName", "metricKey.asc"), _db.history(),
    )


def clear_dashboard_cache(*, history=False):
    if history:
        history_data.clear()
    else:
        fixture_catalog.clear()
        league_standings.clear()


def color_numeric_columns(style, columns, *, lower_is_better=()):
    """Rank cell fills independently within each column. Keep blanks neutral."""
    def color(series):
        ranks = series.rank(pct=True, ascending=series.name not in lower_is_better)
        if series.nunique() <= 1:
            ranks = ranks.where(ranks.isna(), 0.5)
        return ranks.map(
            lambda rank: "" if pd.isna(rank) else
            f"background-color: {COLUMN_FILLS[min(int(rank * len(COLUMN_FILLS)), len(COLUMN_FILLS) - 1)]}"
        )

    return style.apply(color, subset=list(columns))


def result_text(fixture):
    if fixture.outcome:
        return f"{fixture.score_label} · {fixture.outcome}"
    return "Played" if fixture.played else fixture.status


def short_date(fixture):
    return fixture.kickoff.strftime("%d %b %y") if fixture and fixture.kickoff else "TBC"


def paged(rows, *, key, page_size=9):
    pages = ceil(len(rows) / page_size)
    if pages <= 1:
        return rows
    with st.container(horizontal_alignment="center"):
        page = st.pagination(pages, max_visible_pages=3, key=key)
    start = (page - 1) * page_size
    return rows[start:start + page_size]


def show_fixtures(db):
    fixtures = fixture_catalog(db, db.url)
    now = datetime.now(LONDON).replace(tzinfo=None)
    next_fixture = next(
        (fixture for fixture in reversed(fixtures)
         if fixture.status in {"Upcoming", "Scheduled"} and fixture.kickoff and fixture.kickoff >= now),
        None,
    )
    latest = next((fixture for fixture in fixtures if fixture.outcome), None)
    with st.grid(2, min_column_width=270, gap="small"):
        with st.card("Next Fixture", icon=":material/event:", elevated=True, border=True):
            if next_fixture:
                st.badge("Upcoming", color="blue")
                st.subheader(next_fixture.opponent, anchor=False)
                st.caption(format_kickoff(next_fixture.kickoff))
            else:
                st.caption("No Upcoming Fixture Confirmed.")
        with st.card("Latest Result", icon=":material/scoreboard:", elevated=True, border=True):
            if latest:
                st.badge(latest.outcome, color=OUTCOME_COLORS[latest.outcome])
                st.subheader(f"{latest.score_label} vs {latest.opponent}", anchor=False)
                st.caption(format_kickoff(latest.kickoff))
            else:
                st.caption("No Final Scores Available.")

    st.subheader("Fixtures & Results", anchor=False)
    if not fixtures:
        st.info("No Fixtures Are Available.")
        return
    selection = st.segmented_control(
        "Fixture Filter", ["All", "Results", "Upcoming"], default="All", required=True, key="fixture_filter",
    )
    filtered = fixtures
    if selection == "Results":
        filtered = [fixture for fixture in fixtures if fixture.played]
    if selection == "Upcoming":
        filtered = [fixture for fixture in reversed(fixtures) if not fixture.played
                    and fixture.kickoff and fixture.kickoff >= now]
    if not filtered:
        st.caption("No Fixtures Match This Filter.")
        return

    st.caption(f"{len(filtered)} Matches · Scores Show {TEAM_NAME} First")
    visible = paged(filtered, key=f"fixtures_page_{selection}")
    rows = pd.DataFrame([{
        "Opponent": fixture.opponent,
        "Date": short_date(fixture),
        "Result": result_text(fixture),
    } for fixture in visible])
    fills = [OUTCOME_FILLS.get(fixture.outcome) for fixture in visible]
    styled = rows.style.apply(
        lambda row: [f"background-color: {fills[row.name]}"] * len(row) if fills[row.name] else [""] * len(row),
        axis=1,
    )
    st.dataframe(
        styled, hide_index=True, height="auto", row_height=34,
        column_config={
            "Opponent": st.column_config.TextColumn(width="small", pinned=True),
            "Date": st.column_config.TextColumn(width=85),
            "Result": st.column_config.TextColumn(width=98),
        },
        alt=f"Fixture dates and results with the {TEAM_NAME} score first",
    )


def show_division(db):
    st.subheader("Division Standings", anchor=False)
    standings = league_standings(db, db.url)
    if not standings:
        st.info("No Standings Have Been Scraped Yet.")
        return
    display = st.segmented_control(
        "Standings View", ["Summary", "Full Table"], default="Summary", required=True, key="division_view",
    )
    table = pd.DataFrame(standings).rename(columns=DIVISION_COLUMNS)
    if display == "Summary":
        table = table[["Pos", "Team", "P", "GD", "Pts"]]
    else:
        st.caption("Swipe for All Columns · GF / GA = Goals For / Against")
    style = table.style.map(
        lambda team: "background-color: #45212E; font-weight: bold" if team == TEAM_NAME else "", subset=["Team"],
    )
    colors = [column for column in table if column not in {"Team", "P"}]
    style = color_numeric_columns(style, colors, lower_is_better={"Pos", "L", "GA"})
    st.dataframe(
        style, hide_index=True, height="auto", row_height=35,
        column_config={
            "Pos": st.column_config.NumberColumn(width=52),
            "Team": st.column_config.TextColumn(width=118, pinned=True),
            **{column: st.column_config.NumberColumn(width=48) for column in table if column not in {"Team", "Pos"}},
        },
        alt="Division standings highlighting Longest 30 and comparing teams within each statistic",
    )


def show_leaderboard(matches, names):
    totals = player_totals(matches).sort_values(["Appearances", "Average Rating"], ascending=False)
    totals.insert(0, "Player", [names.get(key) or f"Player {key}" for key in totals.index])
    st.caption("Each Match Rating Has Equal Weight. Some Imported Goals and Assists Are Estimates. Blank Means Unknown.")
    st.dataframe(
        color_numeric_columns(totals.style, PLAYER_METRICS), hide_index=True, height="auto", row_height=36,
        column_config={
            "Player": st.column_config.TextColumn(width=96, pinned=True),
            "Appearances": st.column_config.NumberColumn("Apps", width=57),
            "Goals": st.column_config.NumberColumn(width=58),
            "Assists": st.column_config.NumberColumn(width=62),
            "Average Rating": st.column_config.NumberColumn("Avg", width=59, format="%.2f", help="Average Rating"),
        },
        alt="Player appearances, goals, assists, and average match ratings in the selected season",
    )


def show_player_form(player, known_rosters, match_by_key, name):
    with st.card("Player Form", icon=":material/monitoring:"):
        measure = st.segmented_control(
            "Form Metric", ["Games Played", "Goals", "Assists", "Average Rating"], default="Games Played",
            wrap=True, required=True, key="player_form_metric",
        )
        played = player[player["Appearances"] > 0]
        appearances = set(played.index)
        if measure == "Games Played":
            values = pd.Series([int(key in appearances) for key in known_rosters], index=known_rosters, dtype="float64")
        else:
            values = played[measure]
        if not values.notna().any():
            st.caption(f"No Recorded {measure} for This Selection.")
            return

        chart_data = pd.DataFrame({
            "Match": [str(number + 1) for number in range(len(values))],
            "Date": [short_date(match_by_key.get(key)) for key in values.index],
            "Opponent": [match_by_key[key].opponent if key in match_by_key else "Unknown" for key in values.index],
            measure: values.to_numpy(),
            "Rolling Average": values.rolling(5, min_periods=1).mean().round(2).to_numpy(),
        })
        ceiling = {"Games Played": 1, "Average Rating": 10}.get(measure)
        y_axis = {"type": "value", "min": 0}
        if ceiling is not None:
            y_axis["max"] = ceiling
        st.echarts_chart(
            {
                "dataset": {"source": chart_data},
                "grid": {"left": 38, "right": 13, "top": 47, "bottom": 28},
                "legend": {"type": "scroll", "top": 0},
                "tooltip": {"trigger": "axis", "confine": True},
                "xAxis": {"type": "category", "axisLabel": {"hideOverlap": True}},
                "yAxis": y_axis,
                "series": [
                    {
                        "name": measure, "type": "bar", "barMaxWidth": 30,
                        "encode": {"x": "Match", "y": measure, "tooltip": ["Date", "Opponent", measure]},
                    },
                    {
                        "name": "Rolling Average", "type": "line", "showSymbol": len(values) == 1,
                        "lineStyle": {"width": 3},
                        "encode": {"x": "Match", "y": "Rolling Average", "tooltip": ["Rolling Average"]},
                    },
                ],
            },
            key="player_form_chart", height=248,
            alt=f"{name}: {measure} by match from oldest to newest, with a five-match rolling average",
        )
        context = ("1 = Played · 0 = No Recorded Appearance" if measure == "Games Played" else "Blank Bars Mean Unknown")
        st.caption(f"Oldest to Newest · Five-Match Rolling Average · {context}")


def show_team_record(played, known_rosters, match_by_key):
    def record_value(record, label):
        value = record[label]
        if value is None:
            return ""
        return f"{value:.2f}" if label == "Points Per Game" else str(value)

    with st.card("Team Record", icon=":material/groups:"):
        with_player = team_record(match_by_key[key] for key in played if key in match_by_key)
        without_player = team_record(
            match_by_key[key] for key in known_rosters if key not in played and key in match_by_key
        )
        st.caption("Final Scores Only · Win 2 · Draw 1 · Loss 0")
        labels = list(with_player)
        values = pd.DataFrame({"Metric": labels, "Played": [record_value(with_player, label) for label in labels],
                               "No App": [record_value(without_player, label) for label in labels]})
        st.dataframe(
            values, hide_index=True, height="auto", row_height=34,
            column_config={"Metric": st.column_config.TextColumn(width=137, pinned=True),
                           "Played": st.column_config.TextColumn(width=66),
                           "No App": st.column_config.TextColumn(width=86, help="No Recorded Appearance")},
            alt="Team results split by recorded player appearances, including goals for and against and points per game",
        )
        st.caption("No App means no recorded appearance in a match with lineup data.")


def show_match_log(player, match_by_key, *, key):
    with st.card("Matches Played", icon=":material/list_alt:"):
        log = player[player["Appearances"] > 0].iloc[::-1]
        if log.empty:
            st.caption("No Recorded Appearances.")
            return
        visible = paged(log, key=key, page_size=7)
        records = []
        for key, row in visible.iterrows():
            fixture = match_by_key.get(key)
            goals = "—" if pd.isna(row["Goals"]) else str(int(row["Goals"]))
            assists = "—" if pd.isna(row["Assists"]) else str(int(row["Assists"]))
            records.append({
                "Match": f"{short_date(fixture)} · {fixture.opponent if fixture else f'Fixture {key}'}",
                "Score": fixture.score_label if fixture and fixture.outcome else "—",
                "G / A": f"{goals} / {assists}",
                "Rating": row["Average Rating"],
            })
        st.dataframe(
            records, hide_index=True, height="auto", row_height=35,
            column_config={
                "Match": st.column_config.TextColumn(width=145, pinned=True),
                "Score": st.column_config.TextColumn(width=59),
                "G / A": st.column_config.TextColumn(width=57, help="Goals / Assists"),
                "Rating": st.column_config.NumberColumn(width=64, format="%.2f"),
            },
            alt="Played matches with the opponent, team score, individual contributions, and match rating",
        )


def show_player_breakdown(matches, names, fixtures):
    appearance_rows = matches[matches["Appearances"] > 0]
    options = sorted(appearance_rows["playerKey"].unique(), key=lambda key: names.get(key) or "")
    if not options:
        st.info("No Recorded Appearances for This Selection.")
        return
    player_key = st.selectbox(
        "Player", options, format_func=lambda key: names.get(key) or f"Player {key}", key="breakdown_player",
    )
    match_by_key = {fixture.keys[0]: fixture for fixture in fixtures if fixture.keys}
    order = {fixture.keys[0]: i for i, fixture in enumerate(reversed(fixtures)) if fixture.keys}

    def match_order(key):
        return order.get(key, len(fixtures)), key

    player = matches[matches["playerKey"] == player_key].set_index("fixtureKey")
    player = player.reindex(sorted(player.index, key=match_order))
    played = player[player["Appearances"] > 0]
    known_rosters = sorted(appearance_rows["fixtureKey"].unique(), key=match_order)
    totals = player_totals(played).loc[player_key]
    with st.grid(2, min_column_width=128, gap="small"):
        for metric in PLAYER_METRICS:
            value = totals[metric]
            display = "—" if pd.isna(value) else f"{value:.2f}" if metric == "Average Rating" else f"{int(value)}"
            st.metric(metric, display, border=True)
    section = st.segmented_control(
        "Player View", ["Form", "Team Record", "Match Log"], default="Form", required=True, key="player_view",
    )
    if section == "Form":
        show_player_form(player, known_rosters, match_by_key, names.get(player_key) or "Selected player")
    elif section == "Team Record":
        show_team_record(set(played.index), known_rosters, match_by_key)
    else:
        show_match_log(player, match_by_key, key=f"player_log_page_{player_key}")


def show_history(db):
    st.subheader("Player History", anchor=False)
    seasons, players, metrics, history = history_data(db, db.url)
    season_numbers = {row["seasonKey"]: row["seasonNo"] for row in seasons}
    season = st.selectbox(
        "Season", [None, *season_numbers], key="history_season",
        format_func=lambda key: "All Seasons" if key is None else f"Season {season_numbers[key]}",
    )
    filtered = [row for row in history if season is None or row["seasonKey"] == season]
    fixtures = fixture_catalog(db, db.url)
    matches = player_matches(filtered, metrics, fixtures)
    if matches.empty:
        st.info("No Published Player History for This Season.")
        return
    names = {row["playerKey"]: row["playerName"] for row in players}
    section = st.segmented_control(
        "History View", ["Leaderboard", "Player Breakdown"], default="Leaderboard", required=True, key="history_view",
    )
    if section == "Leaderboard":
        show_leaderboard(matches, names)
    else:
        show_player_breakdown(matches, names, fixtures)


def show_match_ratings(db):
    st.subheader("Match Ratings", anchor=False)
    context = db.context()
    if not context:
        st.info("Match Ratings Appear Once an Admin Loads a Fixture.")
        return
    st.write(fixture_label(context))
    if context["targets"]:
        st.dataframe(
            [{"Player": target["playerName"], "Average Rating": target["ratingAverage"], "Votes": target["ratingCount"]}
             for target in context["targets"]],
            hide_index=True, column_config={"Average Rating": st.column_config.NumberColumn(format="%.2f")},
            alt="Live average rating and vote count for each player in the active match",
        )


def show_dashboard(db):
    views = {
        "Fixtures": show_fixtures, "Division": show_division,
        "Player History": show_history, "Match Ratings": show_match_ratings,
    }
    section = st.segmented_control(
        "Dashboard View", list(views), default="Fixtures", required=True,
        label_visibility="collapsed", wrap=True, key="dashboard_view",
    )
    views[section](db)

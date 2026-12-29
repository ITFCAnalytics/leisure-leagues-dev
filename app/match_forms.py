"""Fixture-specific forms for guests and the signed-in admin."""

import streamlit as st

from app.dashboard import clear_dashboard_cache
from app.fixtures import fixture_label, is_played


def save_notice(message):
    clear_dashboard_cache(history=True)
    st.session_state["notice"] = message
    st.rerun()


def choose_fixture(fixtures, *, key, preferred=None):
    matches = {row["fixtureKey"]: row for row in fixtures}
    if not matches:
        st.info("No fixtures are available for this view.")
        return None
    keys = list(matches)
    return st.selectbox(
        "Fixture", keys, key=key, index=keys.index(preferred) if preferred in matches else 0,
        format_func=lambda fixture_key: fixture_label(matches[fixture_key]),
    )


def show_guest_ratings(db):
    context = db.context()
    if not context:
        st.info("An admin needs to load the next match before ratings can start.")
        return

    st.write(fixture_label(context))
    fixture = context["fixtureKey"]
    players = {row["playerName"]: row for row in context["players"]}
    targets = context["targets"]
    if not targets:
        st.info("This fixture has no players to rate yet.")
        return

    version = context["matchVersion"]
    form_scope = f"{fixture}_{version}"
    normal, redo = st.tabs(["New Ballot", "Redo a Ballot"])
    with normal:
        available = [name for name, player in players.items() if player["ballotId"] is None]
        if not available:
            st.info("Everyone on this fixture has submitted a ballot.")
        else:
            fresh = st.session_state.pop("fresh_ballot", None)
            preselect = fresh is not None and fresh[0] == form_scope and fresh[1] in available
            revision = st.session_state.get("ballot_revision", 0)
            rater = st.selectbox(
                "Your Name", available, index=available.index(fresh[1]) if preselect else None,
                key=f"rater_{form_scope}_{revision}",
            )
            if rater is not None:
                st.caption("Give every player who played a whole-number rating from 1 to 10, including yourself if you played.")
                # Scope widget IDs to the current load so a stale browser form
                # cannot submit a ballot for the next roster.
                ballot_scope = f"{form_scope}_{rater}_{revision}"
                with st.form(f"ballot_{ballot_scope}", enter_to_submit=False):
                    ballot = [{
                        "playerName": target["playerName"],
                        "rating": st.number_input(
                            target["playerName"], min_value=1, max_value=10, step=1, value=None,
                            placeholder="1–10", key=f"score_{ballot_scope}_{target['playerName']}",
                        ),
                    } for target in targets]
                    submitted = st.form_submit_button("Submit Ratings", type="primary", width="stretch")
                if submitted:
                    if any(type(row["rating"]) is not int or not 1 <= row["rating"] <= 10 for row in ballot):
                        st.error("Enter a whole-number rating from 1 to 10 for every player.")
                    else:
                        db.rpc("submit_ratings", p_fixture_key=fixture, p_rater_name=rater,
                               p_match_version=version, p_ratings=ballot)
                        save_notice(f"Ratings saved for {rater}.")

    with redo:
        completed = [name for name, player in players.items() if player["ballotId"] is not None]
        if not completed:
            st.info("There are no completed ballots to redo for this fixture.")
            return
        rater = st.selectbox("Submitted Name", completed, index=None, key=f"redo_{form_scope}")
        if rater is None:
            return
        ballot_id = players[rater]["ballotId"]
        with st.form(f"redo_{form_scope}_{rater}_{ballot_id}", enter_to_submit=False):
            confirmed = st.checkbox("Remove this ballot from the current results. A copy will stay in the ratings archive.")
            reset = st.form_submit_button("Delete Ballot and Start Over", width="stretch")
        if reset and not confirmed:
            st.error("Confirm that you want to delete the ballot first.")
        elif reset:
            db.rpc("reset_ratings", p_fixture_key=fixture, p_rater_name=rater,
                   p_match_version=version, p_ballot_id=ballot_id)
            st.session_state["fresh_ballot"] = (form_scope, rater)
            st.session_state["ballot_revision"] = st.session_state.get("ballot_revision", 0) + 1
            save_notice(f"Active ballot removed for {rater}. Open the New Ballot tab to submit again.")


def show_admin_match(db):
    st.subheader("Match Information")
    context = db.context()
    fixtures = db.fixtures()
    preferred = next((row["fixtureKey"] for row in fixtures if is_played(row)), None)
    fixture = choose_fixture(fixtures, key="admin_fixture", preferred=preferred)
    if fixture is None:
        return

    same_fixture = context is not None and context["fixtureKey"] == fixture
    current = {row["playerName"]: row for row in context["players"]} if same_fixture else {}
    revision = context["matchVersion"] if context else None
    scope = f"{fixture}_{revision}"
    if context:
        completed = [row["playerName"] for row in context["players"] if row["ballotId"] is not None]
        outstanding = [row["playerName"] for row in context["players"] if row["ballotId"] is None]
        st.write(f"Active match · {fixture_label(context)} · {len(completed)}/{len(context['players'])} submitted")
        with st.expander("Ballot Progress"):
            st.write("Submitted · " + (", ".join(completed) or "None"))
            st.write("Outstanding · " + (", ".join(outstanding) or "None"))

    with st.expander("Add a Player"):
        with st.form(f"new_player_{fixture}", clear_on_submit=False, enter_to_submit=False):
            new_name = st.text_input("Player Name", max_chars=100)
            add = st.form_submit_button("Add Player", width="stretch")
        if add and new_name.strip():
            player_name = db.rpc("admin_add_player", p_player_name=new_name)
            save_notice(f"{player_name} is available in the player list.")
        elif add:
            st.error("Enter the player's name.")

    names = [row["playerName"] for row in db.players() if row["playerName"]]
    seasons = {row["seasonKey"]: row["seasonNo"] for row in db.seasons()}
    if not seasons:
        st.info("Add a season in Supabase before preparing this fixture.")
        return
    selected = st.multiselect(
        "Participants", names, default=[name for name in current if name in names], key=f"roster_{scope}",
        help="Include players and spectators. Both can submit ratings for this fixture.",
    )
    with st.form(f"match_info_{scope}_{','.join(map(str, selected))}", enter_to_submit=False):
        existing_season = context["seasonKey"] if same_fixture else None
        season = st.selectbox(
            "Season", list(seasons), index=list(seasons).index(existing_season) if existing_season in seasons else None,
            format_func=lambda key: f"Season {seasons[key]}", key=f"season_{scope}",
        )
        st.caption("Leave goals or assists blank when unknown. Enter 0 if you know the player had none.")
        roster = []
        for name in selected:
            prior = current.get(name, {})
            with st.container(border=True):
                st.markdown(f"**{name}**")
                spectator = st.checkbox("Spectator", value=prior.get("spectatorFlag", False), key=f"spectator_{scope}_{name}")
                with st.grid(2, min_column_width=100, gap="small"):
                    goals = st.number_input("Goals", min_value=0, step=1, value=prior.get("playerGoals"), key=f"goals_{scope}_{name}")
                    assists = st.number_input("Assists", min_value=0, step=1, value=prior.get("playerAssists"), key=f"assists_{scope}_{name}")
                roster.append({"playerName": name, "spectatorFlag": spectator, "playerGoals": goals, "playerAssists": assists})
        confirmed = not context or st.checkbox(
            "Clear the active roster and ballots before loading this match. The vote archive and fact history will be kept."
        )
        save = st.form_submit_button("Load Match and Open Ratings", type="primary", width="stretch")
    if save:
        if season is None or not any(not row["spectatorFlag"] for row in roster):
            st.error("Choose a season and include at least one player who played.")
        elif any(row["spectatorFlag"] and (row["playerGoals"] or row["playerAssists"]) for row in roster):
            st.error("Clear goals and assists for spectators before saving.")
        elif not confirmed:
            st.error("Confirm the staging reset before loading the match.")
        else:
            db.rpc("admin_load_match", p_fixture_key=fixture, p_season_key=season,
                   p_players=roster, p_expected_version=revision)
            save_notice("Match information saved. Guests can now submit ratings.")

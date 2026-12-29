"""Server-only access to the Supabase Data API and ratings RPCs."""

import requests

from scripts.supabase_config import supabase_config


class DataError(RuntimeError):
    """An error safe to show in the app."""


class RatingsSetupPending(DataError):
    """The project is missing an object from the ratings setup SQL."""


class Database:
    def __enter__(self):
        try:
            self.url, headers = supabase_config()
        except ValueError:
            raise DataError("Check SUPABASE_URL and SUPABASE_SECRET_KEY in Streamlit Secrets or environment/.env.") from None
        self.session = requests.Session()
        self.session.headers.update(headers)
        self.session.headers.update({"Accept-Profile": "public", "Content-Profile": "public"})
        return self

    def __exit__(self, *_):
        self.session.close()

    def _request(self, method, path, **options):
        try:
            response = self.session.request(
                method, f"{self.url}/{path}", timeout=(10, 30), allow_redirects=False, **options,
            )
        except requests.RequestException:
            raise DataError("Could not reach Supabase. Reload to check the latest saved state.") from None

        try:
            payload = response.json()
        except ValueError:
            raise DataError(f"Supabase returned an unexpected response (HTTP {response.status_code}).") from None

        if 200 <= response.status_code < 300:
            return payload

        code = payload.get("code") if isinstance(payload, dict) else None
        if code in {"PGRST202", "PGRST205"} and path.startswith(("rpc/", "app.")):
            raise RatingsSetupPending("Ratings setup is pending. Install the staging SQL in supabaseSchema on this project.")
        if code == "P0001" and path.startswith("rpc/"):
            # These are the validation messages raised by this app's SQL functions.
            raise DataError(payload.get("message") or "The database rejected the change.")
        raise DataError(f"Supabase could not complete the request ({code or response.status_code}).")

    def rows(self, table, select, order, **filters):
        """Read a stable, ordered result past the Data API's per-request row cap."""
        rows = []
        while True:
            page = self._request("GET", table, params={
                "select": select, "order": order, "limit": 500, "offset": len(rows), **filters,
            })
            if not page:
                return rows
            rows.extend(page)

    def rpc(self, name, **parameters):
        return self._request("POST", f"rpc/{name}", json=parameters)

    def fixtures(self):
        return self.rows(
            "dim.Fixtures", "fixtureKey,fixtureDateTime,fixtureName,fixtureStatus,fixtureScore",
            "fixtureDateTime.desc.nullslast,fixtureKey.desc",
        )

    def scraped_fixtures(self):
        return self.rows(
            "stg.Fixtures", "fixtureId,fixtureDateTime,fixtureStatus,homeTeam,awayTeam,homeScore,awayScore,createdAt",
            "fixtureId.asc",
        )

    def players(self):
        return self.rows("dim.Players", "playerKey,playerName", "playerName.asc,playerKey.asc")

    def seasons(self):
        return self.rows("dim.Season", "seasonKey,seasonNo", "seasonNo.desc,seasonKey.desc")

    def history(self, **filters):
        columns = "ratingsId,playerKey,fixtureKey,seasonKey,metricKey,metricValue"
        try:
            return self.rows("app.MatchHistoryCurrent", columns, "ratingsId.asc", **filters)
        except RatingsSetupPending:
            # Before the SQL is installed the fact table only has legacy rows.
            return self.rows("fact.MatchHistory", columns, "ratingsId.asc", **filters)

    def context(self):
        return self.rpc("get_rating_context")

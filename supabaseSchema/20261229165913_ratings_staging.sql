-- Run once as the database owner on the original, names-only staging schema.
-- Installation clears no data. Loading a match is the explicit staging reset.
BEGIN;

LOCK TABLE public."stg.MatchInfo", public."stg.Ratings" IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public."stg.MatchInfo")
       OR EXISTS (SELECT 1 FROM public."stg.Ratings") THEN
        RAISE EXCEPTION 'Existing staging rows have no fixture context. Preserve them and resolve which match they belong to before installing.';
    END IF;
END;
$$;

CREATE SCHEMA ratings_private;
REVOKE ALL ON SCHEMA ratings_private FROM PUBLIC, anon, authenticated;
GRANT USAGE ON SCHEMA ratings_private TO service_role;

-- The staging tables are a work area for exactly one fixture and season.
CREATE TABLE public."app.ActiveMatch" (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    "fixtureKey" integer NOT NULL REFERENCES public."dim.Fixtures" ("fixtureKey"),
    "seasonKey" bigint NOT NULL REFERENCES public."dim.Season" ("seasonKey"),
    "matchVersion" bigint NOT NULL CHECK ("matchVersion" > 0)
);

-- Keep every future score, including scores replaced by redo. The source ID
-- is copied rather than referencing staging, which is cleared at match load.
CREATE TABLE public."app.RatingsArchive" (
    "sourceRatingId" bigint PRIMARY KEY,
    "fixtureKey" integer NOT NULL REFERENCES public."dim.Fixtures" ("fixtureKey"),
    "seasonKey" bigint NOT NULL REFERENCES public."dim.Season" ("seasonKey"),
    "matchVersion" bigint NOT NULL,
    "playerRated" text NOT NULL,
    "playerRatedBy" text NOT NULL,
    rating smallint NOT NULL CHECK (rating BETWEEN 1 AND 10),
    "createdAt" timestamptz NOT NULL,
    "redoneAt" timestamptz
);

-- The existing staging columns and identity IDs stay as they are.
ALTER TABLE public."stg.MatchInfo"
    ADD CONSTRAINT "ratings_valid_participant" CHECK (
        "playerName" IS NOT NULL AND btrim("playerName") <> '' AND "spectatorFlag" IS NOT NULL
        AND "playerGoals" >= 0 AND "playerAssists" >= 0
        AND (NOT "spectatorFlag" OR (coalesce("playerGoals", 0) = 0 AND coalesce("playerAssists", 0) = 0))
    );
ALTER TABLE public."stg.Ratings"
    ADD CONSTRAINT "ratings_valid_vote" CHECK (
        "playerRated" IS NOT NULL AND btrim("playerRated") <> ''
        AND "playerRatedBy" IS NOT NULL AND btrim("playerRatedBy") <> ''
        AND rating IS NOT NULL AND rating BETWEEN 1 AND 10
    );

CREATE UNIQUE INDEX ratings_player_name_uidx
    ON public."dim.Players" (lower(btrim("playerName")));
CREATE UNIQUE INDEX ratings_match_name_uidx
    ON public."stg.MatchInfo" ("playerName");
CREATE UNIQUE INDEX ratings_rater_target_uidx
    ON public."stg.Ratings" ("playerRatedBy", "playerRated");

-- Each publication appends a complete set of metrics for one fixture.
-- Backfilled rows retain a NULL snapshot ID and are never rewritten.
CREATE SEQUENCE ratings_private.match_snapshot_id;
ALTER TABLE public."fact.MatchHistory" ADD COLUMN "snapshotId" bigint;
CREATE INDEX ratings_history_snapshot_idx
    ON public."fact.MatchHistory" ("fixtureKey", "snapshotId" DESC)
    WHERE "snapshotId" IS NOT NULL;

CREATE VIEW public."app.MatchHistoryCurrent" WITH (security_invoker = true) AS
WITH latest AS (
    SELECT "fixtureKey", max("snapshotId") AS id
    FROM public."fact.MatchHistory"
    WHERE "snapshotId" IS NOT NULL
    GROUP BY "fixtureKey"
)
SELECT h."ratingsId", h."fixtureKey", h."seasonKey", h."playerKey", h."metricKey", h."metricValue"
FROM public."fact.MatchHistory" AS h
LEFT JOIN latest AS l USING ("fixtureKey")
WHERE h."snapshotId" IS NOT DISTINCT FROM l.id;

-- All app mutations take the same transaction lock before reading or changing
-- staging so a ballot, redo, or match switch cannot interleave.
CREATE FUNCTION ratings_private.lock_match()
RETURNS void LANGUAGE sql SECURITY INVOKER SET search_path = '' AS $$
    SELECT pg_advisory_xact_lock(492031, 0);
$$;

CREATE FUNCTION ratings_private.append_match_snapshot()
RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    active public."app.ActiveMatch"%ROWTYPE;
    snapshot_id bigint;
BEGIN
    SELECT * INTO STRICT active FROM public."app.ActiveMatch" WHERE singleton;
    IF EXISTS (
        SELECT required.name
        FROM (VALUES ('Appearance'), ('Goals'), ('Assists'), ('Rating')) AS required(name)
        LEFT JOIN public."dim.Metrics" AS m ON m."metricName" = required.name
        GROUP BY required.name HAVING count(m."metricKey") <> 1
    ) THEN
        RAISE EXCEPTION 'Define one Appearance, Goals, Assists and Rating metric in dim.Metrics.';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public."stg.MatchInfo" AS m
        LEFT JOIN public."dim.Players" AS p ON lower(btrim(p."playerName")) = lower(btrim(m."playerName"))
        WHERE NOT m."spectatorFlag" AND p."playerKey" IS NULL
    ) THEN
        RAISE EXCEPTION 'A played participant is missing from dim.Players.';
    END IF;

    snapshot_id := nextval('ratings_private.match_snapshot_id'::regclass);
    WITH averages AS (
        SELECT "playerRated", avg(rating)::double precision AS score
        FROM public."stg.Ratings"
        GROUP BY "playerRated"
    )
    INSERT INTO public."fact.MatchHistory"
        ("fixtureKey", "seasonKey", "playerKey", "metricKey", "metricValue", "snapshotId")
    SELECT f."fixtureKey", s."seasonKey", p."playerKey", d."metricKey", metric.value, snapshot_id
    FROM public."stg.MatchInfo" AS m
    JOIN public."dim.Players" AS p ON lower(btrim(p."playerName")) = lower(btrim(m."playerName"))
    JOIN public."dim.Fixtures" AS f ON f."fixtureKey" = active."fixtureKey"
    JOIN public."dim.Season" AS s ON s."seasonKey" = active."seasonKey"
    LEFT JOIN averages AS a ON a."playerRated" = m."playerName"
    CROSS JOIN LATERAL (VALUES
        ('Appearance', 1::double precision),
        ('Goals', m."playerGoals"::double precision),
        ('Assists', m."playerAssists"::double precision),
        ('Rating', a.score)
    ) AS metric(name, value)
    JOIN public."dim.Metrics" AS d ON d."metricName" = metric.name
    WHERE NOT m."spectatorFlag";
END;
$$;

-- A submit sends one multi-row INSERT, so the trigger archives the rows and
-- appends a single fact snapshot. Redo marks the old archive rows and publishes
-- the new averages. TRUNCATE changes neither archive rows nor prior snapshots.
CREATE FUNCTION ratings_private.publish_ratings_change()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    active public."app.ActiveMatch"%ROWTYPE;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM changed_ratings) THEN
        RETURN NULL;
    END IF;
    SELECT * INTO STRICT active FROM public."app.ActiveMatch" WHERE singleton;

    IF TG_OP = 'INSERT' THEN
        INSERT INTO public."app.RatingsArchive" (
            "sourceRatingId", "fixtureKey", "seasonKey", "matchVersion",
            "playerRated", "playerRatedBy", rating, "createdAt"
        )
        SELECT r."ratingsId", active."fixtureKey", active."seasonKey", active."matchVersion",
            r."playerRated", r."playerRatedBy", r.rating, r."createdAt"
        FROM changed_ratings AS r;
    ELSE
        UPDATE public."app.RatingsArchive" AS a
        SET "redoneAt" = clock_timestamp()
        FROM changed_ratings AS r
        WHERE a."sourceRatingId" = r."ratingsId";
    END IF;

    PERFORM ratings_private.append_match_snapshot();
    RETURN NULL;
END;
$$;

CREATE TRIGGER ratings_after_insert
    AFTER INSERT ON public."stg.Ratings"
    REFERENCING NEW TABLE AS changed_ratings
    FOR EACH STATEMENT EXECUTE FUNCTION ratings_private.publish_ratings_change();
CREATE TRIGGER ratings_after_delete
    AFTER DELETE ON public."stg.Ratings"
    REFERENCING OLD TABLE AS changed_ratings
    FOR EACH STATEMENT EXECUTE FUNCTION ratings_private.publish_ratings_change();

CREATE FUNCTION public.get_rating_context()
RETURNS jsonb LANGUAGE sql STABLE SECURITY INVOKER SET search_path = '' AS $$
    WITH submitted AS (
        SELECT "playerRatedBy", min("ratingsId") AS ballot
        FROM public."stg.Ratings"
        GROUP BY "playerRatedBy"
    ), tallies AS (
        SELECT "playerRated", avg(rating) AS mean, count(*) AS votes
        FROM public."stg.Ratings"
        GROUP BY "playerRated"
    )
    SELECT jsonb_build_object(
        'fixtureKey', f."fixtureKey", 'fixtureName', f."fixtureName",
        'fixtureDateTime', f."fixtureDateTime", 'fixtureScore', f."fixtureScore",
        'seasonKey', a."seasonKey", 'matchVersion', a."matchVersion",
        'players', (
            SELECT coalesce(jsonb_agg(jsonb_build_object(
                'playerName', m."playerName", 'spectatorFlag', m."spectatorFlag",
                'playerGoals', m."playerGoals", 'playerAssists', m."playerAssists",
                'ballotId', sub.ballot
            ) ORDER BY m."playerName"), '[]'::jsonb)
            FROM public."stg.MatchInfo" AS m
            LEFT JOIN submitted AS sub ON sub."playerRatedBy" = m."playerName"
        ),
        'targets', (
            SELECT coalesce(jsonb_agg(jsonb_build_object(
                'playerName', m."playerName", 'ratingAverage', t.mean, 'ratingCount', coalesce(t.votes, 0)
            ) ORDER BY m."playerName"), '[]'::jsonb)
            FROM public."stg.MatchInfo" AS m
            LEFT JOIN tallies AS t ON t."playerRated" = m."playerName"
            WHERE NOT m."spectatorFlag"
        )
    )
    FROM public."app.ActiveMatch" AS a
    JOIN public."dim.Fixtures" AS f USING ("fixtureKey")
    WHERE a.singleton;
$$;

CREATE FUNCTION public.admin_load_match(
    p_fixture_key integer, p_season_key bigint, p_players jsonb, p_expected_version bigint
)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    old_version bigint;
BEGIN
    PERFORM ratings_private.lock_match();
    SELECT "matchVersion" INTO old_version FROM public."app.ActiveMatch" WHERE singleton;
    IF old_version IS DISTINCT FROM p_expected_version THEN
        RAISE EXCEPTION 'The active match changed. Reload before saving.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public."dim.Fixtures" WHERE "fixtureKey" = p_fixture_key)
       OR NOT EXISTS (SELECT 1 FROM public."dim.Season" WHERE "seasonKey" = p_season_key) THEN
        RAISE EXCEPTION 'Choose an existing fixture and season.';
    END IF;
    IF jsonb_typeof(p_players) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'Enter a roster before loading the match.';
    END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_array_elements(p_players) AS e(entry)
        WHERE jsonb_typeof(entry->'playerName') IS DISTINCT FROM 'string'
           OR btrim(entry->>'playerName') = ''
           OR jsonb_typeof(entry->'spectatorFlag') IS DISTINCT FROM 'boolean'
           OR (entry ? 'playerGoals' AND entry->'playerGoals' <> 'null'::jsonb
               AND (jsonb_typeof(entry->'playerGoals') <> 'number' OR entry->>'playerGoals' !~ '^[0-9]+$'))
           OR (entry ? 'playerAssists' AND entry->'playerAssists' <> 'null'::jsonb
               AND (jsonb_typeof(entry->'playerAssists') <> 'number' OR entry->>'playerAssists' !~ '^[0-9]+$'))
    ) THEN
        RAISE EXCEPTION 'Each participant needs a name and spectator status. Goals and assists must be nonnegative integers or blank.';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM jsonb_to_recordset(p_players) AS x("playerName" text)
        LEFT JOIN public."dim.Players" AS p ON lower(btrim(p."playerName")) = lower(btrim(x."playerName"))
        GROUP BY lower(btrim(x."playerName"))
        HAVING count(*) <> 1 OR count(p."playerKey") <> 1
    ) THEN
        RAISE EXCEPTION 'Participant names must be unique and present in dim.Players.';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM jsonb_to_recordset(p_players) AS x("spectatorFlag" boolean)
        WHERE NOT x."spectatorFlag"
    ) THEN
        RAISE EXCEPTION 'Include at least one player who played.';
    END IF;

    -- CONTINUE IDENTITY keeps the source ID unique in the permanent archive.
    -- Any error below rolls back both the truncate and the replacement.
    TRUNCATE TABLE public."stg.MatchInfo", public."stg.Ratings" CONTINUE IDENTITY;
    INSERT INTO public."app.ActiveMatch" ("fixtureKey", "seasonKey", "matchVersion")
    VALUES (p_fixture_key, p_season_key, coalesce(old_version, 0) + 1)
    ON CONFLICT (singleton) DO UPDATE SET "fixtureKey" = EXCLUDED."fixtureKey",
        "seasonKey" = EXCLUDED."seasonKey", "matchVersion" = EXCLUDED."matchVersion";
    INSERT INTO public."stg.MatchInfo" ("playerName", "spectatorFlag", "playerGoals", "playerAssists")
    SELECT p."playerName", x."spectatorFlag", x."playerGoals", x."playerAssists"
    FROM jsonb_to_recordset(p_players)
        AS x("playerName" text, "spectatorFlag" boolean, "playerGoals" integer, "playerAssists" integer)
    JOIN public."dim.Players" AS p ON lower(btrim(p."playerName")) = lower(btrim(x."playerName"));

    -- Publish the admin-entered stats even if nobody votes before the next match.
    PERFORM ratings_private.append_match_snapshot();
    RETURN public.get_rating_context();
END;
$$;

CREATE FUNCTION public.submit_ratings(
    p_fixture_key integer, p_match_version bigint, p_rater_name text, p_ratings jsonb
)
RETURNS integer LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    expected integer;
BEGIN
    PERFORM ratings_private.lock_match();
    IF NOT EXISTS (
        SELECT 1 FROM public."app.ActiveMatch"
        WHERE singleton AND "fixtureKey" = p_fixture_key AND "matchVersion" = p_match_version
    ) THEN RAISE EXCEPTION 'The active match changed. Reload the rating form.'; END IF;
    IF NOT EXISTS (SELECT 1 FROM public."stg.MatchInfo" WHERE "playerName" = p_rater_name) THEN
        RAISE EXCEPTION 'Choose a participant from this match.';
    END IF;
    IF EXISTS (SELECT 1 FROM public."stg.Ratings" WHERE "playerRatedBy" = p_rater_name) THEN
        RAISE EXCEPTION 'That name has already submitted. Use Redo a ballot.';
    END IF;
    IF jsonb_typeof(p_ratings) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'Submit a complete ballot.';
    END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_array_elements(p_ratings) AS e(entry)
        WHERE jsonb_typeof(entry->'playerName') IS DISTINCT FROM 'string'
           OR jsonb_typeof(entry->'rating') IS DISTINCT FROM 'number'
           OR entry->>'rating' !~ '^(10|[1-9])$'
    ) THEN RAISE EXCEPTION 'Ratings must be whole numbers from 1 to 10.'; END IF;

    SELECT count(*) INTO expected FROM public."stg.MatchInfo" WHERE NOT "spectatorFlag";
    IF expected = 0 OR jsonb_array_length(p_ratings) <> expected OR EXISTS (
        SELECT 1 FROM jsonb_to_recordset(p_ratings) AS x("playerName" text)
        LEFT JOIN public."stg.MatchInfo" AS m
            ON m."playerName" = x."playerName" AND NOT m."spectatorFlag"
        GROUP BY x."playerName"
        HAVING count(*) <> 1 OR count(m."playerName") <> 1
    ) THEN RAISE EXCEPTION 'Rate each player who played exactly once, including yourself if you played.'; END IF;

    INSERT INTO public."stg.Ratings" ("playerRated", "playerRatedBy", rating)
    SELECT x."playerName", p_rater_name, x.rating
    FROM jsonb_to_recordset(p_ratings) AS x("playerName" text, rating smallint);
    RETURN expected;
END;
$$;

CREATE FUNCTION public.reset_ratings(
    p_fixture_key integer, p_match_version bigint, p_rater_name text, p_ballot_id bigint
)
RETURNS integer LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    current_ballot bigint;
    removed integer;
BEGIN
    PERFORM ratings_private.lock_match();
    IF NOT EXISTS (
        SELECT 1 FROM public."app.ActiveMatch"
        WHERE singleton AND "fixtureKey" = p_fixture_key AND "matchVersion" = p_match_version
    ) THEN RAISE EXCEPTION 'The active match changed. Reload before redoing a ballot.'; END IF;
    SELECT min("ratingsId") INTO current_ballot
    FROM public."stg.Ratings" WHERE "playerRatedBy" = p_rater_name;
    IF current_ballot IS NULL OR current_ballot IS DISTINCT FROM p_ballot_id THEN
        RAISE EXCEPTION 'That ballot changed. Select it again.';
    END IF;
    DELETE FROM public."stg.Ratings" WHERE "playerRatedBy" = p_rater_name;
    GET DIAGNOSTICS removed = ROW_COUNT;
    RETURN removed;
END;
$$;

CREATE FUNCTION public.admin_add_player(p_player_name text)
RETURNS text LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    saved_name text;
BEGIN
    IF p_player_name IS NULL OR btrim(p_player_name) = '' THEN RAISE EXCEPTION 'Enter a player name.'; END IF;
    INSERT INTO public."dim.Players" AS p ("playerName") VALUES (btrim(p_player_name))
    ON CONFLICT ((lower(btrim("playerName")))) DO UPDATE SET "playerName" = p."playerName"
    RETURNING "playerName" INTO saved_name;
    RETURN saved_name;
END;
$$;

-- Restrict the public endpoints to the app's server role.
REVOKE ALL ON FUNCTION public.get_rating_context(),
    public.admin_load_match(integer,bigint,jsonb,bigint),
    public.submit_ratings(integer,bigint,text,jsonb), public.reset_ratings(integer,bigint,text,bigint),
    public.admin_add_player(text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.get_rating_context(),
    public.admin_load_match(integer,bigint,jsonb,bigint),
    public.submit_ratings(integer,bigint,text,jsonb), public.reset_ratings(integer,bigint,text,bigint),
    public.admin_add_player(text) TO service_role;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ratings_private FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA ratings_private TO service_role;
GRANT USAGE ON SEQUENCE ratings_private.match_snapshot_id TO service_role;

ALTER TABLE public."app.ActiveMatch" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."app.RatingsArchive" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."stg.MatchInfo" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."stg.Ratings" ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public."app.ActiveMatch", public."app.RatingsArchive", public."app.MatchHistoryCurrent",
    public."stg.MatchInfo", public."stg.Ratings" FROM PUBLIC, anon, authenticated;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public."dim.Players", public."stg.Division", public."stg.Fixtures"
    FROM PUBLIC, anon, authenticated;

GRANT SELECT, INSERT, UPDATE ON public."app.ActiveMatch" TO service_role;
GRANT SELECT, INSERT, UPDATE ("redoneAt") ON public."app.RatingsArchive" TO service_role;
GRANT SELECT, INSERT, TRUNCATE ON public."stg.MatchInfo" TO service_role;
GRANT SELECT, INSERT, DELETE, TRUNCATE ON public."stg.Ratings" TO service_role;
GRANT SELECT, INSERT, UPDATE ON public."dim.Players" TO service_role;
GRANT SELECT ON public."dim.Fixtures", public."dim.Season", public."dim.Metrics",
    public."app.MatchHistoryCurrent" TO service_role;
GRANT SELECT, INSERT ON public."fact.MatchHistory" TO service_role;

-- CSV imports can leave identity sequences behind their imported IDs. Advance
-- only a lagging sequence, in this transaction, without changing imported rows.
LOCK TABLE public."dim.Players", public."fact.MatchHistory" IN SHARE ROW EXCLUSIVE MODE;
DO $$
DECLARE
    t record;
    seq regclass;
    highest bigint;
BEGIN
    FOR t IN SELECT * FROM (
        VALUES ('dim.Players', 'playerKey'), ('fact.MatchHistory', 'ratingsId'),
               ('stg.MatchInfo', 'matchInfoId'), ('stg.Ratings', 'ratingsId')
    ) AS items(table_name, column_name)
    LOOP
        seq := pg_get_serial_sequence(format('public.%I', t.table_name), t.column_name)::regclass;
        IF seq IS NOT NULL THEN
            EXECUTE format('GRANT USAGE ON SEQUENCE %s TO service_role', seq);
            EXECUTE format('SELECT max(%I) FROM public.%I', t.column_name, t.table_name) INTO highest;
            IF highest >= coalesce(pg_sequence_last_value(seq), 0) THEN
                EXECUTE format('ALTER SEQUENCE %s RESTART WITH %s', seq, highest + 1);
            END IF;
        END IF;
    END LOOP;
END;
$$;

NOTIFY pgrst, 'reload schema';
COMMIT;

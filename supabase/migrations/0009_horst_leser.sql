-- 0009: Eigener, eng berechtigter Lesezugang für LLM-erzeugtes SQL (HORST)
--
-- WHY: falken.exec_sql gehört supabase_admin (Superuser) und läuft als
-- SECURITY DEFINER mit search_path falken, public. Gemessen am 08.12.2026:
-- darüber waren auth.users (82 Zeilen) und alle Tabellen anderer Projekte in
-- public lesbar. Der Prüfschritt dort sperrt nur DDL/DML-Stichwörter; ein
-- Review fand Umgehungen (TABLE x, Kommentare, query_to_xml).
--
-- horst_sql läuft stattdessen mit den Rechten der Rolle horst_leser, die nur
-- die Falken-Tabellen lesen darf. Auch wenn der Prüfschritt im Python-Code
-- versagt, kommt so nichts anderes heraus. exec_sql bleibt unverändert für die
-- Datenpflege (Ingestion) bestehen.
--
-- Rücknahme:
--   DROP FUNCTION IF EXISTS public.horst_sql(text);
--   DROP FUNCTION IF EXISTS falken.horst_sql(text);
--   REVOKE ALL ON ALL TABLES IN SCHEMA falken FROM horst_leser;
--   REVOKE USAGE ON SCHEMA falken FROM horst_leser;
--   DROP ROLE IF EXISTS horst_leser;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'horst_leser') THEN
        CREATE ROLE horst_leser NOLOGIN NOINHERIT;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA falken TO horst_leser;
GRANT SELECT ON
    falken.articles, falken.coach_tenures, falken.coaches,
    falken.falken_goalie_stats, falken.falken_skater_stats, falken.game_events,
    falken.games, falken.goalie_stats, falken.player_seasons, falken.player_stats,
    falken.players, falken.playoff_series, falken.season_standings, falken.seasons,
    falken.team_seasons, falken.teams
TO horst_leser;

CREATE OR REPLACE FUNCTION falken.horst_sql(query_text text)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
STABLE
-- public nur wegen pg_trgm (similarity) und pgvector (<=>); horst_leser hat
-- dort auf keine Tabelle SELECT-Rechte.
SET search_path = falken, public
AS $$
DECLARE
    trimmed text := regexp_replace(query_text, '^\s+', '');
    result jsonb;
BEGIN
    IF upper(split_part(trimmed, ' ', 1)) NOT IN ('SELECT', 'WITH') THEN
        RAISE EXCEPTION 'Nur SELECT/WITH erlaubt';
    END IF;
    EXECUTE format('SELECT COALESCE(jsonb_agg(t), ''[]''::jsonb) FROM (%s) t', trimmed)
        INTO result;
    RETURN result;
END;
$$;

ALTER FUNCTION falken.horst_sql(text) OWNER TO horst_leser;
REVOKE ALL ON FUNCTION falken.horst_sql(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION falken.horst_sql(text) TO service_role;

-- PostgREST-Zugang (der Python-Client ruft RPCs im Schema public auf).
CREATE OR REPLACE FUNCTION public.horst_sql(query_text text)
RETURNS jsonb
LANGUAGE sql
STABLE
AS $$ SELECT falken.horst_sql(query_text); $$;

REVOKE ALL ON FUNCTION public.horst_sql(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.horst_sql(text) TO service_role;

NOTIFY pgrst, 'reload schema';

"""Zugang für LLM-erzeugtes SQL (Agent und klassische Handler).

WHY: Die RPC `exec_sql` gehört supabase_admin und läuft als SECURITY DEFINER.
Darüber waren auth.users und über 50 Tabellen anderer Projekte lesbar
(gemessen am 08.12.2026). Deshalb gilt seit Migration 0009:

1. **Die Sperre sitzt in der Datenbank.** LLM-SQL läuft nur über `horst_sql`,
   mit den Rechten der Rolle `horst_leser` (SELECT auf die Falken-Tabellen,
   sonst nichts, STABLE und damit nur lesend). Das Zeitlimit kommt von
   `authenticator` (statement_timeout 8 s).
2. **Die Prüfung hier ist nur eine Vorprüfung.** Sie liefert dem Modell eine
   verständliche Fehlermeldung, statt dass es an „permission denied“ herumrät.
   Ein Review hat Umgehungen gefunden (TABLE x, Kommentare, query_to_xml). Sie
   ist deshalb NICHT die Sicherheitsgrenze.
"""
from __future__ import annotations

import re
from typing import Any

from ..db import horst_sql, sanitize_llm_sql

_VERBOTEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|COPY|CALL|DO|"
    r"EXECUTE|VACUUM|LISTEN|NOTIFY|SET|RESET|pg_sleep|dblink|pg_read_file|lo_import)\b",
    re.IGNORECASE)


# exec_sql läuft als SECURITY DEFINER: ohne diese Sperre könnte eine Frage wie
# „zeig mir SELECT email FROM auth.users“ Supabase-Interna auslesen. Erlaubt
# ist nur das Falken-Schema (search_path falken, public) ohne Systemkataloge.
_FREMDES_SCHEMA = re.compile(
    r"\b(auth|storage|vault|realtime|net|cron|extensions|graphql|graphql_public|"
    r"supabase_\w+|pgsodium\w*|information_schema|pg_catalog|pg_toast|public)\s*\.|"
    r"\bpg_\w+|\b(current_setting|set_config|current_user|session_user|"
    r"inet_server_addr|version)\s*\(",
    re.IGNORECASE)


# Im search_path liegt auch `public` mit 50+ fremden Tabellen (Nutzerdaten
# anderer Projekte). Deshalb Erlaubnisliste statt Sperrliste: hinter FROM/JOIN
# dürfen nur diese Namen oder eigene CTE-Namen stehen.
ERLAUBTE_TABELLEN = frozenset({
    "articles", "coach_tenures", "coaches", "falken_goalie_stats", "falken_skater_stats",
    "game_events", "games", "goalie_stats", "player_seasons", "player_stats", "players",
    "playoff_series", "season_standings", "seasons", "team_seasons", "teams",
})
ERLAUBTE_FUNKTIONEN = frozenset({"unnest", "generate_series", "jsonb_array_elements",
                                 "jsonb_each", "json_array_elements", "regexp_split_to_table"})
_KEIN_STRING = re.compile(r"'(?:[^']|'')*'")
_CTE_NAME = re.compile(r"(?:\bWITH(?:\s+RECURSIVE)?|,)\s*([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s+AS\s*"
                       r"(?:NOT\s+)?(?:MATERIALIZED\s*)?\(", re.IGNORECASE)
_FROM_TEIL = re.compile(
    r"\b(FROM|JOIN)\s+(.*?)(?=\bWHERE\b|\bJOIN\b|\bLEFT\b|\bRIGHT\b|\bINNER\b|\bFULL\b|"
    r"\bCROSS\b|\bGROUP\b|\bORDER\b|\bLIMIT\b|\bHAVING\b|\bUNION\b|\bON\b|\bUSING\b|"
    r"\bWINDOW\b|\bOFFSET\b|\bFETCH\b|\bEXCEPT\b|\bINTERSECT\b|\)|$)",
    re.IGNORECASE | re.DOTALL)


# FROM kommt auch innerhalb von Funktionen vor — das sind keine Tabellenquellen.
_FROM_IN_FUNKTION = re.compile(
    r"\b(EXTRACT|SUBSTRING|TRIM|OVERLAY)\s*\(([^()]*?)\bFROM\b", re.IGNORECASE)
_DISTINCT_FROM = re.compile(r"\bIS\s+(NOT\s+)?DISTINCT\s+FROM\b", re.IGNORECASE)
# Funktionen anderer Projekte bzw. der Datenpflege. Die DB sperrt Schreiben
# ohnehin (horst_sql ist STABLE); das hier ist nur die verständliche Vorab-Absage.
_FREMDE_FUNKTION = re.compile(
    r"\b(exec_sql|horst_sql|search_articles|upsert_\w+|make_\w+|cleanup_\w+|perform_\w+|"
    r"save_\w+|has_role|log_sync_event|touch_updated_at|update_focus_season_flag)\s*\(",
    re.IGNORECASE)


def _tabellen_pruefen(q: str) -> None:
    ohne_strings = _KEIN_STRING.sub("''", q)
    for _ in range(3):  # verschachtelte Fälle wie substring(trim(x FROM y) FROM 1)
        ohne_strings = _FROM_IN_FUNKTION.sub(lambda m: f"{m.group(1)}({m.group(2)},", ohne_strings)
    ohne_strings = _DISTINCT_FROM.sub("IS DISTINCT_VON", ohne_strings)
    ctes = {m.lower() for m in _CTE_NAME.findall(ohne_strings)}
    for _, teil in _FROM_TEIL.findall(ohne_strings):
        for eintrag in teil.split(","):
            eintrag = eintrag.strip()
            if not eintrag or eintrag.startswith("("):
                continue  # Unterabfrage — deren FROM wird eigens geprüft
            if eintrag.upper().startswith("LATERAL"):
                eintrag = eintrag[7:].strip()
                if not eintrag or eintrag.startswith("("):
                    continue
            m = re.match(r"([A-Za-z_][\w.]*)\s*(\()?", eintrag)
            if not m:
                raise ValueError(f"unerwartete Quelle: {eintrag[:40]}")
            name = m.group(1).lower()
            if m.group(2):
                if name not in ERLAUBTE_FUNKTIONEN:
                    raise ValueError(f"Funktion {name} ist nicht erlaubt")
                continue
            if name.startswith("falken."):
                name = name[len("falken."):]
            if name not in ERLAUBTE_TABELLEN and name not in ctes:
                raise ValueError(f"Tabelle {name} gibt es nicht. Erlaubt: "
                                 + ", ".join(sorted(ERLAUBTE_TABELLEN)))


def pruefe_sql(sql: str) -> str:
    """Nur eine einzelne lesende Abfrage. Die RPC prüft serverseitig ebenfalls."""
    q = (sql or "").strip().rstrip(";").strip()
    if not q:
        raise ValueError("leere Abfrage")
    # Stichwörter nur außerhalb von Zeichenketten prüfen: ILIKE '%do%' oder der
    # Wochentag 'Do' sind keine Befehle (Review-Befund M3).
    ohne_strings = _KEIN_STRING.sub("''", q)
    if ";" in ohne_strings:
        raise ValueError("nur EINE Abfrage, ohne Semikolon")
    if not re.match(r"^(SELECT|WITH)\b", q, re.IGNORECASE):
        raise ValueError("nur SELECT oder WITH erlaubt")
    if _VERBOTEN.search(ohne_strings):
        raise ValueError("nur lesende Abfragen erlaubt")
    if re.search(r"\bTABLE\s+[A-Za-z_]|_to_xml\s*\(|\bxmlelement\b", ohne_strings, re.IGNORECASE):
        raise ValueError("nur Tabellen des Falken-Schemas erlaubt")
    if _FREMDE_FUNKTION.search(ohne_strings):
        raise ValueError("diese Funktion ist für Abfragen nicht erlaubt")
    if _FREMDES_SCHEMA.search(ohne_strings):
        raise ValueError("nur Tabellen des Falken-Schemas erlaubt")
    _tabellen_pruefen(q)
    return q


def gepruefte_abfrage(sql: str) -> list[dict[str, Any]]:
    """Bereinigen, prüfen, dann horst_sql (eingeschränkte Rolle) — für alles LLM-SQL.

    Bereinigt wird zuerst, damit genau das geprüft wird, was danach läuft, und
    damit die alten Reparaturen (WAEHLE → SELECT, MySQL-Funktionen) greifen.
    """
    return horst_sql(pruefe_sql(sanitize_llm_sql(sql)))

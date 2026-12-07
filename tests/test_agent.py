"""Tests des Werkzeug-Agenten ohne Netz: Modell, SQL und Websuche sind ersetzt."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from falken_kb.genai import agent as agent_modul
from falken_kb.genai.sql_waechter import pruefe_sql
from falken_kb.genai.agent import (
    AgentFehler,
    Werkzeugkasten,
    answer_agent,
    aufbereiten,
    baue_lagebild,
    news_sql,
    stichworte_saeubern,
)


# ── Fakes ────────────────────────────────────────────────────────────────────

def _werkzeugaufruf(name: str, args: dict, nr: int = 1):
    return SimpleNamespace(id=f"call-{nr}", type="function",
                           function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _nachricht(content: str | None = None, tool_calls=None):
    return SimpleNamespace(content=content, tool_calls=tool_calls)


class FakeLLM:
    """Spielt eine Liste vorbereiteter Antworten ab und merkt sich die Aufrufe."""

    def __init__(self, antworten, fehler_bei_modell: str | None = None):
        self.antworten = list(antworten)
        self.aufrufe: list[dict] = []
        self.fehler_bei_modell = fehler_bei_modell
        self.client = SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=self._create)))

    def _create(self, **kwargs):
        self.aufrufe.append(kwargs)
        if kwargs["model"] == self.fehler_bei_modell:
            raise RuntimeError("Modell weg")
        msg = self.antworten.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    def embed_one(self, text):
        return [0.1, 0.2, 0.3]


ARTIKEL = {
    "id": "a1", "title": "So gehen wir ins Spiel gegen die Rebels", "source": "heilbronner-falken",
    "url": "https://www.hec-falken.de/rebels/", "published_at": "2026-12-06T16:30:00+00:00",
    "body": "Frédérik Cabana und Erik Němec fehlen verletzt.",
}


def _kasten(llm, sql=None, web=None, websuche=False):
    return Werkzeugkasten(llm, websuche=websuche,
                          sql=sql or (lambda q: [ARTIKEL]),
                          web=web or (lambda *a, **k: {"results": []}))


@pytest.fixture(autouse=True)
def _einstellungen(monkeypatch):
    s = agent_modul.settings
    monkeypatch.setattr(s, "agent_model", "smart")
    monkeypatch.setattr(s, "agent_fallback_model", "gemma")
    monkeypatch.setattr(s, "agent_max_schritte", 5)
    monkeypatch.setattr(s, "agent_reserve_sec", 0.0)
    monkeypatch.setattr(s, "agent_max_tokens", 500)


# ── SQL-Wächter ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("sql", [
    "SELECT 1", "  select * from games;", "WITH x AS (SELECT 1) SELECT * FROM x",
    "SELECT * FROM season_standings WHERE team = 'Heilbronner Falken'",
])
def test_lesende_abfragen_gehen_durch(sql):
    assert pruefe_sql(sql).lower().startswith(("select", "with"))


@pytest.mark.parametrize("sql", [
    "", "DELETE FROM games", "SELECT 1; DROP TABLE games", "UPDATE games SET x=1",
    "SELECT pg_sleep(10)", "WITH x AS (DELETE FROM games RETURNING *) SELECT * FROM x",
    "EXPLAIN ANALYZE SELECT 1",
    "SELECT email FROM auth.users", "SELECT * FROM storage.objects",
    "SELECT usename FROM pg_user", "SELECT * FROM information_schema.tables",
    "SELECT current_setting('app.settings.jwt_secret')", "SELECT * FROM public.secrets",
    "SELECT * FROM vault.decrypted_secrets",
    "SELECT * FROM otusers", "SELECT * FROM games g JOIN registrations r ON true",
    "SELECT * FROM games, n8n_chat_histories", "SELECT (SELECT count(*) FROM otusers)",
    "WITH x AS (SELECT * FROM otusers) SELECT * FROM x",
    "SELECT * FROM dblink_fetch('x')",
])
def test_schreibende_oder_mehrfache_abfragen_werden_abgewiesen(sql):
    with pytest.raises(ValueError):
        pruefe_sql(sql)


def test_datenbank_fehler_geht_als_text_ans_modell():
    kasten = _kasten(FakeLLM([]), sql=lambda q: (_ for _ in ()).throw(RuntimeError("column x does not exist")))
    ergebnis = kasten.ausfuehren("datenbank_abfragen", {"sql": "SELECT x FROM games"})
    assert ergebnis.startswith("FEHLER") and "column x" in ergebnis


def test_datenbank_kappt_lange_ergebnisse():
    kasten = _kasten(FakeLLM([]), sql=lambda q: [{"n": i} for i in range(100)])
    ergebnis = kasten.ausfuehren("datenbank_abfragen", {"sql": "SELECT n FROM games"})
    assert ergebnis.startswith("100 Zeilen") and "60 weitere Zeilen" in ergebnis


# ── News-Suche ───────────────────────────────────────────────────────────────

def test_stichworte_werden_gesaeubert():
    assert stichworte_saeubern(["verletz", "wo", "a'; DROP", "Němec", "verletz"]) == [
        "verletz", "a DROP", "Němec"]
    assert stichworte_saeubern("Cabana") == ["Cabana"]
    assert stichworte_saeubern(None) == []


def test_news_sql_maskiert_und_filtert():
    sql = news_sql(["O'Leary"], [0.5, 0.25], 21, 6)
    assert "'%O''Leary%'" in sql
    assert "interval '21 days'" in sql
    assert "'[0.500000,0.250000]'::vector" in sql
    assert sql.rstrip().endswith("LIMIT 6")


def test_news_treffer_bekommen_kuerzel_und_quellen():
    kasten = _kasten(FakeLLM([]))
    text = kasten.ausfuehren("news_suchen", {"stichworte": ["verletz"], "suchsatz": "Verletzte"})
    assert text.startswith("[N1] So 06.12.2026")
    assert "Němec fehlen verletzt" in text
    assert kasten.quellen["N1"]["url"] == "https://www.hec-falken.de/rebels/"
    # derselbe Artikel behält sein Kürzel
    kasten.ausfuehren("news_suchen", {"stichworte": ["Cabana"], "suchsatz": "Cabana"})
    assert list(kasten.quellen) == ["N1"]


def test_websuche_nur_wenn_erlaubt():
    aus = _kasten(FakeLLM([]), websuche=False)
    assert "web_suchen" not in [d["function"]["name"] for d in aus.definitionen()]
    assert aus.ausfuehren("web_suchen", {"anfrage": "x"}).startswith("FEHLER")
    an = _kasten(FakeLLM([]), websuche=True,
                 web=lambda *a, **k: {"results": [{"title": "T", "url": "https://x.de/a",
                                                    "content": "Inhalt"}]})
    assert an.ausfuehren("web_suchen", {"anfrage": "x"}).startswith("[W1] T")


def test_unlesbare_argumente_werden_gemeldet():
    kasten = _kasten(FakeLLM([]))
    assert kasten.ausfuehren("news_suchen", "{kaputt").startswith("FEHLER: Argumente unlesbar")


# ── Aufbereitung ─────────────────────────────────────────────────────────────

def test_zitate_werden_eingesammelt_und_entfernt():
    quellen = {"N1": {}, "N2": {}, "W1": {}}
    text, zitiert = aufbereiten(
        "**Cabana** fehlt verletzt [N2]. Laut Web auch Němec [N1, W1].\n* Punkt eins [N9]", quellen)
    assert text == "Cabana fehlt verletzt. Laut Web auch Němec.\n• Punkt eins"
    assert zitiert == ["N2", "N1", "W1"]


def test_denkblock_wird_entfernt():
    text, _ = aufbereiten("<think>intern</think>Antwort.", {})
    assert text == "Antwort."


# ── Lagebild ─────────────────────────────────────────────────────────────────

def test_lagebild_fasst_tabelle_spiele_und_schlagzeilen_zusammen():
    def sql(q):
        if "season_standings" in q and "final_rank" in q:
            return [{"season": "2026/27", "league": "Oberliga Süd", "final_rank": 4,
                     "team": "Heilbronner Falken", "games_played": 24, "points": 51,
                     "goals_for": 80, "goals_against": 60}]
        if "home_score IS NOT NULL" in q:
            return [{"date": "2026-12-06T18:30:00+00:00", "heim": "Heilbronner Falken",
                     "gast": "Stuttgart Rebels", "home_score": 3, "away_score": 2,
                     "overtime": True, "shootout": False}]
        if "home_score IS NULL" in q:
            return [{"date": "2026-12-08T20:00:00+00:00", "heim": "Erding Gladiators",
                     "gast": "Heilbronner Falken"}]
        if "falken_skater_stats" in q:
            return [{"player": "Frédérik Cabana", "position": "F", "games_played": 19,
                     "goals": 11, "assists": 21, "points": 32}]
        if "articles" in q:
            return [{"published_at": "2026-12-06T16:30:00+00:00", "source": "heilbronner-falken",
                     "title": "So gehen wir ins Spiel gegen die Rebels"}]
        return []

    bild = baue_lagebild(sql)
    assert "Laufende Saison: 2026/27, Liga: Oberliga Süd." in bild
    assert "4. Heilbronner Falken – 51 Pkt" in bild
    assert "So 06.12.2026: Heilbronner Falken – Stuttgart Rebels 3:2 n.V." in bild
    assert "Di 08.12.2026 20:00: Erding Gladiators – Heilbronner Falken" in bild
    assert "Frédérik Cabana (F) 19/11/21/32" in bild
    assert "So gehen wir ins Spiel gegen die Rebels" in bild


# ── Schleife ─────────────────────────────────────────────────────────────────

def test_agent_ruft_werkzeug_und_zitiert_nur_genutzte_quellen():
    llm = FakeLLM([
        _nachricht(tool_calls=[_werkzeugaufruf("news_suchen",
                                               {"stichworte": ["verletz"], "suchsatz": "Verletzte"})]),
        _nachricht("Laut Aufstellung vom 06.12. fehlen Cabana und Němec verletzt [N1]."),
    ])
    r = answer_agent("Wer ist verletzt?", client=llm, werkzeuge=_kasten(llm), system="S",
                     budget_sec=30)
    assert r["answer"] == "Laut Aufstellung vom 06.12. fehlen Cabana und Němec verletzt."
    assert [q["title"] for q in r["sources"]] == ["So gehen wir ins Spiel gegen die Rebels"]
    assert r["category"] == "agent" and r["modell"] == "smart"
    # zweiter Aufruf sieht das Werkzeugergebnis
    verlauf = llm.aufrufe[1]["messages"]
    assert verlauf[-1]["role"] == "tool" and "Němec" in verlauf[-1]["content"]
    assert verlauf[-2]["tool_calls"][0]["function"]["name"] == "news_suchen"


def test_ohne_zitat_keine_quellen():
    llm = FakeLLM([_nachricht("Die Falken stehen auf Platz 4.")])
    r = answer_agent("Tabellenplatz?", client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=30)
    assert r["sources"] == [] and r["web_results"] == []


def test_rueckfall_auf_zweites_modell():
    llm = FakeLLM([_nachricht("Antwort von Gemma.")], fehler_bei_modell="smart")
    r = answer_agent("Frage?", client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=30)
    assert r["answer"] == "Antwort von Gemma." and r["modell"] == "gemma"
    assert [a["model"] for a in llm.aufrufe] == ["smart", "gemma"]


def test_alle_modelle_weg_ist_agentfehler():
    llm = FakeLLM([], fehler_bei_modell="smart")
    llm.fehler_bei_modell = None
    llm._create = lambda **k: (_ for _ in ()).throw(RuntimeError("alles weg"))
    llm.client.chat.completions.create = llm._create
    with pytest.raises(AgentFehler):
        answer_agent("Frage?", client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=30)


def test_letzte_runde_erzwingt_antwort_ohne_werkzeuge(monkeypatch):
    monkeypatch.setattr(agent_modul.settings, "agent_max_schritte", 2)
    aufruf = _werkzeugaufruf("news_suchen", {"stichworte": ["x"], "suchsatz": "x"})
    llm = FakeLLM([_nachricht(tool_calls=[aufruf]), _nachricht("Fertig [N1].")])
    r = answer_agent("Frage?", client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=30)
    assert r["answer"] == "Fertig."
    assert "tools" in llm.aufrufe[0] and "tools" not in llm.aufrufe[1]


def test_leere_antwort_wird_nachgefordert():
    llm = FakeLLM([_nachricht(""), _nachricht("Jetzt aber.")])
    r = answer_agent("Frage?", client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=30)
    assert r["answer"] == "Jetzt aber."
    assert llm.aufrufe[1]["messages"][-1]["role"] == "user"


def test_ohne_zeit_kein_modellaufruf():
    llm = FakeLLM([_nachricht("zu spät")])
    with pytest.raises(AgentFehler):
        answer_agent("Frage?", client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=1)
    assert llm.aufrufe == []


def test_denkmodus_ist_aus():
    llm = FakeLLM([_nachricht("ok")])
    answer_agent("Frage?", client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=30)
    assert llm.aufrufe[0]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}


def test_chinesische_zeichen_und_fremde_marken_verschwinden():
    text, _ = aufbereiten("In 2023/24同样的 zwei Serien [D1]. Laut Daten [Datenbank] gut.", {})
    assert text == "In 2023/24 zwei Serien. Laut Daten gut."


def test_lagebild_nennt_datenbestand():
    def sql(q):
        if "stats_ab" in q:
            return [{"stats_ab": "2013/14", "tabellen_ab": "1980/81"}]
        return []
    assert "Spielerstatistik erst ab Saison 2013/14" in baue_lagebild(sql)



def test_alle_beispielabfragen_aus_dem_schema_sind_erlaubt():
    """Die Beispiele in SCHEMA_CONTEXT muss der Wächter durchlassen."""
    import re as _re
    from falken_kb.genai.handlers.fact_sql import SCHEMA_CONTEXT
    beispiele = [b.strip() for b in _re.findall(r"\n((?:SELECT|WITH)\b.*?);", SCHEMA_CONTEXT, _re.S)]
    assert len(beispiele) >= 10
    for b in beispiele:
        b = "\n".join(z for z in b.split("\n") if not z.strip().startswith("--"))
        pruefe_sql(b)


def test_string_mit_tabellennamen_ist_kein_problem():
    pruefe_sql("SELECT * FROM teams WHERE name ILIKE '%from otusers%'")



def test_haengendes_werkzeug_haelt_die_frist_ein(monkeypatch):
    import threading
    import time as _time
    monkeypatch.setattr(agent_modul.settings, "agent_werkzeug_puffer_sec", 5.0)
    halt = threading.Event()

    def langsam(q):
        halt.wait(5)
        return []

    aufruf = _werkzeugaufruf("datenbank_abfragen", {"sql": "SELECT 1 FROM games"})
    llm = FakeLLM([_nachricht(tool_calls=[aufruf]), _nachricht("Antwort ohne Daten.")])
    start = _time.time()
    r = answer_agent("Frage?", client=llm, werkzeuge=_kasten(llm, sql=langsam), system="S",
                     budget_sec=7)
    halt.set()
    # Werkzeug-Frist = 7 − 5 = 2 s; das hängende Werkzeug hätte 5 s gebraucht.
    assert _time.time() - start < 3.5
    assert r["answer"] == "Antwort ohne Daten."
    assert "Zeitüberschreitung" in llm.aufrufe[1]["messages"][-1]["content"]


def test_kontext_steht_in_der_nutzernachricht_nicht_im_systemprompt():
    llm = FakeLLM([_nachricht("ok")])
    answer_agent("Wie viele Tore hat er?", context="Frage: Topscorer?\nAntwort: Cabana",
                 client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=30)
    sys_msg, user_msg = llm.aufrufe[0]["messages"][:2]
    assert "Cabana" not in sys_msg["content"]
    assert "Cabana" in user_msg["content"] and user_msg["content"].endswith(
        "Aktuelle Frage: Wie viele Tore hat er?")


def test_rohe_werkzeugbloecke_und_offenes_denken_verschwinden():
    assert aufbereiten("<tool_call>{\"name\": \"x\"}</tool_call>", {})[0] == ""
    assert aufbereiten("<think>ich überlege noch", {})[0] == ""
    assert aufbereiten("Gedanke</think>Antwort.", {})[0] == "Antwort."


def test_stichwoerter_in_strings_sind_keine_befehle():
    pruefe_sql("SELECT * FROM games g JOIN teams t ON t.id = g.home_team_id "
               "WHERE t.name ILIKE '%do%' AND t.short_name <> 'Set;'")


def test_xml_und_table_kurzform_werden_vorab_abgewiesen():
    for q in ["SELECT query_to_xml('select 1', true, false, '')",
              "WITH x AS (TABLE teams) SELECT * FROM x"]:
        with pytest.raises(ValueError):
            pruefe_sql(q)


@pytest.mark.parametrize("sql", [
    "SELECT count(*) FROM games g WHERE EXTRACT(YEAR FROM g.date) = 2024",
    "SELECT * FROM games g WHERE g.home_score IS DISTINCT FROM g.away_score",
    "SELECT substring(s.label FROM 1 FOR 4) FROM seasons s",
    "SELECT trim(both ' ' FROM t.name) FROM teams t WHERE t.id IS NOT DISTINCT FROM t.id",
])
def test_from_in_funktionen_ist_keine_tabelle(sql):
    pruefe_sql(sql)


@pytest.mark.parametrize("sql", [
    "SELECT exec_sql('SELECT email FROM auth.users')",
    "SELECT upsert_team('x', 'y', 'z')",
    "SELECT make_system_admin('x')",
])
def test_fremde_funktionen_werden_vorab_abgewiesen(sql):
    with pytest.raises(ValueError):
        pruefe_sql(sql)


def test_gepruefte_abfrage_bereinigt_vor_der_pruefung(monkeypatch):
    from falken_kb.genai import sql_waechter
    gesehen = []
    monkeypatch.setattr(sql_waechter, "horst_sql", lambda q: gesehen.append(q) or [])
    sql_waechter.gepruefte_abfrage("WAEHLE player FROM falken_skater_stats")
    assert gesehen == ["SELECT player FROM falken_skater_stats"]


def test_artikeldatum_wird_nach_berlin_umgerechnet():
    from falken_kb.genai.agent import _datum
    assert _datum("2026-12-07T23:30:00+00:00", utc=True) == "Di 08.12.2026"
    assert _datum("2026-12-07T23:30:00+00:00") == "Mo 07.12.2026"  # Spielzeit: Wanduhr


def test_lagebild_fehler_wird_gemerkt(monkeypatch):
    aufrufe = []

    def kaputt(*a, **k):
        aufrufe.append(1)
        raise RuntimeError("DB weg")

    monkeypatch.setattr(agent_modul, "baue_lagebild", kaputt)
    monkeypatch.setattr(agent_modul, "_lagebild_cache", None)
    assert agent_modul.lagebild() == agent_modul.LAGEBILD_FEHLT
    assert agent_modul.lagebild() == agent_modul.LAGEBILD_FEHLT
    assert len(aufrufe) == 1


def test_wahrheitswert_ist_kein_zeitraum():
    gesehen = []
    kasten = _kasten(FakeLLM([]), sql=lambda q: gesehen.append(q) or [ARTIKEL])
    kasten.ausfuehren("news_suchen", {"stichworte": ["verletz"], "suchsatz": "x", "seit_tagen": True})
    assert "interval" not in gesehen[0]


def test_argumente_als_liste_werden_gemeldet():
    kasten = _kasten(FakeLLM([]))
    assert kasten.ausfuehren("news_suchen", ["verletz"]).startswith("FEHLER: Argumente unlesbar")



def test_zweimal_leer_dann_schreibt_das_zweite_modell():
    llm = FakeLLM([_nachricht(""), _nachricht(""), _nachricht("Gemma antwortet.")])
    r = answer_agent("Frage?", client=llm, werkzeuge=_kasten(llm), system="S", budget_sec=30)
    assert r["answer"] == "Gemma antwortet." and r["modell"] == "gemma"
    assert [a["model"] for a in llm.aufrufe] == ["smart", "smart", "gemma"]

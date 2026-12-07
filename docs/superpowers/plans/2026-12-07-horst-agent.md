# HORST 2.0: Werkzeug-Agent statt Stichwort-Router

Datum: 07.12.2026, nachts. Auftrag von Mark: „HORST funktioniert noch überhaupt nicht richtig gut. Lass dir was richtig Gutes einfallen und setz es heute Nacht um."
Es gab keine Rückfragen, weil Mark schlief. Die Entscheidungen unten sind meine und begründet.

## Befund

Frage aus der App: „Welche Spieler unserer Falken sind aktuell verletzt?“
Antwort: „Basierend auf den vorliegenden Quellen kann ich keine Informationen …“, darunter sechs alte Artikel (Vertragsverlängerungen, Lizenz).

Ursache:
1. Die Frage enthält „verletz“. `_NARRATIVE_HINTS` und der Klassifikator schicken sie deshalb in `narrative_rag`.
2. `narrative_rag` nutzt nur Vektor-Ähnlichkeit über alle 900 Artikel, ohne Datum und ohne Stichwort. Gefunden wurden Artikel von Februar bis Juli.
3. Die richtige Quelle lag in der DB: „So gehen wir ins Spiel gegen die Rebels“ (06.12.2026): „Frédérik Cabana und Erik Němec fehlen verletzt.“ Dazu „Personalupdate“ (21.11.) und „Freddy Cabana und Justin Scheck müssen pausieren“ (17.11.).
4. Die Antwort listet alle sechs abgerufenen Artikel als Quellen, auch wenn keiner trägt.

Das Grundproblem: Ein Stichwort-Router wählt genau EINEN Handler. Jeder Handler kann nur eine Quellenart. Eine Rückfrage an eine andere Quelle ist nicht möglich.

## Neue Lage auf den Boxen

Gemessen am 07.12.2026 mit dem HORST-Key gegen `pgxapi.siller.io`:
- `smart` = Qwen3.8-Flash-Next (PGX-Cluster), natives Tool-Calling funktioniert, ~1,5 s für einen Werkzeugaufruf ohne Denkmodus.
- `gemma` = Gemma-4-26B (DGX), Tool-Calling funktioniert ebenfalls, ~0,9 s.
- Die alte Annahme in CLAUDE.md und orchestrator.py („Gemma hat kein natives Function-Calling“) gilt nicht mehr.

## Lösung

Neues Modul `falken_kb/genai/agent.py`, eine Agentenschleife mit nativem Tool-Calling.

- **Lagebild im Systemprompt.** Enthält Tabelle der laufenden Saison, die letzten 6 und nächsten 4 Falken-Spiele, die Topscorer und die Schlagzeilen der letzten 21 Tage. Es wird 10 Minuten zwischengespeichert. Viele Fragen beantwortet es ohne Werkzeug, und das Modell sieht, welche Artikel es gibt.
- **`news_suchen(stichworte, suchsatz, seit_tagen, anzahl)`** rankt hybrid. Ein Titeltreffer auf einen Wortstamm zählt 3, ein Texttreffer 1. Dazu kommen Vektor-Ähnlichkeit und ein Aktualitätsbonus mit 30 Tagen Halbwertszeit. Jeder Treffer trägt ein Kürzel `[N1]`.
- **`datenbank_abfragen(sql)`** nimmt eine einzelne lesende Abfrage. Schema und Regeln kommen aus `fact_sql.SCHEMA_CONTEXT`. Fehler gehen als Text zurück ans Modell, damit es korrigiert.
- **`web_suchen(anfrage)`** wird nur angeboten, wenn der Aufrufer die Websuche erlaubt.
- Werkzeuge laufen parallel, höchstens 6 Runden. Das Zeitbudget beträgt 30 s und liegt damit unter der API-Grenze von 40 s. Wird es knapp, antwortet das Modell ohne Werkzeuge.
- **Quellen:** Nur Artikel, die die Antwort tatsächlich zitiert, gehen an die App. Die Kürzel werden aus dem Text entfernt, Markdown wird geglättet.
- **Modelle:** `smart` zuerst, bei Fehler `gemma` (`AGENT_MODEL`, `AGENT_FALLBACK_MODEL`).
- **Rückfall:** `api/app.py` nimmt bei jeder Ausnahme des Agenten die alte Pipeline. Mit `HORST_MODUS=klassisch` lässt sich das alte Verhalten ohne Code-Änderung zurückholen.

Der Vertrag mit Convex und der App ändert sich nicht. Es ist weder ein App-Build noch ein Convex-Deploy nötig.

## Schritte

1. Config-Werte: `horst_modus`, `agent_model`, `agent_fallback_model`, `agent_budget_sec`, `agent_max_schritte`, `agent_max_tokens`.
2. `agent.py` mit Unit-Tests ohne Netz (Fake-Client, Fake-SQL): SQL-Wächter, Stichwort-Säuberung, Zitat-Aufbereitung, Schleife mit Werkzeugaufruf, Budget, Modell-Rückfall.
3. `api/app.py`: Agent mit Rückfall auf die klassische Pipeline. Tests für beide Wege.
4. Eval gegen die echten Boxen mit rund 30 Fragen (Screenshot-Frage, Memory-Liste der Problemfragen, Vorrats-Fragen). Alt und neu laufen nebeneinander, gemessen werden Antwortqualität und Dauer.
5. Deploy horst-api 1.1.0 auf Cloudron, Gegenprobe live. Rücksprung: altes Image 1.0.5 bleibt in der Registry, oder `HORST_MODUS=klassisch`.

## Nachtrag 08.12.2026: Review-Befunde und Datenbank-Absicherung

Das unabhängige Review (branch-reviewer) fand:

- **Kritisch, schon vor dem Agenten vorhanden:** `exec_sql` gehört `supabase_admin` (Superuser). Über LLM-SQL waren `auth.users` (82 Zeilen) und über 50 fremde Tabellen in `public` lesbar, etwa `otusers`, `registrations` und `n8n_chat_histories`. Der Regex-Wächter im Python-Code ließ sich umgehen, etwa mit `TABLE x`, Kommentaren statt Leerzeichen oder `query_to_xml`.
  - Behoben mit Migration 0009: eine Rolle `horst_leser`, die nur die Falken-Tabellen per SELECT lesen darf, und eine Funktion `horst_sql` (SECURITY DEFINER mit diesem Besitzer, STABLE, also nur lesend).
  - Agent, `fact_sql` und `trend_chart` nutzen jetzt `horst_sql`.
  - Gegenprobe live:

| Versuch | Ergebnis |
|---|---|
| auth.users | permission denied for schema auth |
| otusers, `TABLE otusers`, `FROM/**/otusers` | permission denied |
| query_to_xml mit verkettetem String | permission denied |
| upsert_team | read-only transaction |
| pg_sleep(12) | statement timeout (8 s) |
| Falken-Tabellen, similarity, Vektor-Operator | funktionieren |

- **Zeitbudget:**
  - Je Modellaufruf mit Werkzeugen gilt eine Grenze von 15 s, ohne die stillen Wiederholungen der openai-Bibliothek.
  - Werkzeuge laufen mit Frist. Was nicht fertig wird, meldet dem Modell eine Zeitüberschreitung.
  - Das Embedding hat eine Grenze von 5 s.
  - Agent-Budget 26 s plus 14 s Rest für den Rückfall ergibt die 40 s der API.
- **Gesprächsverlauf** (Fan-Text) steht jetzt in der Nutzer-Nachricht, nicht mehr im Systemprompt.
- **Aufbereitung:** Entfernt werden jetzt auch chinesische Zeichen, erfundene Belegmarken (`[Datenbank]`, `[D1]`), rohe `<tool_call>`-Blöcke und ein `<think>` ohne Schluss-Tag.

## Messung (30 Fragen, 07./08.12.2026, Websuche aus)

| | alter Router | Agent |
|---|---|---|
| sinnvoll und richtig beantwortet (von Hand bewertet) | 18/30 | 30/30 |
| Median Dauer | 4,6 s | 10,4 s |
| Maximum | 8,8 s | 28,7 s (vor den Zeitkorrekturen) |

Beispiele, an denen der alte Router scheiterte:
- Verletzte: „keine Informationen“
- Siegtor gegen Stuttgart: „Nolan Ritchie 2024/25“
- Letztes Duell gegen Deggendorf: ein altes 7:4
- Rückstand auf Platz 1: „keine Daten“
- In Form: „zwölf Siege in Folge“ aus der Vorsaison
- Worauf gegen Erding achten, denkwürdigstes Spiel, größte Spieler, Fehlen von Schutz, bester Torhüter: Fehlanzeige

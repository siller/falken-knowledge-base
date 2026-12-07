"""Vergleich alter Router vs. Werkzeug-Agent an echten Fan-Fragen.

    python scripts/eval_agent.py [--nur agent|klassisch] [--aus datei.json]

Schreibt tests/agent_eval_<datum>.json mit Antwort, Quellen, Dauer, Werkzeugen.
Bewertung bewusst von Hand: „beantwortet" sagt über Richtigkeit nichts.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from falken_kb.genai.agent import answer_agent  # noqa: E402
from falken_kb.genai.orchestrator import answer  # noqa: E402
from falken_kb.genai.web_search import websuche_aus  # noqa: E402

FRAGEN: list[tuple[str, str | None]] = [
    ("welche Spieler unserer Falken sind aktuell verletzt?", None),
    ("Wie ist die Bilanz gegen Erding Gladiators?", None),
    ("Wer ist bei den Falken gerade in Form?", None),
    ("Was gibt es Neues bei den Falken?", None),
    ("Wann ist das nächste Spiel?", None),
    ("Auf welchem Tabellenplatz stehen die Falken?", None),
    ("Wie lief das letzte Spiel?", None),
    ("Wer ist Topscorer der Falken in dieser Saison?", None),
    ("Welche Spieler sind neu im Falken-Kader?", None),
    ("Wer war in der letzten Saison der beste Scorer der Falken?", None),
    ("Wer ist der Rekordtorschütze der Heilbronner Falken?", None),
    ("Was war das denkwürdigste Spiel gegen Kaufbeuren?", None),
    ("Worauf müssen die Falken am Dienstag gegen Erding achten?", None),
    ("Wer sind die größten Spieler der Falken-Geschichte?", None),
    ("Wie lief das letzte Duell gegen Deggendorf?", None),
    ("Wer ist der Trainer der Falken?", None),
    ("Mit wem haben die Falken zuletzt verlängert?", None),
    ("Wie viele Tore hat Ryan Olsen diese Saison geschossen?", None),
    ("Was ist 2026 mit der Insolvenz der Falken passiert?", None),
    ("In welcher Liga spielten die Falken 2022/23 und auf welchem Platz?", None),
    ("Wer ist der beste Torhüter der Falken diese Saison?", None),
    ("Wie viele Heimspiele haben die Falken diese Saison gewonnen?", None),
    ("Wann haben die Falken zuletzt eine Playoff-Serie gewonnen?", None),
    ("Wer hat das Siegtor gegen die Stuttgart Rebels geschossen?", None),
    ("Warum hat Chris Schutz in Füssen gefehlt?", None),
    ("Wie viele Punkte Rückstand haben die Falken auf Platz 1?", None),
    ("Wer ist der Kapitän der Falken?", None),
    ("Wer ist Bundeskanzler?", None),
    ("Wie viele Tore hat er davon geschossen?",
     "Frage: Wer ist Topscorer der Falken?\nAntwort: Frédérik Cabana führt mit 32 Punkten."),
    ("Und wie haben sie gegen die gespielt?",
     "Frage: Wer ist Tabellenführer?\nAntwort: Der ESV Kaufbeuren führt mit 62 Punkten."),
]


def lauf(modus: str, frage: str, kontext: str | None) -> dict:
    start = time.time()
    try:
        with websuche_aus():
            r = (answer_agent(frage, context=kontext) if modus == "agent"
                 else answer(frage, context=kontext))
        fehler = None
    except Exception as e:  # noqa: BLE001
        r, fehler = {}, f"{type(e).__name__}: {e}"
    return {
        "antwort": r.get("answer"),
        "kategorie": r.get("category"),
        "quellen": [s.get("title") for s in (r.get("sources") or [])],
        "werkzeuge": [(w["werkzeug"], w["argumente"]) for w in r.get("werkzeuge", [])],
        "modell": r.get("modell"),
        "dauer_s": round(time.time() - start, 1),
        "fehler": fehler,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nur", choices=["agent", "klassisch"])
    ap.add_argument("--modell", help="AGENT_MODEL für diesen Lauf, z. B. gemma")
    ap.add_argument("--filter", help="nur Fragen, die diesen Text enthalten (| trennt)")
    ap.add_argument("--ziel", default=f"tests/agent_eval_{date.today():%Y-%m-%d}.json")
    args = ap.parse_args()
    modi = [args.nur] if args.nur else ["agent", "klassisch"]
    if args.modell:
        from falken_kb.config import settings
        settings.agent_model = args.modell
    fragen = [(f, k) for f, k in FRAGEN
              if not args.filter or any(t in f for t in args.filter.split("|"))]
    ziel = Path(args.ziel)
    daten = json.loads(ziel.read_text()) if ziel.exists() else {}
    for frage, kontext in fragen:
        eintrag = daten.setdefault(frage, {"kontext": kontext})
        for modus in modi:
            eintrag[modus] = lauf(modus, frage, kontext)
            print(f"[{modus:9}] {eintrag[modus]['dauer_s']:5.1f}s  {frage}", flush=True)
            ziel.write_text(json.dumps(daten, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

"""Taktgeber: ein GitHub-Lauf bleibt ein paar Stunden wach und stößt `tick` und `geplante` genau dann an,
wenn etwas fällig ist. GitHubs eigener Zeitplan (cron) lässt viele Läufe ausfallen oder startet sie
Stunden zu spät; darum startet jeder Taktgeber-Lauf am Ende selbst den nächsten (siehe taktgeber.yml).

Die Entscheidung, *wann* etwas fällig ist, steckt in `was_ist_faellig` (ohne Netz, testbar).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

from . import plan as pl
from . import state as st
from .ablauf import VORLAUF
from .analyse import stand
from .config import Config

WIEDERHOLEN_NACH = timedelta(minutes=15)   # fehlgeschlagenes Reel frühestens so spät erneut versuchen
BUFFER_ALLE = timedelta(hours=1)           # TikTok-Vorrat bei Buffer so oft auffüllen
HOLEN_ALLE = timedelta(minutes=2)          # so oft neue Hub-Planungen von GitHub holen
ANALYSE_AB = 10                            # Uhrzeit, ab der die tägliche Auswertung läuft (Buffer hat dann nachgezählt)
SCHRITT = 30                               # Sekunden zwischen zwei Blicken auf die Uhr


@dataclass
class Merker:
    tick: Optional[datetime] = None        # letzter tick-Start
    geplante: Optional[datetime] = None    # letzter geplante-Start
    analyse: Optional[datetime] = None     # letzter analyse-Start


def _insta_faellig(cfg: Config, state: st.State, jetzt: datetime) -> List[datetime]:
    """Termine aller Insta-Testreels, die jetzt (mit Vorlauf) dran und noch nicht erledigt sind."""
    if not cfg.aktiv or not cfg.start_datum:
        return []
    return [p.termin for p in pl.posts(cfg) if p.plattform == pl.INSTA and p.termin <= jetzt + VORLAUF
            and state.status(p.id) not in (st.GEPOSTET, st.FEHLER)]


def _geplante_faellig(eintraege: List[dict], jetzt: datetime) -> List[datetime]:
    return [datetime.fromisoformat(e["zeit"]) for e in eintraege
            if e.get("status") in ("geplant", "wird_gepostet") and datetime.fromisoformat(e["zeit"]) <= jetzt]


def _neu_oder_wieder(termine: List[datetime], letzter: Optional[datetime], jetzt: datetime,
                     vorlauf: timedelta = timedelta(0)) -> bool:
    """Ja, wenn seit dem letzten Lauf ein Termin neu fällig wurde – oder der letzte Versuch lange genug her ist."""
    if not termine:
        return False
    if letzter is None or jetzt - letzter >= WIEDERHOLEN_NACH:
        return True
    return any(t - vorlauf > letzter for t in termine)


def was_ist_faellig(cfg: Config, state: st.State, eintraege: List[dict], jetzt: datetime, merker: Merker):
    """Gibt (tick, geplante) zurück: welcher der beiden Befehle jetzt laufen soll."""
    tick = _neu_oder_wieder(_insta_faellig(cfg, state, jetzt), merker.tick, jetzt, VORLAUF)
    if cfg.aktiv and cfg.start_datum and (merker.tick is None or jetzt - merker.tick >= BUFFER_ALLE):
        tick = True
    geplante = _neu_oder_wieder(_geplante_faellig(eintraege, jetzt), merker.geplante, jetzt)
    return tick, geplante


def analyse_faellig(cfg: Config, stand: str, jetzt: datetime, merker: Merker) -> bool:
    """Einmal am Tag ab 10 Uhr, solange die Kampagne läuft; nach einem Fehlschlag frühestens nach 1 h erneut."""
    if not cfg.start_datum or jetzt.hour < ANALYSE_AB or stand == f"{jetzt:%Y-%m-%d}":
        return False
    return merker.analyse is None or jetzt - merker.analyse >= timedelta(hours=1)


def _eintraege(root: Path) -> List[dict]:
    ordner = root / "geplant"
    return [json.loads(p.read_text(encoding="utf-8")) for p in ordner.glob("*.json")] if ordner.exists() else []


def _befehl(root: Path, *args: str) -> int:
    print(f"── python -m poster {' '.join(args)}", flush=True)
    return subprocess.run([sys.executable, "-m", "poster", *args], cwd=root).returncode


def laufen(cfg_laden: Callable[[], Config], minuten: int, jetzt: Callable[[], datetime],
           befehl: Callable[..., int] = None, holen: Callable[[Path], None] = None,
           schlafen: Callable[[float], None] = time.sleep) -> int:
    """Schleife für `minuten` Minuten. Danach endet sie; der Workflow startet den nächsten Lauf."""
    cfg = cfg_laden()
    befehl = befehl or (lambda *a: _befehl(cfg.root, *a))
    holen = holen or _git_holen
    ende = jetzt() + timedelta(minutes=minuten)
    merker = Merker()
    zuletzt_geholt: Optional[datetime] = None
    fehler = 0
    print(f"Taktgeber läuft bis {ende:%d.%m. %H:%M}.", flush=True)
    while jetzt() < ende:
        if zuletzt_geholt is None or jetzt() - zuletzt_geholt >= HOLEN_ALLE:
            holen(cfg.root)
            zuletzt_geholt = jetzt()
            cfg = cfg_laden()
        state = st.State(cfg.root / "state.json", git_sync=False)
        tick, geplante = was_ist_faellig(cfg, state, _eintraege(cfg.root), jetzt(), merker)
        if geplante:
            merker.geplante = jetzt()
            fehler += befehl("geplante") != 0
        if tick:
            merker.tick = jetzt()
            fehler += befehl("tick") != 0
        if not (tick or geplante) and analyse_faellig(cfg, stand(cfg.root), jetzt(), merker):
            merker.analyse = jetzt()
            befehl("analyse")     # ein Fehler hier ist kein Grund, den Lauf rot zu machen
            continue
        if tick or geplante:
            zuletzt_geholt = None    # nach einem Lauf gleich den neuesten Stand holen
            continue
        schlafen(SCHRITT)
    print(f"Taktgeber-Ende, {fehler} Lauf/Läufe mit Fehler.", flush=True)
    return 1 if fehler else 0


def _git_holen(root: Path) -> None:
    subprocess.run(["git", "pull", "-q", "--rebase", "--autostash"], cwd=root, check=False)

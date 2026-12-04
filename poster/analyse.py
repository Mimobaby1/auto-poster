"""Auswertung: Wie laufen die geposteten Videos? Zahlen von Buffer (TikTok) und Instagram neben die
Video-Merkmale aus upload_plan.csv legen (Hook, Konzept, Lyrics, Länge, Songstelle), damit der Kmas-Cutter
sieht, welche Art Schnitt funktioniert.

Ergebnis im Ordner analyse/:
  daten.csv    eine Zeile je geposteten Post, alle Zahlen
  bericht.md   lesbare Zusammenfassung mit Vergleichen
"""

from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from typing import Dict, List, Optional

from . import plan as pl
from . import state as st
from .config import Config

ORDNER = "analyse"
FELDER = ["id", "tag", "plattform", "konto", "video", "konzept", "lyrics", "laenge_s", "songstelle", "song_start",
          "hook", "gepostet", "link", "views", "reach", "likes", "comments", "shares", "saved",
          "avg_watch_s", "watch_anteil", "zahlen_stand", "hinweis"]
MIN_ALTER = timedelta(hours=24)      # erst ab diesem Alter sagen 0 Aufrufe etwas aus
BEKANNT = {"Tag", "Ziel", "Datei", "Video", "Hook (im Bild)", "Lyrics", "Songstelle", "Länge (s)", "Konzept",
           "Song-Start", "Caption-Vorschlag"}   # weitere Spalten in upload_plan.csv = Testmerkmale des Cutters
WENIG = 3                            # unter so vielen Posts ist ein Vergleich nur ein Hinweis


def _zahl(text: str) -> Optional[float]:
    try:
        return float(str(text).replace(",", "."))
    except ValueError:
        return None


def merkmale(cfg: Config) -> Dict[str, dict]:
    """Post-ID → Zeile aus upload_plan.csv."""
    return {f"t{int(z['Tag']):02d}_{z['Ziel'].strip()}": z for z in pl.zeilen(cfg.videos / "upload_plan.csv")}


def _konto(cfg: Config, ziel: str, namen: Dict[str, str]) -> str:
    if ziel.startswith("insta"):
        return "insta"
    return namen.get(cfg.tiktok_kanaele.get(ziel, ""), ziel)


def sammeln(cfg: Config, state: st.State, buffer=None, insta=None, kontonamen: Dict[str, str] = None,
            jetzt: Optional[datetime] = None) -> List[dict]:
    jetzt = jetzt or datetime.now(cfg.tz)
    kontonamen = kontonamen or {}
    plan = merkmale(cfg)
    posts = pl.posts(cfg)

    # TikTok: veröffentlichte Buffer-Posts je Kanal, über die buffer_id zugeordnet
    gesendet: Dict[str, dict] = {}
    if buffer is not None:
        for ziel, kanal in cfg.tiktok_kanaele.items():
            ids = {state.get(p.id).get("buffer_id") for p in posts if p.ziel == ziel} - {None}
            if ids:
                gesendet.update({n["id"]: n for n in buffer.gesendet(kanal, ids) if n["id"] in ids})

    zeilen = []
    for p in posts:
        e = state.get(p.id)
        z = plan.get(p.id, {})
        zeile = {f: None for f in FELDER}
        zeile.update({"id": p.id, "tag": p.tag, "plattform": p.plattform, "konto": _konto(cfg, p.ziel, kontonamen),
                 "video": p.video, "konzept": z.get("Konzept", ""), "lyrics": z.get("Lyrics", ""),
                 "laenge_s": _zahl(z.get("Länge (s)", "")), "songstelle": z.get("Songstelle", ""),
                 "song_start": z.get("Song-Start", ""), "hook": z.get("Hook (im Bild)", ""),
                 "extra": {k.strip(): (v or "").strip() for k, v in z.items() if k and k.strip() not in BEKANNT}})
        if p.plattform == pl.INSTA:
            if e.get("status") != st.GEPOSTET or not e.get("media_id"):
                continue
            zeile["gepostet"] = e.get("gepostet_um", "")
            zahlen = insta.reel_zahlen(e["media_id"]) if insta is not None else {}
            zeile["zahlen_stand"] = jetzt.isoformat(timespec="minutes")
            if zahlen.get("insights_fehlen"):
                zeile["hinweis"] = "Insta-Aufrufe fehlen, nur Likes/Kommentare (Token braucht instagram_manage_insights)"
        else:
            n = gesendet.get(e.get("buffer_id"))
            if not n:
                continue
            zeile["gepostet"] = n.get("sentAt", "")
            zeile["link"] = (n.get("externalLink") or "").split("?")[0]
            zeile["zahlen_stand"] = n.get("metricsUpdatedAt") or ""
            zahlen = n["zahlen"]
            if zeile["zahlen_stand"] < zeile["gepostet"]:     # Buffer hat seit dem Posten noch nicht nachgezählt
                zahlen = {}
                zeile["hinweis"] = "Buffer hat noch keine Zahlen (kommen meist am nächsten Tag)"
        zeile.update({"views": zahlen.get("views"), "reach": zahlen.get("reach"),
                      "likes": zahlen.get("likes", zahlen.get("reactions")), "comments": zahlen.get("comments"),
                      "shares": zahlen.get("shares"), "saved": zahlen.get("saved"),
                      "avg_watch_s": zahlen.get("averageTimeWatched")})
        if zeile["avg_watch_s"] is not None and zeile["laenge_s"]:
            zeile["watch_anteil"] = round(zeile["avg_watch_s"] / zeile["laenge_s"], 2)
        zeilen.append(zeile)
    return zeilen


# ---------- Bericht ----------

def _alt_genug(z: dict, jetzt: datetime) -> bool:
    try:
        gepostet = datetime.fromisoformat(z["gepostet"].replace("Z", "+00:00"))
    except (KeyError, ValueError, AttributeError):
        return False
    return jetzt - gepostet >= MIN_ALTER


def _laengen_klasse(s: Optional[float]) -> str:
    if s is None:
        return "?"
    return "bis 8 s" if s <= 8 else ("8–12 s" if s <= 12 else "über 12 s")


def _schnitt(werte) -> Optional[float]:
    werte = [w for w in werte if w is not None]
    return round(mean(werte), 2) if werte else None


def _f(w, nachkomma=0) -> str:
    if w is None:
        return "–"
    return f"{w:.{nachkomma}f}" if isinstance(w, float) else str(w)


def bericht(zeilen: List[dict], jetzt: datetime) -> str:
    out = [f"# Auswertung Real-Man-Testkampagne", "", f"Stand: {jetzt:%d.%m.%Y %H:%M}. "
           "TikTok-Zahlen kommen über Buffer (aktualisiert ca. 1× täglich, Zeitpunkt steht in daten.csv).", ""]

    # Konten
    out += ["## Konten", "", "| Konto | Posts | Ø Aufrufe | Ø Wiedergabe | (Anteil gesehen) | Likes gesamt |",
            "|---|---|---|---|---|---|"]
    konten = defaultdict(list)
    for z in zeilen:
        konten[z["konto"]].append(z)
    warnungen = []
    for konto, zs in sorted(konten.items()):
        likes = sum(z["likes"] or 0 for z in zs)
        out.append(f"| {konto} | {len(zs)} | {_f(_schnitt(z['views'] for z in zs), 0)} | "
                   f"{_f(_schnitt(z['avg_watch_s'] for z in zs), 1)} s | "
                   f"({_f(_schnitt(z['watch_anteil'] for z in zs), 2)}) | {likes} |")
        alte = [z for z in zs if _alt_genug(z, jetzt) and z["views"] is not None]
        if alte and all(z["views"] == 0 for z in alte):
            warnungen.append(f"**{konto}:** {len(alte)} Video(s) älter als 24 h mit **0 Aufrufen** – TikTok spielt das "
                             "Konto gar nicht aus. Das liegt am Konto, nicht am Schnitt (siehe „Konto ohne Aufrufe“ unten).")
        for hinweis in sorted({z["hinweis"] for z in zs if z.get("hinweis")}):
            n = sum(z.get("hinweis") == hinweis for z in zs)
            warnungen.append(f"**{konto}:** {hinweis} ({n} Post{'s' if n > 1 else ''}).")
    out += [""] + [f"- {w}" for w in warnungen] + ([""] if warnungen else [])
    ohne_aufrufe = any("0 Aufrufen" in w for w in warnungen)

    # Vergleiche nur mit Posts, die überhaupt ausgespielt wurden
    gezeigt = [z for z in zeilen if z["views"]]
    out += ["## Was funktioniert? (nur Posts mit Aufrufen)", ""]
    if not gezeigt:
        out += ["Noch keine Aufrufe – noch nichts zu vergleichen.", ""]
    else:
        out += [f"Grundlage: {len(gezeigt)} Posts. Bei weniger als {WENIG} Posts pro Gruppe ist das nur ein Hinweis, "
                "kein Ergebnis.", "",
                "**Maßstab ist die Ø Wiedergabe in Sekunden**: Wie lange bleiben die Leute dran, egal wie lang das "
                "Video ist. Der **Anteil gesehen** (Wiedergabe ÷ Länge) steht nur zur Info daneben – er bevorzugt "
                "kurze Videos automatisch (wer nach 3 s wegwischt, hat von 6 s schon 50 %, von 12 s erst 25 % gesehen) "
                "und taugt deshalb nicht zum Vergleich verschieden langer Videos.", ""]
        out += ["Getrennt nach Plattform, weil TikTok und Insta ganz unterschiedlich viele Aufrufe verteilen.", ""]
        for plattform, name_p in ((pl.TIKTOK, "TikTok"), (pl.INSTA, "Instagram")):
            teil = [z for z in gezeigt if z["plattform"] == plattform]
            if not teil:
                continue
            out += [f"### {name_p} ({len(teil)} Posts)", ""]
            extra = sorted({k for z in teil for k in (z.get("extra") or {})})
            for titel, schluessel in [("Konzept", lambda z: z["konzept"] or "?"),
                                      ("Lyrics im Bild", lambda z: z["lyrics"] or "?"),
                                      ("Länge", lambda z: _laengen_klasse(z["laenge_s"]))] + [
                                      (f"Testmerkmal: {k}", lambda z, k=k: (z.get("extra") or {}).get(k) or "?")
                                      for k in extra]:
                gruppen = defaultdict(list)
                for z in teil:
                    gruppen[schluessel(z)].append(z)
                out += [f"#### {titel}", "", "| | Posts | Ø Aufrufe | Ø Wiedergabe | Ø Länge | (Anteil gesehen) | Ø Likes |", "|---|---|---|---|---|---|---|"]
                for name, zs in sorted(gruppen.items(), key=lambda kv: -(_schnitt(z["avg_watch_s"] for z in kv[1]) or 0)):
                    vorsicht = " (wenig Daten)" if len(zs) < WENIG else ""
                    out.append(f"| {name}{vorsicht} | {len(zs)} | {_f(_schnitt(z['views'] for z in zs), 0)} | "
                               f"{_f(_schnitt(z['avg_watch_s'] for z in zs), 1)} s | {_f(_schnitt(z['laenge_s'] for z in zs), 1)} s | "
                               f"({_f(_schnitt(z['watch_anteil'] for z in zs), 2)}) | {_f(_schnitt(z['likes'] for z in zs), 1)} |")
                out.append("")

    # Einzelne Videos
    out += ["## Alle Posts", "", "| Tag | Konto | Video | Konzept | Lyrics | Länge | Hook | Aufrufe | Ø Wiedergabe (Anteil) | Likes |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for z in sorted(zeilen, key=lambda z: (z["tag"], z["konto"])):
        hook = (z["hook"] or "")[:45].replace("|", "/")
        anteil = f" ({_f(z['watch_anteil'], 2)})" if z.get("watch_anteil") is not None else ""
        out.append(f"| {z['tag']} | {z['konto']} | {z['video']} | {z['konzept']} | {z['lyrics']} | "
                   f"{_f(z['laenge_s'], 1)} s | {hook} | {_f(z['views'])} | {_f(z['avg_watch_s'], 1)} s{anteil} | "
                   f"{_f(z['likes'])} |")
    if ohne_aufrufe:
        out += ["", "## Konto ohne Aufrufe – was hilft", "",
                "0 Aufrufe heißt: TikTok zeigt das Video niemandem, nicht mal der ersten kleinen Testgruppe. "
                "Am Schnitt liegt das nicht – dieselben Videos bekommen auf einem anderen Konto Aufrufe.",
                "- In der TikTok-App auf dem Konto: Profil → ☰ → **Creator-Tools → Kontostatus** (bzw. "
                "„Kontoprüfung“). Steht da ein Verstoß oder „nicht für ‚Für dich‘ geeignet“, ist das die Ursache.",
                "- Konto muss **öffentlich** sein, das Geburtsdatum **18+**.",
                "- Neue Konten ein paar Tage **normal benutzen**: scrollen, liken, kommentieren, ein paar Konten folgen.",
                "- Wenn es nach 3–4 Tagen so bleibt: ein Video **direkt in der TikTok-App** hochladen. Bekommt das "
                "Aufrufe, das über Buffer aber nicht, liegt es am Posten über die Schnittstelle."]
    return "\n".join(out) + "\n"


def stand(root: Path) -> str:
    """Datum (JJJJ-MM-TT) der letzten Auswertung, leer wenn es noch keine gibt."""
    pfad = root / ORDNER / "stand.txt"
    return pfad.read_text(encoding="utf-8").strip() if pfad.exists() else ""


def speichern(root: Path, zeilen: List[dict], text: str, jetzt: Optional[datetime] = None) -> Path:
    ordner = root / ORDNER
    ordner.mkdir(exist_ok=True)
    with (ordner / "daten.csv").open("w", encoding="utf-8", newline="") as f:
        extra = sorted({k for z in zeilen for k in (z.get("extra") or {})})
        w = csv.DictWriter(f, fieldnames=FELDER + extra, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows({**z, **(z.get("extra") or {})} for z in zeilen)
    (ordner / "bericht.md").write_text(text, encoding="utf-8")
    (ordner / "stand.txt").write_text(f"{(jetzt or datetime.now()):%Y-%m-%d}\n", encoding="utf-8")
    return ordner

"""Befehle: einlesen | plan | pruefen | start | stop | status | tick | test-insta | test-buffer"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from . import config as konf
from . import instagram as ig
from . import plan as pl
from . import state as st
from .ablauf import Lauf
from .buffer import Buffer
from .fehler import PosterFehler

WOCHENTAG = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def _hash(pfad: Path) -> str:
    h = hashlib.sha256()
    with pfad.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def einlesen(cfg: konf.Config, args) -> int:
    """Kopiert jedes Video aus dem Kmas-Ordner genau einmal nach videos/<Video>.mp4."""
    quelle = Path(args.quelle).expanduser().resolve() if args.quelle else cfg.quellordner()
    csv_pfad = quelle / "upload_plan.csv"
    if not csv_pfad.exists():
        print(f"upload_plan.csv nicht gefunden in {quelle}")
        return 1
    gruppen = defaultdict(list)
    for z in pl.zeilen(csv_pfad):
        gruppen[z["Video"].strip()].append(quelle / z["Datei"].strip())
    cfg.videos.mkdir(exist_ok=True)
    for video, dateien in sorted(gruppen.items()):
        fehlend = [d for d in dateien if not d.exists()]
        if fehlend:
            print(f"Fehlt: {', '.join(str(d) for d in fehlend)}")
            return 1
        hashes = {_hash(d) for d in dateien}
        if len(hashes) != 1:
            print(f"{video}: Insta- und TikTok-Datei sind verschieden – erwartet waren identische Videos.")
            return 1
        ziel = cfg.videos / f"{video}.mp4"
        if not ziel.exists() or _hash(ziel) not in hashes:
            shutil.copy2(dateien[0], ziel)
    shutil.copy2(csv_pfad, cfg.videos / "upload_plan.csv")
    groesse = sum(f.stat().st_size for f in cfg.videos.glob("*.mp4")) / 1e6
    print(f"{len(gruppen)} Videos in {cfg.videos} ({groesse:.0f} MB), upload_plan.csv übernommen.")
    return 0


def plan_zeigen(cfg: konf.Config, args) -> int:
    start = date.fromisoformat(args.start) if args.start else cfg.start_datum
    state = st.State(cfg.root / "state.json", git_sync=False)
    posts = pl.posts(cfg, start)
    tag = None
    for p in posts:
        if p.tag != tag:
            tag = p.tag
            print(f"\nTag {p.tag:2d} – {WOCHENTAG[p.termin.weekday()]} {p.termin:%d.%m.%Y}")
        print(f"  {p.termin:%H:%M}  {p.ziel:<13} {p.video}  [{state.status(p.id)}]  {p.caption[:60]}")
    n_i = sum(p.plattform == pl.INSTA for p in posts)
    print(f"\n{n_i} Insta-Testreels, {len(posts) - n_i} TikToks.")
    return 0


def _http():
    return ig.http_client()


def _insta(cfg, http):
    return ig.aus_umgebung(http, cfg.ig_api_version, konf.geheimnis("IG_ACCESS_TOKEN", cfg.root),
                           konf.geheimnis("IG_USER_ID", cfg.root))


def _buffer(cfg, http):
    key = konf.geheimnis("BUFFER_API_KEY", cfg.root)
    return Buffer(http, key) if key else None


def pruefen(cfg: konf.Config, args) -> int:
    ok = True

    def zeile(gut: bool, text: str):
        nonlocal ok
        ok &= gut
        print(("  ✔ " if gut else "  ✘ ") + text)

    print("Dateien")
    csv_pfad = cfg.videos / "upload_plan.csv"
    zeile(csv_pfad.exists(), "videos/upload_plan.csv")
    if csv_pfad.exists():
        posts = pl.posts(cfg, cfg.start_datum or date.today())
        fehlend = sorted({p.datei for p in posts if not (cfg.videos / p.datei).exists()})
        zeile(not fehlend, f"{len({p.datei for p in posts})} Videos vorhanden" + (f", fehlen: {fehlend[:3]}" if fehlend else ""))
    zeile(bool(cfg.start_datum), f"Startdatum: {cfg.start_datum or 'noch keins'}")
    zeile(cfg.insta_trial == "MANUAL", f"Insta nur als Testreel, Freigabe an Follower: {cfg.insta_trial}")

    with _http() as http:
        print("Öffentliche Video-Adresse")
        if cfg.media_base_url:
            url = cfg.media_url("test_01.mp4")
            try:
                r = http.head(url, timeout=30)
                zeile(r.status_code == 200 and "video" in r.headers.get("content-type", ""),
                      f"{url} → HTTP {r.status_code}, {r.headers.get('content-type', '?')}")
            except Exception as exc:  # noqa: BLE001
                zeile(False, f"{url} nicht erreichbar: {exc.__class__.__name__}")
        else:
            zeile(False, "media_base_url ist noch leer")

        print("Instagram")
        try:
            insta = _insta(cfg, http)
            if insta is None:
                zeile(False, "IG_ACCESS_TOKEN / IG_USER_ID fehlen")
            else:
                me = insta.ich()
                zeile(True, f"verbunden als @{me.get('username')} ({me.get('account_type')})")
        except PosterFehler as exc:
            zeile(False, str(exc))

        print("Buffer / TikTok")
        try:
            buf = _buffer(cfg, http)
            if buf is None:
                zeile(False, "BUFFER_API_KEY fehlt")
            else:
                kanaele = buf.kanaele()
                for k in kanaele:
                    print(f"     Kanal {k['id']}  {k.get('service')}  {k.get('displayName') or k.get('name')}"
                          + ("  (getrennt!)" if k.get("isDisconnected") else "")
                          + ("  (Warteschlange pausiert!)" if k.get("isQueuePaused") else ""))
                ids = {k["id"]: k for k in kanaele}
                for ziel, kid in sorted(cfg.tiktok_kanaele.items()):
                    k = ids.get(kid)
                    zeile(bool(k) and "tiktok" in str(k.get("service", "")).lower() and not k.get("isDisconnected")
                          and not k.get("isQueuePaused"),
                          f"{ziel} → {kid or '(leer)'} {('= ' + (k.get('displayName') or k.get('name'))) if k else ''}")
        except PosterFehler as exc:
            zeile(False, str(exc))

    print("\nAlles bereit." if ok else "\nNoch nicht alles bereit (✘ oben).")
    return 0 if ok else 1


def start(cfg: konf.Config, args) -> int:
    cfg.start_datum = date.fromisoformat(args.datum)
    cfg.aktiv = True
    konf.speichern(cfg)
    posts = pl.posts(cfg)
    print(f"Start: {cfg.start_datum:%d.%m.%Y}. Erstes Reel {posts[0].termin:%d.%m. %H:%M}, "
          f"letzter Post {posts[-1].termin:%d.%m.%Y %H:%M}. Kampagne ist aktiv.")
    return 0


def stop(cfg: konf.Config, args) -> int:
    cfg.aktiv = False
    konf.speichern(cfg)
    print("Kampagne pausiert. Schon bei Buffer eingeplante TikToks laufen weiter – die löschst du in Buffer.")
    return 0


def status(cfg: konf.Config, args) -> int:
    state = st.State(cfg.root / "state.json", git_sync=False)
    if not cfg.start_datum:
        print("Noch kein Startdatum.")
        return 0
    posts = pl.posts(cfg)
    zaehler = defaultdict(int)
    for p in posts:
        zaehler[(p.plattform, state.status(p.id))] += 1
    print(f"Aktiv: {'ja' if cfg.aktiv else 'nein'}, Start {cfg.start_datum:%d.%m.%Y}")
    for (plattform, s), n in sorted(zaehler.items()):
        print(f"  {plattform:<7} {s:<16} {n}")
    for p in posts:
        e = state.get(p.id)
        if e.get("status") == st.FEHLER or e.get("fehler"):
            print(f"  ! {p.id}: {e.get('fehler')}")
    return 0


def tick(cfg: konf.Config, args) -> int:
    if not cfg.aktiv or not cfg.start_datum:
        print("Kampagne nicht aktiv – nichts zu tun.")
        return 0
    jetzt_fest = datetime.fromisoformat(args.jetzt).replace(tzinfo=cfg.tz) if args.jetzt else None
    versatz = (jetzt_fest - datetime.now(cfg.tz)) if jetzt_fest else timedelta(0)

    def jetzt():
        return datetime.now(cfg.tz) + versatz

    state = st.State(cfg.root / "state.json", git_sync=False if args.trocken else None)
    with _http() as http:
        insta = None if args.trocken else _insta(cfg, http)
        buf = None if args.trocken else _buffer(cfg, http)
        lauf = Lauf(cfg, state, pl.posts(cfg), jetzt, insta=insta, buffer=buf, trocken=args.trocken)
        code = lauf.ausfuehren()
        if lauf.fertig():
            print("KAMPAGNE FERTIG")
            ausgabe = os.environ.get("GITHUB_OUTPUT")
            if ausgabe:
                with open(ausgabe, "a", encoding="utf-8") as f:
                    f.write("fertig=true\n")
    return code


def test_insta(cfg: konf.Config, args) -> int:
    """Machbarkeitstest: Testreel-Container anlegen und verarbeiten lassen, NICHT veröffentlichen."""
    with _http() as http:
        insta = _insta(cfg, http)
        if insta is None:
            print("IG_ACCESS_TOKEN / IG_USER_ID fehlen.")
            return 1
        url = cfg.media_url(args.datei)
        print(f"Lege Testreel-Container für {url} an (wird nicht veröffentlicht) …")
        container = insta.testreel_container(url, "test – wird nicht gepostet", cfg.insta_trial)
        code = insta.warten_bis_fertig(container)
        print(f"Container {container}: {code}. Nicht veröffentlicht; er verfällt nach 24 h von selbst.")
        return 0 if code == ig.FINISHED else 1


def test_buffer(cfg: konf.Config, args) -> int:
    """Machbarkeitstest: Post 60 Tage in der Zukunft einplanen und sofort wieder löschen."""
    kanal = cfg.tiktok_kanaele.get(args.ziel) or args.ziel
    with _http() as http:
        buf = _buffer(cfg, http)
        if buf is None:
            print("BUFFER_API_KEY fehlt.")
            return 1
        termin = datetime.now(cfg.tz) + timedelta(days=60)
        post_id = buf.einplanen(kanal, "test – wird sofort gelöscht", cfg.media_url(args.datei), termin)
        print(f"Eingeplant als {post_id} für {termin:%d.%m.%Y} – lösche wieder …")
        buf.loeschen(post_id)
        print("Gelöscht. Buffer nimmt Videos über die öffentliche Adresse an.")
        return 0


def ig_link(cfg: konf.Config, args) -> int:
    from . import iglogin
    app_id = konf.geheimnis("IG_APP_ID", cfg.root)
    if not app_id:
        print("IG_APP_ID fehlt in der .env (Instagram-App-ID von der Meta-Seite).")
        return 1
    print(iglogin.login_link(app_id, iglogin.redirect_uri(cfg.media_base_url)))
    return 0


def ig_token(cfg: konf.Config, args) -> int:
    from . import iglogin
    werte = {n: konf.geheimnis(n, cfg.root) for n in ("IG_APP_ID", "IG_APP_SECRET", "IG_CODE")}
    fehlt = [n for n, v in werte.items() if not v]
    if fehlt:
        print("Fehlt in der .env: " + ", ".join(fehlt))
        return 1
    with _http() as http:
        token, user_id, sekunden = iglogin.code_tauschen(http, werte["IG_APP_ID"], werte["IG_APP_SECRET"],
                                                         iglogin.redirect_uri(cfg.media_base_url), werte["IG_CODE"])
        name = ig.Instagram(http, token, user_id, cfg.ig_api_version).ich().get("username")
    iglogin.env_setzen(cfg.root / ".env", {"IG_ACCESS_TOKEN": token, "IG_USER_ID": user_id, "IG_CODE": ""})
    print(f"Token für @{name} gespeichert, gültig {sekunden // 86400} Tage.")
    return 0


def geplante(cfg: konf.Config, args) -> int:
    """GitHub-Lauf: fällige geplante echte Reels posten."""
    from . import geplant as gp
    ablage = gp.Ablage(cfg.root, cfg.tz, git=os.environ.get("POSTER_GIT_SYNC") == "1")
    faellig = [e for e in ablage.alle() if e["status"] in (gp.GEPLANT, gp.WIRD_GEPOSTET)]
    print(f"{len(faellig)} geplante Reels offen.")
    if not faellig:
        return 0
    schluessel = gp.schluessel_aus_umgebung(cfg.root)
    # Früh merken, wenn der Schlüssel nicht passt (dann wird der Lauf rot und GitHub schickt eine Mail)
    for e in faellig:
        bin_pfad = ablage.ordner / f"{e['id']}.bin"
        if bin_pfad.exists():
            try:
                gp.entschluesseln(bin_pfad.read_bytes(), schluessel)
            except PosterFehler as exc:
                print(f"{e['id']}: {exc}")
                return 1
    print("Schlüssel passt zu allen geplanten Videos.")
    with _http() as http:
        insta = _insta(cfg, http)
        return ablage.faellige_posten(insta, gp.schluessel_aus_umgebung(cfg.root), lambda: datetime.now(cfg.tz))


def analyse(cfg: konf.Config, args) -> int:
    """Zahlen holen und analyse/bericht.md + analyse/daten.csv schreiben."""
    from . import analyse as an
    state = st.State(cfg.root / "state.json", git_sync=False)
    jetzt = datetime.now(cfg.tz)
    with _http() as http:
        buf = _buffer(cfg, http)
        namen = {k["id"]: k.get("displayName") or k.get("name") for k in buf.kanaele()} if buf else {}
        zeilen = an.sammeln(cfg, state, buf, _insta(cfg, http), namen, jetzt)
    ordner = an.speichern(cfg.root, zeilen, an.bericht(zeilen, jetzt), jetzt)
    print(f"{len(zeilen)} Posts ausgewertet → {ordner / 'bericht.md'}")
    if os.environ.get("POSTER_GIT_SYNC") == "1":
        from .geplant import _git
        _git(cfg.root, "add", "-A", an.ORDNER)
        if _git(cfg.root, "diff", "--cached", "--quiet", check=False).returncode:
            _git(cfg.root, "commit", "-q", "-m", "analyse: Zahlen aktualisiert", "--", an.ORDNER)
            for _ in range(3):
                if _git(cfg.root, "push", "-q", check=False).returncode == 0:
                    break
                _git(cfg.root, "pull", "-q", "--rebase", "--autostash", check=False)
    return 0


def rohdaten(cfg: konf.Config, args) -> int:
    """Alle Zahlen roh (Instagram-Insights, Buffer-Metriken) plus Bericht und Schnittliste in einen Ordner legen,
    z. B. für den Wochenreport im Marketing-Ordner."""
    import json
    import shutil
    import tempfile
    from . import analyse as an
    ziel = Path(args.ziel).expanduser()
    ziel.mkdir(parents=True, exist_ok=True)
    state = st.State(cfg.root / "state.json", git_sync=False)
    jetzt = datetime.now(cfg.tz)
    roh = {"abgerufen": jetzt.isoformat(timespec="minutes"), "instagram": {}, "tiktok": {}}
    with _http() as http:
        insta = _insta(cfg, http)
        buf = _buffer(cfg, http)
        namen = {k["id"]: k.get("displayName") or k.get("name") for k in buf.kanaele()} if buf else {}
        if insta is not None:
            roh["instagram"]["konto"] = insta.http.get(f"{insta.basis}/{insta.user_id}", headers=insta.headers,
                                                       params={"fields": "username,followers_count,media_count"}).json()
            metriken = insta.REEL_METRIKEN + ",total_interactions,ig_reels_video_view_total_time"
            for pid, e in sorted(state.daten.items()):
                if "insta" in pid and e.get("media_id"):
                    r = insta.http.get(f"{insta.basis}/{e['media_id']}/insights", params={"metric": metriken},
                                       headers=insta.headers).json()
                    roh["instagram"][pid] = {"media_id": e["media_id"], "gepostet_um": e.get("gepostet_um"),
                                             "insights": {d["name"]: d["values"][0]["value"] for d in r.get("data", [])},
                                             "fehler": (r.get("error") or {}).get("message")}
        if buf is not None:
            for ziel_k, kanal in sorted(cfg.tiktok_kanaele.items()):
                roh["tiktok"][namen.get(kanal, ziel_k)] = [
                    {"text": p["text"], "gesendet": p["sentAt"], "link": (p["externalLink"] or "").split("?")[0],
                     "zahlen_stand": p["metricsUpdatedAt"], "zahlen": p["zahlen"]} for p in buf.gesendet(kanal)]
        zeilen = an.sammeln(cfg, state, buf, insta, namen, jetzt)
    (ziel / "rohdaten.json").write_text(json.dumps(roh, indent=1, ensure_ascii=False), encoding="utf-8")
    # nur in den Zielordner schreiben, nie ins Repo (dort committet der Taktgeber täglich)
    with tempfile.TemporaryDirectory() as tmp:
        ordner = an.speichern(Path(tmp), zeilen, an.bericht(zeilen, jetzt), jetzt)
        shutil.copy2(ordner / "daten.csv", ziel / "posts-testkampagne.csv")
        shutil.copy2(ordner / "bericht.md", ziel / "bericht-auto-poster.md")
    shutil.copy2(cfg.videos / "upload_plan.csv", ziel / "upload_plan.csv")
    print(f"Rohdaten von {len(zeilen)} Posts → {ziel}")
    return 0


def takt(cfg: konf.Config, args) -> int:
    """GitHub-Taktgeber: bleibt wach und postet pünktlich (siehe poster/takt.py)."""
    from . import takt as tk
    return tk.laufen(lambda: konf.laden(cfg.pfad), args.minuten, lambda: datetime.now(cfg.tz))


def hub_schluessel(cfg: konf.Config, args) -> int:
    """Erzeugt einmalig den Schlüssel für geplante Videos und legt ihn als GitHub-Secret ab."""
    import subprocess
    from . import geplant as gp
    from .iglogin import env_setzen
    if konf.geheimnis("HUB_SCHLUESSEL", cfg.root):
        print("HUB_SCHLUESSEL ist schon da.")
        return 0
    schluessel = gp.neuer_schluessel()
    env_setzen(cfg.root / ".env", {"HUB_SCHLUESSEL": schluessel})
    gh = cfg.root / "tools" / "gh"
    subprocess.run([str(gh), "secret", "set", "HUB_SCHLUESSEL"], input=schluessel, text=True, check=True, cwd=cfg.root)
    print("Schlüssel erzeugt, in .env und als GitHub-Secret gespeichert.")
    return 0


def hub_starten(cfg: konf.Config, args) -> int:
    from .hub import Hub
    Hub(cfg).starten(browser_oeffnen=not args.ohne_browser)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m poster")
    sub = parser.add_subparsers(dest="befehl", required=True)
    p = sub.add_parser("einlesen", help="Videos aus dem Kmas-Ordner übernehmen")
    p.add_argument("--quelle")
    p = sub.add_parser("plan", help="alle Termine zeigen")
    p.add_argument("--start", help="Probe-Startdatum JJJJ-MM-TT")
    sub.add_parser("pruefen", help="Dateien, Adresse, Instagram und Buffer prüfen")
    p = sub.add_parser("start", help="Startdatum setzen und Kampagne aktivieren")
    p.add_argument("datum")
    sub.add_parser("stop", help="Kampagne pausieren")
    sub.add_parser("status", help="Stand anzeigen")
    p = sub.add_parser("tick", help="ein Lauf (macht GitHub automatisch)")
    p.add_argument("--trocken", action="store_true", help="nur anzeigen, nichts posten")
    p.add_argument("--jetzt", help="Uhr vorstellen, z. B. 2026-12-01T08:00 (nur mit --trocken sinnvoll)")
    p = sub.add_parser("test-insta", help="Machbarkeitstest Instagram (postet nichts)")
    p.add_argument("--datei", default="test_01.mp4")
    p = sub.add_parser("test-buffer", help="Machbarkeitstest Buffer (plant ein und löscht sofort)")
    p.add_argument("ziel", help="tiktok_acc1 oder eine Kanal-ID")
    p.add_argument("--datei", default="test_01.mp4")
    sub.add_parser("ig-link", help="Plan B: Login-Link für Instagram ausgeben")
    sub.add_parser("ig-token", help="Plan B: Code aus der .env gegen einen 60-Tage-Token tauschen")
    sub.add_parser("geplante", help="geplante echte Reels posten (macht GitHub automatisch)")
    p = sub.add_parser("rohdaten", help="alle Zahlen roh in einen Ordner legen (Wochenreport Marketing)")
    p.add_argument("ziel")
    sub.add_parser("analyse", help="Wie laufen die Videos? Bericht nach analyse/bericht.md")
    p = sub.add_parser("takt", help="Taktgeber: stundenlang wach bleiben und pünktlich posten (macht GitHub)")
    p.add_argument("--minuten", type=int, default=240)
    sub.add_parser("hub-schluessel", help="Schlüssel für geplante Reels einrichten (einmalig)")
    p = sub.add_parser("hub", help="Reel-Hub im Browser öffnen (echte Reels posten)")
    p.add_argument("--ohne-browser", action="store_true")
    args = parser.parse_args(argv)

    cfg = konf.laden()
    befehle = {"einlesen": einlesen, "plan": plan_zeigen, "pruefen": pruefen, "start": start, "stop": stop,
               "status": status, "tick": tick, "ig-link": ig_link, "hub": hub_starten, "geplante": geplante, "takt": takt, "analyse": analyse, "rohdaten": rohdaten, "hub-schluessel": hub_schluessel, "ig-token": ig_token, "test-insta": test_insta, "test-buffer": test_buffer}
    try:
        return befehle[args.befehl](cfg, args)
    except PosterFehler as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1

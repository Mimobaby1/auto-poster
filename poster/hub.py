"""Hub: kleine Seite im Browser, um Videos als ECHTES Reel auf den Main-Insta zu posten.

Läuft nur auf dem Mac (127.0.0.1). Quelle: eigenes Video per Drag & Drop oder ein Promo aus
1_vor_drop / 2_nach_drop (über die Nummer). Caption schreibst du, die Hashtags kommen automatisch.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import re
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

from . import config as konf
from . import geplant as gp
from . import instagram as ig
from .fehler import PosterFehler

GRUPPEN = {"vor": ("vor_drop", "1_vor_drop", "Vor dem Drop"), "nach": ("nach_drop", "2_nach_drop", "Nach dem Drop")}
MAX_UPLOAD = 1024 ** 3          # 1 GB
ERLAUBTE_HOSTS = ("127.0.0.1", "localhost")
SEITE = Path(__file__).with_name("hub.html")


# ---------- Promos aus dem Kmas-Ordner ----------

def promos_laden(ordner: Path) -> List[dict]:
    """Liest kampagne.csv und gibt die Vor-/Nach-Drop-Promos mit Nummer, Titel und Dateien zurück."""
    csv_pfad = ordner / "kampagne.csv"
    if not csv_pfad.exists():
        return []
    gruppen = {v[0]: k for k, v in GRUPPEN.items()}
    ergebnis = []
    with csv_pfad.open(encoding="utf-8-sig", newline="") as f:
        for z in csv.DictReader(f, delimiter=";"):
            kurz = gruppen.get(z.get("Gruppe", ""))
            if not kurz:
                continue
            nr = int(z["Nr"])
            mit, ohne = ordner / z["Datei mit Song"], ordner / z["Datei ohne Song"]
            ergebnis.append({
                "id": f"{kurz}_{nr:02d}", "gruppe": kurz, "nr": nr, "titel": z.get("Titel", ""),
                "konzept": z.get("Konzept", ""), "laenge": z.get("Länge (s)", ""),
                "hooks": [h.strip() for h in z.get("Hook-Vorschläge", "").split("|") if h.strip()],
                "mit_song": str(mit) if mit.exists() else "", "ohne_song": str(ohne) if ohne.exists() else "",
            })
    return ergebnis


# ---------- Hashtags ----------

def hashtags(caption: str, fest: List[str], wechselnd: List[str], anzahl: int, zufall: random.Random = None) -> List[str]:
    """Feste Tags + zufällige aus dem Pool, ohne Tags, die schon in der Caption stehen."""
    zufall = zufall or random.Random()
    schon = {t.lower() for t in re.findall(r"#\w+", caption)}
    tags = [t for t in fest if t.lower() not in schon][:anzahl]
    pool = [t for t in wechselnd if t.lower() not in schon and t not in tags]
    zufall.shuffle(pool)
    return tags + pool[: max(0, anzahl - len(tags))]


def caption_bauen(text: str, tags: List[str]) -> str:
    text = text.strip()
    tags = [t if t.startswith("#") else "#" + t for t in tags if t.strip("# ")]
    return (text + ("\n\n" if text else "") + " ".join(tags)).strip()


# ---------- Verlauf ----------

class Verlauf:
    def __init__(self, pfad: Path):
        self.pfad = pfad
        self.lock = threading.Lock()

    def alle(self) -> List[dict]:
        if not self.pfad.exists():
            return []
        return json.loads(self.pfad.read_text(encoding="utf-8"))

    def eintragen(self, eintrag: dict) -> None:
        with self.lock:
            daten = self.alle()
            daten.append(eintrag)
            self.pfad.parent.mkdir(parents=True, exist_ok=True)
            self.pfad.write_text(json.dumps(daten, indent=2, ensure_ascii=False), encoding="utf-8")

    def schon_gepostet(self, fingerabdruck: str) -> Optional[dict]:
        return next((e for e in reversed(self.alle()) if e.get("fingerabdruck") == fingerabdruck), None)


def fingerabdruck(pfad: Path) -> str:
    h = hashlib.sha256()
    with pfad.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---------- Posten im Hintergrund ----------

class Auftraege:
    def __init__(self, insta_fabrik, verlauf: Verlauf):
        self.insta_fabrik = insta_fabrik      # () -> Instagram
        self.verlauf = verlauf
        self.status: Dict[str, dict] = {}
        self.lock = threading.Lock()

    def _setzen(self, aid: str, **werte) -> None:
        with self.lock:
            self.status[aid].update(werte)

    def starten(self, pfad: Path, caption: str, quelle: str, fp: str) -> str:
        aid = uuid.uuid4().hex[:10]
        self.status[aid] = {"schritt": "start", "text": "Startet …", "fertig": False, "fehler": ""}
        threading.Thread(target=self._posten, args=(aid, pfad, caption, quelle, fp), daemon=True).start()
        return aid

    def _posten(self, aid: str, pfad: Path, caption: str, quelle: str, fp: str) -> None:
        try:
            insta = self.insta_fabrik()
            self._setzen(aid, schritt="container", text="Reel wird bei Instagram angelegt …")
            container, uri = insta.echtes_reel_container(caption)
            self._setzen(aid, schritt="upload", text="Video wird zu Instagram hochgeladen …")
            insta.datei_hochladen(uri, pfad)
            self._setzen(aid, schritt="verarbeiten", text="Instagram verarbeitet das Video …")
            code = insta.warten_bis_fertig(container)
            if code != ig.FINISHED:
                raise PosterFehler(f"Instagram meldet {code} – bitte nochmal versuchen.")
            self._setzen(aid, schritt="posten", text="Wird veröffentlicht …")
            media_id = insta.veroeffentlichen(container)
            link = insta.permalink(media_id)
            self.verlauf.eintragen({"zeit": datetime.now().isoformat(timespec="seconds"), "quelle": quelle,
                                    "caption": caption, "media_id": media_id, "link": link, "fingerabdruck": fp})
            self._setzen(aid, schritt="fertig", text="Gepostet ✓", fertig=True, link=link)
        except Exception as exc:  # noqa: BLE001 – Fehler landet in der Oberfläche
            self._setzen(aid, schritt="fehler", text="Hat nicht geklappt", fertig=True, fehler=str(exc))


# ---------- HTTP ----------

class Hub:
    def __init__(self, cfg: konf.Config, insta_fabrik=None, git: bool = True):
        self.cfg = cfg
        roh = json.loads(cfg.pfad.read_text(encoding="utf-8")).get("hub", {})
        promos = Path(roh.get("promos", ""))
        self.promo_ordner = promos if promos.is_absolute() else (cfg.root / promos).resolve()
        self.port = int(roh.get("port", 8765))
        self.fest = roh.get("hashtags_fest", [])
        self.wechselnd = roh.get("hashtags_wechselnd", [])
        self.anzahl = int(roh.get("hashtags_anzahl", 5))
        self.daten = cfg.root / "hub_daten"
        self.uploads = self.daten / "uploads"
        self.verlauf = Verlauf(self.daten / "verlauf.json")
        self.auftraege = Auftraege(insta_fabrik or self._insta, self.verlauf)
        self.ablage = gp.Ablage(cfg.root, cfg.tz, git=git)

    def _insta(self) -> ig.Instagram:
        token = konf.geheimnis("IG_ACCESS_TOKEN", self.cfg.root)
        user = konf.geheimnis("IG_USER_ID", self.cfg.root)
        insta = ig.aus_umgebung(ig.http_client(), self.cfg.ig_api_version, token, user)
        if insta is None:
            raise PosterFehler("Instagram ist nicht eingerichtet (IG_ACCESS_TOKEN in der .env).")
        return insta

    def promos(self) -> List[dict]:
        return promos_laden(self.promo_ordner)

    def quelle_aufloesen(self, quelle: str, mit_song: bool = True) -> Path:
        """'promo:vor_03' oder 'upload:<dateiname>' → Pfad. Nur Dateien aus den zwei erlaubten Orten."""
        art, _, wert = quelle.partition(":")
        if art == "promo":
            p = next((x for x in self.promos() if x["id"] == wert), None)
            datei = p and (p["mit_song"] if mit_song else p["ohne_song"])
            if not datei:
                raise PosterFehler(f"Promo {wert} {'mit' if mit_song else 'ohne'} Song nicht gefunden.")
            return Path(datei)
        if art == "upload":
            name = Path(wert).name
            pfad = self.uploads / name
            if not name or not pfad.exists():
                raise PosterFehler("Hochgeladene Datei nicht gefunden – bitte nochmal reinziehen.")
            return pfad
        raise PosterFehler("Unbekannte Quelle.")

    def doppelt(self, fp: str) -> Optional[dict]:
        """Wurde dieses Video schon gepostet oder ist es schon geplant?"""
        frueher = self.verlauf.schon_gepostet(fp)
        if frueher:
            return {"zeit": frueher["zeit"], "art": "gepostet"}
        for e in self.ablage.alle():
            if e.get("fingerabdruck") == fp and e["status"] not in (gp.ABGEBROCHEN, gp.FEHLER):
                return {"zeit": e.get("gepostet_um") or e["zeit"],
                        "art": "gepostet" if e["status"] == gp.GEPOSTET else "geplant"}
        return None

    def handler(self):
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _host_ok(self) -> bool:
                host = (self.headers.get("Host") or "").split(":")[0]
                return host in ERLAUBTE_HOSTS

            def _json(self, data, code=200):
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _fehler(self, text, code=400):
                self._json({"fehler": text}, code)

            def do_GET(self):  # noqa: N802
                if not self._host_ok():
                    return self._fehler("Falscher Host", 403)
                url = urlparse(self.path)
                q = parse_qs(url.query)
                if url.path == "/":
                    body = SEITE.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                if url.path == "/api/promos":
                    verlauf = hub.verlauf.alle()
                    liste = []
                    for p in hub.promos():
                        gepostet = [e for e in verlauf if e.get("quelle", "").startswith(f"promo:{p['id']}")]
                        liste.append({**{k: v for k, v in p.items() if k not in ("mit_song", "ohne_song")},
                                      "hat_mit": bool(p["mit_song"]), "hat_ohne": bool(p["ohne_song"]),
                                      "gepostet": gepostet[-1]["zeit"] if gepostet else ""})
                    return self._json({"promos": liste, "gruppen": {k: v[2] for k, v in GRUPPEN.items()}})
                if url.path == "/api/hashtags":
                    caption = (q.get("caption") or [""])[0]
                    return self._json({"tags": hashtags(caption, hub.fest, hub.wechselnd, hub.anzahl)})
                if url.path == "/api/konto":
                    try:
                        return self._json({"name": hub._insta().ich().get("username", "")})
                    except Exception as exc:  # noqa: BLE001
                        return self._json({"name": "", "fehler": str(exc)})
                if url.path == "/api/geplant":
                    if hub.ablage.git:
                        gp.git_holen(hub.cfg.root)
                    liste = [{k: e.get(k, "") for k in ("id", "zeit", "caption", "status", "link", "fehler")}
                             for e in hub.ablage.alle() if e["status"] != gp.ABGEBROCHEN]
                    return self._json({"geplant": liste})
                if url.path == "/api/verlauf":
                    return self._json({"verlauf": list(reversed(hub.verlauf.alle()))[:20]})
                if url.path.startswith("/api/auftrag/"):
                    st = hub.auftraege.status.get(url.path.rsplit("/", 1)[1])
                    return self._json(st) if st else self._fehler("Unbekannter Auftrag", 404)
                if url.path.startswith("/media/"):
                    quelle = unquote(url.path[len("/media/"):])
                    try:
                        pfad = hub.quelle_aufloesen(quelle, (q.get("song") or ["1"])[0] == "1")
                    except PosterFehler as exc:
                        return self._fehler(str(exc), 404)
                    return self._datei(pfad)
                return self._fehler("Nicht gefunden", 404)

            def _datei(self, pfad: Path):
                groesse = pfad.stat().st_size
                start, ende = 0, groesse - 1
                bereich = self.headers.get("Range", "")
                m = re.match(r"bytes=(\d*)-(\d*)", bereich)
                if m and (m.group(1) or m.group(2)):
                    if m.group(1):
                        start = int(m.group(1))
                        ende = int(m.group(2)) if m.group(2) else ende
                    else:
                        start = max(0, groesse - int(m.group(2)))
                    ende = min(ende, groesse - 1)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{ende}/{groesse}")
                else:
                    self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(ende - start + 1))
                self.end_headers()
                with pfad.open("rb") as f:
                    f.seek(start)
                    rest = ende - start + 1
                    try:
                        while rest > 0:
                            block = f.read(min(1 << 20, rest))
                            if not block:
                                break
                            self.wfile.write(block)
                            rest -= len(block)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            def do_POST(self):  # noqa: N802
                # Nur vom Hub selbst: eigener Header (fremde Seiten können ihn ohne Erlaubnis nicht setzen)
                if not self._host_ok() or self.headers.get("X-Hub") != "1":
                    return self._fehler("Nicht erlaubt", 403)
                url = urlparse(self.path)
                laenge = int(self.headers.get("Content-Length") or 0)
                if url.path == "/api/upload":
                    if laenge <= 0 or laenge > MAX_UPLOAD:
                        return self._fehler("Datei leer oder größer als 1 GB.")
                    roh_name = unquote(self.headers.get("X-Dateiname", "video.mp4"))
                    name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(roh_name).name)[-80:] or "video.mp4"
                    typ = self.headers.get("X-Typ", "")
                    if not name.lower().endswith((".mp4", ".mov", ".m4v")):
                        if not typ.startswith("video/"):
                            return self._fehler("Bitte ein Video (.mp4 oder .mov).")
                        name += ".mov" if "quicktime" in typ else ".mp4"
                    hub.uploads.mkdir(parents=True, exist_ok=True)
                    ziel = hub.uploads / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
                    rest = laenge
                    with ziel.open("wb") as f:
                        while rest > 0:
                            block = self.rfile.read(min(1 << 20, rest))
                            if not block:
                                break
                            f.write(block)
                            rest -= len(block)
                    if rest:
                        ziel.unlink(missing_ok=True)
                        return self._fehler("Upload abgebrochen.")
                    return self._json({"quelle": f"upload:{ziel.name}", "name": roh_name})
                if url.path in ("/api/posten", "/api/planen"):
                    try:
                        daten = json.loads(self.rfile.read(laenge) or b"{}")
                        pfad = hub.quelle_aufloesen(daten.get("quelle", ""), bool(daten.get("mit_song", True)))
                    except (ValueError, PosterFehler) as exc:
                        return self._fehler(str(exc))
                    caption = caption_bauen(daten.get("text", ""), daten.get("tags", []))
                    if len(caption) > 2200:
                        return self._fehler("Caption ist länger als 2200 Zeichen.")
                    fp = fingerabdruck(pfad)
                    frueher = hub.doppelt(fp)
                    if frueher and not daten.get("trotzdem"):
                        return self._json({"doppelt": frueher})
                    quelle = daten["quelle"] + ("" if daten["quelle"].startswith("upload:") else
                                                (":mit_song" if daten.get("mit_song", True) else ":ohne_song"))
                    if url.path == "/api/posten":
                        return self._json({"auftrag": hub.auftraege.starten(pfad, caption, quelle, fp)})
                    try:
                        zeit = datetime.fromisoformat(daten.get("zeit", "")).replace(tzinfo=hub.cfg.tz)
                        schluessel = gp.schluessel_aus_umgebung(hub.cfg.root)
                        if not schluessel:
                            raise PosterFehler("Planen ist noch nicht eingerichtet (HUB_SCHLUESSEL fehlt).")
                        e = hub.ablage.planen(pfad, caption, zeit, quelle, fp, schluessel)
                    except ValueError:
                        return self._fehler("Bitte Datum und Uhrzeit auswählen.")
                    except PosterFehler as exc:
                        return self._fehler(str(exc))
                    return self._json({"geplant": {"id": e["id"], "zeit": e["zeit"]}})
                if url.path == "/api/entfernen":
                    try:
                        quelle = json.loads(self.rfile.read(laenge) or b"{}").get("quelle", "")
                        if not quelle.startswith("upload:"):
                            raise PosterFehler("Nur eigene Videos können gelöscht werden.")
                        hub.quelle_aufloesen(quelle).unlink()
                    except (ValueError, PosterFehler) as exc:
                        return self._fehler(str(exc))
                    return self._json({"ok": True})
                if url.path == "/api/verschieben":
                    try:
                        daten = json.loads(self.rfile.read(laenge) or b"{}")
                        zeit = datetime.fromisoformat(daten.get("zeit", "")).replace(tzinfo=hub.cfg.tz)
                        e = hub.ablage.verschieben(daten.get("id", ""), zeit)
                    except ValueError:
                        return self._fehler("Bitte Datum und Uhrzeit auswählen.")
                    except PosterFehler as exc:
                        return self._fehler(str(exc))
                    return self._json({"ok": True, "zeit": e["zeit"]})
                if url.path == "/api/abbrechen":
                    try:
                        hub.ablage.abbrechen(json.loads(self.rfile.read(laenge) or b"{}").get("id", ""))
                    except (ValueError, PosterFehler) as exc:
                        return self._fehler(str(exc))
                    return self._json({"ok": True})
                return self._fehler("Nicht gefunden", 404)

        return Handler

    def starten(self, browser_oeffnen: bool = True) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", self.port), self.handler())
        url = f"http://127.0.0.1:{self.port}/"
        print(f"Hub läuft: {url}  (Fenster offen lassen, beenden mit Ctrl+C)")
        if browser_oeffnen:
            threading.Timer(0.6, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()

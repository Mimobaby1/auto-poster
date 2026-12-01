"""Geplante echte Reels: Der Hub legt das Video verschlüsselt im Repo ab, GitHub postet es zur Uhrzeit.

Ordner `geplant/` im Repo:
  <id>.json      Zeit, Caption, Status (geplant / wird_gepostet / gepostet / fehler / abgebrochen)
  <id>.bin       das Video, verschlüsselt (AES-GCM, Schlüssel HUB_SCHLUESSEL nur in .env und GitHub-Secret)
Nach dem Posten wird die .bin gelöscht.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import instagram as ig
from .fehler import PosterFehler

GEPLANT = "geplant"
WIRD_GEPOSTET = "wird_gepostet"
GEPOSTET = "gepostet"
FEHLER = "fehler"
ABGEBROCHEN = "abgebrochen"
MAX_VIDEO = 95 * 1024 * 1024     # GitHub nimmt keine Dateien über 100 MB
MAX_VERSUCHE = 3
MIN_VORLAUF = timedelta(minutes=5)


# ---------- Schlüssel ----------

def neuer_schluessel() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def _aes(schluessel: str) -> AESGCM:
    try:
        roh = base64.urlsafe_b64decode(schluessel.encode())
    except Exception as exc:  # noqa: BLE001
        raise PosterFehler("HUB_SCHLUESSEL ist ungültig.") from exc
    if len(roh) != 32:
        raise PosterFehler("HUB_SCHLUESSEL ist ungültig.")
    return AESGCM(roh)


def verschluesseln(daten: bytes, schluessel: str) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + _aes(schluessel).encrypt(nonce, daten, b"reel")


def entschluesseln(daten: bytes, schluessel: str) -> bytes:
    try:
        return _aes(schluessel).decrypt(daten[:12], daten[12:], b"reel")
    except Exception as exc:  # noqa: BLE001
        raise PosterFehler("Video ließ sich nicht entschlüsseln (falscher HUB_SCHLUESSEL?).") from exc


# ---------- Git ----------

def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True)


def git_holen(root: Path) -> None:
    _git(root, "pull", "-q", "--rebase", "--autostash", check=False)


def git_senden(root: Path, nachricht: str) -> None:
    _git(root, "add", "-A", GEPLANT)
    if _git(root, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return
    _git(root, "commit", "-q", "-m", nachricht, "--", GEPLANT)
    for _ in range(3):
        if _git(root, "push", "-q", check=False).returncode == 0:
            return
        _git(root, "pull", "-q", "--rebase", "--autostash", check=False)
    raise PosterFehler("Konnte nicht zu GitHub hochladen – Internet prüfen und nochmal versuchen.")


# ---------- Ablage ----------

class Ablage:
    def __init__(self, root: Path, tz, git: bool = True):
        self.root = root
        self.ordner = root / GEPLANT
        self.tz = tz
        self.git = git

    def _json(self, pid: str) -> Path:
        return self.ordner / f"{pid}.json"

    def lesen(self, pid: str) -> dict:
        return json.loads(self._json(pid).read_text(encoding="utf-8"))

    def schreiben(self, eintrag: dict) -> None:
        self.ordner.mkdir(exist_ok=True)
        self._json(eintrag["id"]).write_text(json.dumps(eintrag, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def alle(self) -> List[dict]:
        if not self.ordner.exists():
            return []
        eintraege = [json.loads(p.read_text(encoding="utf-8")) for p in self.ordner.glob("*.json")]
        return sorted(eintraege, key=lambda e: e["zeit"])

    def planen(self, video: Path, caption: str, zeit: datetime, quelle: str, fingerabdruck: str,
               schluessel: str, jetzt: Optional[datetime] = None) -> dict:
        jetzt = jetzt or datetime.now(self.tz)
        if zeit.tzinfo is None:
            zeit = zeit.replace(tzinfo=self.tz)
        if zeit < jetzt + MIN_VORLAUF:
            raise PosterFehler("Die Uhrzeit muss mindestens 5 Minuten in der Zukunft liegen.")
        if video.stat().st_size > MAX_VIDEO:
            raise PosterFehler("Das Video ist größer als 95 MB – zum Planen bitte kleiner exportieren.")
        if self.git:
            git_holen(self.root)
        pid = zeit.strftime("%Y%m%d-%H%M") + "-" + secrets.token_hex(3)
        self.ordner.mkdir(exist_ok=True)
        (self.ordner / f"{pid}.bin").write_bytes(verschluesseln(video.read_bytes(), schluessel))
        eintrag = {"id": pid, "zeit": zeit.isoformat(timespec="minutes"), "caption": caption, "quelle": quelle,
                   "fingerabdruck": fingerabdruck, "status": GEPLANT, "versuche": 0,
                   "geplant_am": jetzt.isoformat(timespec="seconds")}
        self.schreiben(eintrag)
        if self.git:
            git_senden(self.root, f"hub: Reel geplant für {zeit:%d.%m. %H:%M}")
        return eintrag

    def abbrechen(self, pid: str) -> None:
        if self.git:
            git_holen(self.root)
        if not self._json(pid).exists():
            raise PosterFehler("Diesen geplanten Post gibt es nicht mehr.")
        eintrag = self.lesen(pid)
        if eintrag["status"] != GEPLANT:
            raise PosterFehler("Der Post läuft schon oder ist fertig – abbrechen geht nicht mehr.")
        eintrag["status"] = ABGEBROCHEN
        self.schreiben(eintrag)
        (self.ordner / f"{pid}.bin").unlink(missing_ok=True)
        if self.git:
            git_senden(self.root, "hub: geplantes Reel abgebrochen")

    def verschieben(self, pid: str, zeit: datetime, jetzt: Optional[datetime] = None) -> dict:
        """Neue Uhrzeit für einen geplanten Post. Geht nur, solange er noch nicht läuft."""
        jetzt = jetzt or datetime.now(self.tz)
        if zeit.tzinfo is None:
            zeit = zeit.replace(tzinfo=self.tz)
        if zeit < jetzt + MIN_VORLAUF:
            raise PosterFehler("Die Uhrzeit muss mindestens 5 Minuten in der Zukunft liegen.")
        if self.git:
            git_holen(self.root)
        if not self._json(pid).exists():
            raise PosterFehler("Diesen geplanten Post gibt es nicht mehr.")
        eintrag = self.lesen(pid)
        if eintrag["status"] != GEPLANT:
            raise PosterFehler("Der Post läuft schon oder ist fertig – die Zeit lässt sich nicht mehr ändern.")
        alt = datetime.fromisoformat(eintrag["zeit"])
        eintrag["zeit"] = zeit.isoformat(timespec="minutes")
        self._setzen(eintrag, f"hub: Reel verschoben von {alt:%d.%m. %H:%M} auf {zeit:%d.%m. %H:%M}")
        return eintrag

    def _setzen(self, eintrag: dict, nachricht: str, **werte) -> None:
        eintrag.update(werte)
        self.schreiben(eintrag)
        if self.git:
            git_senden(self.root, nachricht)

    # ---------- GitHub-Lauf ----------
    def faellige_posten(self, insta: Optional[ig.Instagram], schluessel: str, jetzt: Callable[[], datetime],
                        log: Callable[[str], None] = print) -> int:
        fehler = 0
        for e in self.alle():
            if e["status"] not in (GEPLANT, WIRD_GEPOSTET) or datetime.fromisoformat(e["zeit"]) > jetzt():
                continue
            try:
                if insta is None:
                    raise PosterFehler("Instagram ist nicht eingerichtet (IG_ACCESS_TOKEN).")
                self._ein_reel(e, insta, schluessel, log)
            except PosterFehler as exc:
                fehler += 1
                versuche = int(e.get("versuche", 0)) + 1
                status = FEHLER if versuche >= MAX_VERSUCHE else e["status"]
                self._setzen(e, f"hub: Fehler bei {e['id']}", status=status, versuche=versuche, fehler=str(exc))
                log(f"FEHLER {e['id']} (Versuch {versuche}/{MAX_VERSUCHE}): {exc}")
        return 1 if fehler else 0

    def _ein_reel(self, e: dict, insta: ig.Instagram, schluessel: str, log) -> None:
        container = e.get("container_id")
        if container:
            code = insta.container_status(container).get("status_code", "")
            if code == ig.PUBLISHED:
                return self._fertig(e, insta, "")
            if code in (ig.FINISHED,) and e["status"] == WIRD_GEPOSTET:
                return self._veroeffentlichen(e, insta, container)
            container = None    # abgelaufen, Fehler oder hängengeblieben: neu anlegen
        bin_pfad = self.ordner / f"{e['id']}.bin"
        if not bin_pfad.exists():
            raise PosterFehler("Die Videodatei fehlt im Repo.")
        video = entschluesseln(bin_pfad.read_bytes(), schluessel)
        container, uri = insta.echtes_reel_container(e["caption"])
        self._setzen(e, f"hub: {e['id']} wird gepostet", status=WIRD_GEPOSTET, container_id=container)
        with tempfile.TemporaryDirectory() as tmp:
            pfad = Path(tmp) / "reel.mp4"
            pfad.write_bytes(video)
            insta.datei_hochladen(uri, pfad)
        code = insta.warten_bis_fertig(container)
        if code != ig.FINISHED:
            self._setzen(e, f"hub: {e['id']} Container {code}", container_id=None)
            raise PosterFehler(f"Instagram meldet {code} – nächster Lauf versucht es neu.")
        self._veroeffentlichen(e, insta, container)
        log(f"{e['id']}: als echtes Reel gepostet")

    def _veroeffentlichen(self, e: dict, insta: ig.Instagram, container: str) -> None:
        media_id = insta.veroeffentlichen(container)
        self._fertig(e, insta, media_id)

    def _fertig(self, e: dict, insta: ig.Instagram, media_id: str) -> None:
        (self.ordner / f"{e['id']}.bin").unlink(missing_ok=True)
        link = insta.permalink(media_id) if media_id else ""
        self._setzen(e, f"hub: {e['id']} gepostet", status=GEPOSTET, media_id=media_id, link=link, fehler="",
                     gepostet_um=datetime.now(self.tz).isoformat(timespec="seconds"))


def schluessel_aus_umgebung(root: Path) -> str:
    from .config import geheimnis
    return os.environ.get("HUB_SCHLUESSEL", "") or geheimnis("HUB_SCHLUESSEL", root)

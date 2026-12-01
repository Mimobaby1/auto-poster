import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from poster import geplant as gp
from poster import instagram as ig
from poster.fehler import PosterFehler

BER = ZoneInfo("Europe/Berlin")
JETZT = datetime(2026, 12, 2, 12, 0, tzinfo=BER)


class FakeInsta:
    def __init__(self):
        self.container = {}
        self.hochgeladen = []
        self.publiziert = []
        self.captions = []
        self.abbruch = False

    def echtes_reel_container(self, caption):
        cid = f"c{len(self.captions) + 1}"
        self.captions.append(caption)
        self.container[cid] = ig.IN_PROGRESS
        return cid, "https://up/" + cid

    def datei_hochladen(self, uri, pfad):
        self.hochgeladen.append(pfad.read_bytes())
        self.container[uri.rsplit("/", 1)[1]] = ig.FINISHED

    def container_status(self, cid):
        return {"status_code": self.container[cid]}

    def warten_bis_fertig(self, cid):
        return self.container[cid]

    def veroeffentlichen(self, cid):
        self.container[cid] = ig.PUBLISHED
        self.publiziert.append(cid)
        if self.abbruch:
            raise KeyboardInterrupt
        return "m1"

    def permalink(self, mid):
        return "https://instagram.com/reel/abc"


@pytest.fixture
def ablage(tmp_path):
    return gp.Ablage(tmp_path, BER, git=False)


@pytest.fixture
def video(tmp_path):
    p = tmp_path / "v.mp4"
    p.write_bytes(b"VIDEO-DATEN" * 100)
    return p


def test_verschluesselung_rundweg():
    k = gp.neuer_schluessel()
    geheim = gp.verschluesseln(b"hallo", k)
    assert b"hallo" not in geheim and gp.entschluesseln(geheim, k) == b"hallo"
    with pytest.raises(PosterFehler):
        gp.entschluesseln(geheim, gp.neuer_schluessel())


def test_planen_legt_nur_verschluesselt_ab(ablage, video):
    k = gp.neuer_schluessel()
    e = ablage.planen(video, "cap #realman", datetime(2026, 12, 3, 18, 30), "upload:v.mp4", "fp", k, jetzt=JETZT)
    assert e["zeit"] == "2026-12-03T18:30+01:00" and e["status"] == gp.GEPLANT
    bin_ = (ablage.ordner / f"{e['id']}.bin").read_bytes()
    assert b"VIDEO-DATEN" not in bin_


def test_planen_nicht_in_vergangenheit(ablage, video):
    with pytest.raises(PosterFehler):
        ablage.planen(video, "c", datetime(2026, 12, 2, 12, 3), "q", "fp", gp.neuer_schluessel(), jetzt=JETZT)


def test_faellig_wird_echt_gepostet_und_datei_geloescht(ablage, video):
    k = gp.neuer_schluessel()
    e = ablage.planen(video, "cap", datetime(2026, 12, 2, 18, 0), "q", "fp", k, jetzt=JETZT)
    insta = FakeInsta()
    assert ablage.faellige_posten(insta, k, lambda: JETZT + timedelta(hours=5), log=lambda *_: None) == 0
    assert insta.publiziert == []                          # noch nicht dran
    assert ablage.faellige_posten(insta, k, lambda: JETZT + timedelta(hours=6, minutes=7), log=lambda *_: None) == 0
    assert insta.hochgeladen == [video.read_bytes()] and insta.captions == ["cap"]
    fertig = ablage.lesen(e["id"])
    assert fertig["status"] == gp.GEPOSTET and fertig["link"]
    assert not (ablage.ordner / f"{e['id']}.bin").exists()
    ablage.faellige_posten(insta, k, lambda: JETZT + timedelta(days=1), log=lambda *_: None)
    assert len(insta.publiziert) == 1


def test_kein_doppelpost_nach_abbruch(ablage, video):
    k = gp.neuer_schluessel()
    e = ablage.planen(video, "cap", datetime(2026, 12, 2, 13, 0), "q", "fp", k, jetzt=JETZT)
    insta = FakeInsta()
    insta.abbruch = True
    with pytest.raises(KeyboardInterrupt):
        ablage.faellige_posten(insta, k, lambda: JETZT + timedelta(hours=2), log=lambda *_: None)
    assert ablage.lesen(e["id"])["status"] == gp.WIRD_GEPOSTET
    insta.abbruch = False
    ablage.faellige_posten(insta, k, lambda: JETZT + timedelta(hours=2), log=lambda *_: None)
    assert len(insta.publiziert) == 1 and ablage.lesen(e["id"])["status"] == gp.GEPOSTET


def test_abbrechen(ablage, video):
    k = gp.neuer_schluessel()
    e = ablage.planen(video, "cap", datetime(2026, 12, 2, 13, 0), "q", "fp", k, jetzt=JETZT)
    ablage.abbrechen(e["id"])
    assert ablage.lesen(e["id"])["status"] == gp.ABGEBROCHEN
    insta = FakeInsta()
    ablage.faellige_posten(insta, k, lambda: JETZT + timedelta(hours=2), log=lambda *_: None)
    assert insta.publiziert == []
    with pytest.raises(PosterFehler):
        ablage.abbrechen(e["id"])


def test_falscher_schluessel_wird_fehler_nach_drei_versuchen(ablage, video):
    e = ablage.planen(video, "cap", datetime(2026, 12, 2, 13, 0), "q", "fp", gp.neuer_schluessel(), jetzt=JETZT)
    insta = FakeInsta()
    for _ in range(4):
        rc = ablage.faellige_posten(insta, gp.neuer_schluessel(), lambda: JETZT + timedelta(hours=2), log=lambda *_: None)
    assert ablage.lesen(e["id"])["status"] == gp.FEHLER and insta.captions == [] and rc == 0


def test_verschieben(ablage, video):
    k = gp.neuer_schluessel()
    e = ablage.planen(video, "cap", datetime(2026, 12, 2, 13, 0), "q", "fp", k, jetzt=JETZT)
    neu = ablage.verschieben(e["id"], datetime(2026, 12, 4, 19, 30), jetzt=JETZT)
    assert neu["zeit"] == "2026-12-04T19:30+01:00" and ablage.lesen(e["id"])["zeit"] == neu["zeit"]
    insta = FakeInsta()
    ablage.faellige_posten(insta, k, lambda: JETZT + timedelta(hours=2), log=lambda *_: None)
    assert insta.publiziert == []                       # alte Zeit vorbei, aber nichts gepostet
    ablage.faellige_posten(insta, k, lambda: datetime(2026, 12, 4, 19, 31, tzinfo=BER), log=lambda *_: None)
    assert len(insta.publiziert) == 1
    with pytest.raises(PosterFehler):                   # schon gepostet: nicht mehr verschiebbar
        ablage.verschieben(e["id"], datetime(2026, 12, 5, 12, 0), jetzt=JETZT)


def test_verschieben_nicht_in_vergangenheit(ablage, video):
    e = ablage.planen(video, "cap", datetime(2026, 12, 2, 13, 0), "q", "fp", gp.neuer_schluessel(), jetzt=JETZT)
    with pytest.raises(PosterFehler):
        ablage.verschieben(e["id"], datetime(2026, 12, 2, 12, 2), jetzt=JETZT)
    assert ablage.lesen(e["id"])["zeit"] == e["zeit"]

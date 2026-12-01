import json
import random
import threading
from http.client import HTTPConnection
from pathlib import Path

import httpx
import pytest

from poster import hub as hubmod
from poster import instagram as ig


def test_hashtags_fest_plus_wechselnd_ohne_doppelte():
    tags = hubmod.hashtags("neues reel #realman", ["#realman", "#kmasbaby", "#deutschrap"],
                           ["#rap", "#trap", "#newmusic"], 5, random.Random(1))
    assert tags[:2] == ["#kmasbaby", "#deutschrap"]
    assert "#realman" not in tags and len(tags) == 5 and len(set(tags)) == 5


def test_caption_bauen():
    assert hubmod.caption_bauen("  hallo  ", ["#a", "b", ""]) == "hallo\n\n#a #b"
    assert hubmod.caption_bauen("", ["#a"]) == "#a"


def test_echtes_reel_ohne_trial_params(tmp_path):
    gesendet = []

    def handler(req):
        gesendet.append((str(req.url), dict(req.headers), req.content))
        if req.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "c1", "uri": "https://rupload.facebook.com/ig-api-upload/v23.0/c1"})
        return httpx.Response(200, json={"success": True})

    video = tmp_path / "v.mp4"
    video.write_bytes(b"abc")
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        insta = ig.Instagram(http, "EAAgeheim", "17")
        cid, uri = insta.echtes_reel_container("cap")
        insta.datei_hochladen(uri, video)
    body = gesendet[0][2].decode()
    assert "trial_params" not in body and "upload_type=resumable" in body and "media_type=REELS" in body
    url, headers, inhalt = gesendet[1]
    assert url.startswith("https://rupload.facebook.com/") and inhalt == b"abc"
    assert headers["authorization"] == "OAuth EAAgeheim" and headers["file_size"] == "3" and headers["offset"] == "0"


KAMPAGNE = ("﻿Gruppe;Nr;Titel;Konzept;Länge (s);Song-Start;Song-Ende;Hook im Bild;Hook-Vorschläge;Lyrics;"
            "Datei mit Song;Datei ohne Song;Caption-Vorschlag\n"
            "vor_drop;1;Hook;x;8,4;0;0;;eins | zwei;keine;1_vor_drop/vor_01_mit.mp4;1_vor_drop/vor_01_ohne.mp4;c\n"
            "nach_drop;3;Action;x;7;0;0;;drei;keine;2_nach_drop/nach_03_mit.mp4;2_nach_drop/nach_03_ohne.mp4;c\n"
            "test;1;T;x;7;0;0;;;keine;3_test/a.mp4;3_test/b.mp4;c\n")


class FakeInsta:
    def __init__(self):
        self.captions = []

    def echtes_reel_container(self, caption):
        self.captions.append(caption)
        return "c1", "https://up"

    def datei_hochladen(self, uri, pfad):
        assert pfad.exists()

    def warten_bis_fertig(self, cid):
        return ig.FINISHED

    def veroeffentlichen(self, cid):
        return "m1"

    def permalink(self, mid):
        return "https://instagram.com/reel/x"


@pytest.fixture
def server(cfg, tmp_path):
    promos = tmp_path / "promos"
    for d in ("1_vor_drop", "2_nach_drop"):
        (promos / d).mkdir(parents=True)
    (promos / "kampagne.csv").write_text(KAMPAGNE, encoding="utf-8")
    (promos / "1_vor_drop/vor_01_mit.mp4").write_bytes(b"0123456789")
    (promos / "2_nach_drop/nach_03_mit.mp4").write_bytes(b"nach")
    data = json.loads(cfg.pfad.read_text())
    data["hub"] = {"promos": str(promos), "port": 0, "hashtags_fest": ["#realman"], "hashtags_wechselnd": ["#rap"],
                   "hashtags_anzahl": 2}
    cfg.pfad.write_text(json.dumps(data))
    fake = FakeInsta()
    h = hubmod.Hub(cfg, insta_fabrik=lambda: fake, git=False)
    srv = hubmod.ThreadingHTTPServer(("127.0.0.1", 0), h.handler())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], h, fake
    srv.shutdown()


def _req(port, methode, pfad, body=None, headers=None):
    c = HTTPConnection("127.0.0.1", port)
    c.request(methode, pfad, body=body, headers=headers or {})
    r = c.getresponse()
    return r.status, r.read(), r


def test_promos_nur_vor_und_nach(server):
    port, _, _ = server
    _, body, _ = _req(port, "GET", "/api/promos")
    ids = [p["id"] for p in json.loads(body)["promos"]]
    assert ids == ["vor_01", "nach_03"]


def test_post_ohne_hub_header_verboten(server):
    port, _, _ = server
    status, _, _ = _req(port, "POST", "/api/posten", json.dumps({"quelle": "promo:vor_01", "text": "x"}))
    assert status == 403


def test_fremder_host_verboten(server):
    port, _, _ = server
    status, _, _ = _req(port, "GET", "/api/promos", headers={"Host": "evil.example"})
    assert status == 403


def test_range_fuer_vorschau(server):
    port, _, _ = server
    status, body, r = _req(port, "GET", "/media/promo%3Avor_01?song=1", headers={"Range": "bytes=2-4"})
    assert status == 206 and body == b"234" and r.getheader("Content-Range") == "bytes 2-4/10"


def test_upload_pfad_kann_nicht_ausbrechen(server):
    _, h, _ = server
    with pytest.raises(hubmod.PosterFehler):
        h.quelle_aufloesen("upload:../../config.json")


def test_upload_und_posten_und_doppelt(server):
    import time
    port, h, fake = server
    status, body, _ = _req(port, "POST", "/api/upload", b"VIDEO", {"X-Hub": "1", "X-Dateiname": "mein%20clip.mov"})
    quelle = json.loads(body)["quelle"]
    assert status == 200 and quelle.startswith("upload:") and quelle.endswith("mein_clip.mov")
    nutz = json.dumps({"quelle": quelle, "text": "neues reel", "tags": ["#realman"]})
    _, body, _ = _req(port, "POST", "/api/posten", nutz, {"X-Hub": "1"})
    auftrag = json.loads(body)["auftrag"]
    for _ in range(50):
        st = json.loads(_req(port, "GET", f"/api/auftrag/{auftrag}")[1])
        if st["fertig"]:
            break
        time.sleep(0.05)
    assert st["schritt"] == "fertig" and st["link"]
    assert fake.captions == ["neues reel\n\n#realman"]
    _, body, _ = _req(port, "POST", "/api/posten", nutz, {"X-Hub": "1"})
    assert "doppelt" in json.loads(body)


def test_promo_ohne_song_fehlt(server):
    port, _, _ = server
    _, body, _ = _req(port, "POST", "/api/posten",
                      json.dumps({"quelle": "promo:vor_01", "mit_song": False, "text": "x"}), {"X-Hub": "1"})
    assert "fehler" in json.loads(body)


def test_planen_ueber_hub(server, monkeypatch):
    from poster import geplant as gp
    port, h, fake = server
    monkeypatch.setenv("HUB_SCHLUESSEL", gp.neuer_schluessel())
    nutz = {"quelle": "promo:vor_01", "mit_song": True, "text": "bald", "tags": ["#realman"], "zeit": "2099-01-01T18:30"}
    _, body, _ = _req(port, "POST", "/api/planen", json.dumps(nutz), {"X-Hub": "1"})
    assert json.loads(body)["geplant"]["zeit"].startswith("2099-01-01T18:30")
    _, body, _ = _req(port, "GET", "/api/geplant")
    liste = json.loads(body)["geplant"]
    assert len(liste) == 1 and liste[0]["caption"] == "bald\n\n#realman" and liste[0]["status"] == "geplant"
    _, body, _ = _req(port, "POST", "/api/planen", json.dumps(nutz), {"X-Hub": "1"})
    assert json.loads(body)["doppelt"]["art"] == "geplant"
    assert fake.captions == []      # nichts sofort gepostet
    _, body, _ = _req(port, "POST", "/api/verschieben", json.dumps({"id": liste[0]["id"], "zeit": "2099-01-02T20:15"}),
                      {"X-Hub": "1"})
    assert json.loads(body)["zeit"].startswith("2099-01-02T20:15")
    _, body, _ = _req(port, "POST", "/api/verschieben", json.dumps({"id": liste[0]["id"], "zeit": ""}), {"X-Hub": "1"})
    assert "fehler" in json.loads(body)
    _, body, _ = _req(port, "POST", "/api/abbrechen", json.dumps({"id": liste[0]["id"]}), {"X-Hub": "1"})
    assert json.loads(body) == {"ok": True}


def test_upload_ohne_endung_aber_videotyp(server):
    port, _, _ = server
    status, body, _ = _req(port, "POST", "/api/upload", b"V", {"X-Hub": "1", "X-Dateiname": "IMG_1234", "X-Typ": "video/quicktime"})
    assert status == 200 and json.loads(body)["quelle"].endswith("IMG_1234.mov")
    status, _, _ = _req(port, "POST", "/api/upload", b"V", {"X-Hub": "1", "X-Dateiname": "bild.jpg", "X-Typ": "image/jpeg"})
    assert status == 400


def test_eigenes_video_loeschen(server):
    port, h, _ = server
    _, body, _ = _req(port, "POST", "/api/upload", b"V", {"X-Hub": "1", "X-Dateiname": "falsch.mp4"})
    quelle = json.loads(body)["quelle"]
    pfad = h.quelle_aufloesen(quelle)
    assert pfad.exists()
    _, body, _ = _req(port, "POST", "/api/entfernen", json.dumps({"quelle": quelle}), {"X-Hub": "1"})
    assert json.loads(body) == {"ok": True} and not pfad.exists()
    # Promos aus dem Kmas-Ordner werden nie gelöscht
    status, _, _ = _req(port, "POST", "/api/entfernen", json.dumps({"quelle": "promo:vor_01"}), {"X-Hub": "1"})
    assert status == 400 and h.quelle_aufloesen("promo:vor_01").exists()
    status, _, _ = _req(port, "POST", "/api/entfernen", json.dumps({"quelle": "upload:../../config.json"}), {"X-Hub": "1"})
    assert status == 400

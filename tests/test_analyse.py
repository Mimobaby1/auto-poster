from datetime import datetime

from poster import analyse as an
from poster import state as st


class FakeBuffer:
    def __init__(self, posts):
        self.posts = posts

    def gesendet(self, kanal, ids=None):
        return [p for p in self.posts if p["kanal"] == kanal]


class FakeInsta:
    def reel_zahlen(self, media_id):
        return {"likes": 2, "comments": 0, "insights_fehlen": "(#10)"}


def _uhr(cfg, text):
    return datetime.fromisoformat(text).replace(tzinfo=cfg.tz)


def test_zahlen_neben_merkmale_und_warnung_bei_null(cfg):
    s = st.State(cfg.root / "state.json", git_sync=False)
    s.daten.update({
        "t01_insta_test_1": {"status": st.GEPOSTET, "media_id": "m1", "gepostet_um": "2026-12-01T08:00:00+01:00"},
        "t01_tiktok_acc1": {"status": st.EINGEPLANT, "buffer_id": "b1"},
        "t01_tiktok_acc3": {"status": st.EINGEPLANT, "buffer_id": "b3"},
        "t02_tiktok_acc3": {"status": st.EINGEPLANT, "buffer_id": "b4"},
    })
    buf = FakeBuffer([
        {"kanal": "k1", "id": "b1", "sentAt": "2026-12-01T17:00:00Z", "metricsUpdatedAt": "2026-12-03T09:00:00Z",
         "externalLink": "https://tiktok.com/@a/video/1?x=y", "zahlen": {"views": 0, "reactions": 0}},
        {"kanal": "k3", "id": "b3", "sentAt": "2026-12-01T17:00:00Z", "metricsUpdatedAt": "2026-12-03T09:00:00Z",
         "externalLink": "", "zahlen": {"views": 600, "reactions": 5, "averageTimeWatched": 3.4}},
        # nach dem letzten Nachzählen gepostet: noch keine Zahlen, keine falsche 0
        {"kanal": "k3", "id": "b4", "sentAt": "2026-12-02T17:00:00Z", "metricsUpdatedAt": "2026-12-01T09:00:00Z",
         "externalLink": "", "zahlen": {"views": 0}},
    ])
    jetzt = _uhr(cfg, "2026-12-03T12:00")
    zeilen = an.sammeln(cfg, s, buf, FakeInsta(), {"k1": "acc_eins", "k3": "acc_drei"}, jetzt)
    nach_id = {z["id"]: z for z in zeilen}
    assert set(nach_id) == {"t01_insta_test_1", "t01_tiktok_acc1", "t01_tiktok_acc3", "t02_tiktok_acc3"}
    drei = nach_id["t01_tiktok_acc3"]
    assert (drei["konto"], drei["video"], drei["views"], drei["likes"]) == ("acc_drei", "test_03", 600, 5)
    assert drei["watch_anteil"] == round(3.4 / drei["laenge_s"], 2)
    assert nach_id["t02_tiktok_acc3"]["views"] is None and "noch keine Zahlen" in nach_id["t02_tiktok_acc3"]["hinweis"]
    assert nach_id["t01_tiktok_acc1"]["link"] == "https://tiktok.com/@a/video/1"
    assert nach_id["t01_insta_test_1"]["likes"] == 2 and "instagram_manage_insights" in nach_id["t01_insta_test_1"]["hinweis"]

    text = an.bericht(zeilen, jetzt)
    assert "**acc_eins:** 1 Video(s) älter als 24 h mit **0 Aufrufen**" in text
    assert "Konto ohne Aufrufe" in text and "acc_drei:** 1 Video(s)" not in text

    ordner = an.speichern(cfg.root, zeilen, text, jetzt)
    assert an.stand(cfg.root) == "2026-12-03"
    assert (ordner / "daten.csv").read_text().startswith("id;tag;plattform")


def test_neue_spalte_des_cutters_wird_testmerkmal(cfg):
    csv_pfad = cfg.videos / "upload_plan.csv"
    zeilen_csv = csv_pfad.read_text(encoding="utf-8").splitlines()
    werte = iter(["ja", "nein"] * 10)
    csv_pfad.write_text("\n".join([zeilen_csv[0] + ";Text in 0,5 s"] + [z + ";" + next(werte) for z in zeilen_csv[1:]])
                        + "\n", encoding="utf-8")
    s = st.State(cfg.root / "state.json", git_sync=False)
    s.daten.update({"t01_tiktok_acc1": {"status": st.EINGEPLANT, "buffer_id": "b1"},
                    "t01_tiktok_acc2": {"status": st.EINGEPLANT, "buffer_id": "b2"}})
    buf = FakeBuffer([
        {"kanal": k, "id": b, "sentAt": "2026-12-01T17:00:00Z", "metricsUpdatedAt": "2026-12-03T09:00:00Z",
         "externalLink": "", "zahlen": {"views": v, "averageTimeWatched": w}}
        for k, b, v, w in (("k1", "b1", 500, 4.0), ("k2", "b2", 300, 2.0))])
    jetzt = _uhr(cfg, "2026-12-03T12:00")
    zeilen = an.sammeln(cfg, s, buf, None, {}, jetzt)
    text = an.bericht(zeilen, jetzt)
    assert "#### Testmerkmal: Text in 0,5 s" in text
    assert "| nein (wenig Daten) | 1 | 500 | 4.0 s" in text and "| ja (wenig Daten) | 1 | 300 | 2.0 s" in text  # acc1 = Zeile 4 = nein
    an.speichern(cfg.root, zeilen, text, jetzt)
    assert "Text in 0,5 s" in (cfg.root / "analyse" / "daten.csv").read_text().splitlines()[0]

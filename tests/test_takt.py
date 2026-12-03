import json
from datetime import datetime, timedelta

from poster import config as konf
from poster import state as st
from poster import takt as tk


def _uhr(cfg, text):
    return datetime.fromisoformat(text).replace(tzinfo=cfg.tz)


def _state(cfg, **eintraege):
    s = st.State(cfg.root / "state.json", git_sync=False)
    for pid, status in eintraege.items():
        s.daten[pid] = {"status": status}
    return s


def test_reel_wird_mit_vorlauf_faellig_und_nicht_doppelt(cfg):
    m = tk.Merker(tick=_uhr(cfg, "2026-12-01T07:00"))          # Buffer gerade aufgefüllt
    s = _state(cfg)
    assert tk.was_ist_faellig(cfg, s, [], _uhr(cfg, "2026-12-01T07:45"), m) == (False, False)
    assert tk.was_ist_faellig(cfg, s, [], _uhr(cfg, "2026-12-01T07:51"), m) == (True, False)
    m.tick = _uhr(cfg, "2026-12-01T07:51")
    # Reel schlug fehl und ist noch offen: nicht sofort wieder, erst nach 15 Minuten
    assert tk.was_ist_faellig(cfg, s, [], _uhr(cfg, "2026-12-01T07:55"), m) == (False, False)
    assert tk.was_ist_faellig(cfg, s, [], _uhr(cfg, "2026-12-01T08:06"), m) == (True, False)


def test_gepostetes_reel_loest_nichts_mehr_aus(cfg):
    m = tk.Merker(tick=_uhr(cfg, "2026-12-01T08:00"))
    s = _state(cfg, t01_insta_test_1=st.GEPOSTET)
    assert tk.was_ist_faellig(cfg, s, [], _uhr(cfg, "2026-12-01T08:30"), m) == (False, False)
    # nächster Slot 13:00 wird mit Vorlauf fällig, obwohl der letzte tick keine 15 Minuten her ist
    m.tick = _uhr(cfg, "2026-12-01T12:45")
    assert tk.was_ist_faellig(cfg, s, [], _uhr(cfg, "2026-12-01T12:51"), m)[0] is True


def test_buffer_stuendlich_nur_wenn_kampagne_aktiv(cfg):
    s = _state(cfg)
    m = tk.Merker(tick=_uhr(cfg, "2026-12-01T01:00"))
    assert tk.was_ist_faellig(cfg, s, [], _uhr(cfg, "2026-12-01T02:00"), m)[0] is True
    cfg.aktiv = False
    assert tk.was_ist_faellig(cfg, s, [], _uhr(cfg, "2026-12-01T09:00"), tk.Merker())[0] is False


def test_geplantes_hub_reel_puenktlich(cfg):
    cfg.aktiv = False
    e = [{"id": "a", "zeit": "2026-12-05T18:00+01:00", "status": "geplant"},
         {"id": "b", "zeit": "2026-12-05T10:00+01:00", "status": "abgebrochen"}]
    s = _state(cfg)
    m = tk.Merker()
    assert tk.was_ist_faellig(cfg, s, e, _uhr(cfg, "2026-12-05T17:59"), m) == (False, False)
    assert tk.was_ist_faellig(cfg, s, e, _uhr(cfg, "2026-12-05T18:00"), m) == (False, True)


def test_schleife_ruft_befehle_und_endet(cfg):
    (cfg.root / "geplant").mkdir()
    (cfg.root / "geplant" / "a.json").write_text(json.dumps(
        {"id": "a", "zeit": "2026-12-01T08:02+01:00", "status": "geplant"}))
    uhr = [_uhr(cfg, "2026-12-01T07:40")]
    aufrufe = []

    def befehl(name):
        aufrufe.append((name, f"{uhr[0]:%H:%M}"))
        if name == "geplante":
            (cfg.root / "geplant" / "a.json").write_text(json.dumps(
                {"id": "a", "zeit": "2026-12-01T08:02+01:00", "status": "gepostet"}))
        if name == "tick" and uhr[0] >= _uhr(cfg, "2026-12-01T07:50"):
            s = st.State(cfg.root / "state.json", git_sync=False)
            s.daten["t01_insta_test_1"] = {"status": st.GEPOSTET}
            s.speichern()
        return 0

    def schlafen(sek):
        uhr[0] += timedelta(seconds=sek)

    code = tk.laufen(lambda: konf.laden(cfg.pfad), 30, lambda: uhr[0], befehl=befehl,
                     holen=lambda root: None, schlafen=schlafen)
    assert code == 0
    # erster Blick: Buffer auffüllen; 07:50 Reel mit Vorlauf; 08:02 geplantes Hub-Reel
    assert aufrufe == [("tick", "07:40"), ("tick", "07:50"), ("geplante", "08:02")]


def test_analyse_einmal_taeglich_ab_10(cfg):
    m = tk.Merker()
    assert not tk.analyse_faellig(cfg, "", _uhr(cfg, "2026-12-02T09:59"), m)
    assert tk.analyse_faellig(cfg, "2026-12-01", _uhr(cfg, "2026-12-02T10:00"), m)
    assert not tk.analyse_faellig(cfg, "2026-12-02", _uhr(cfg, "2026-12-02T15:00"), m)
    m.analyse = _uhr(cfg, "2026-12-02T10:00")     # fehlgeschlagen: nicht gleich wieder
    assert not tk.analyse_faellig(cfg, "2026-12-01", _uhr(cfg, "2026-12-02T10:30"), m)
    assert tk.analyse_faellig(cfg, "2026-12-01", _uhr(cfg, "2026-12-02T11:00"), m)

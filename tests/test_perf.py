import numpy as np
from klipper import core

CFG = {**core.DEFAULTS}
W = [("Привет", 10.0, 10.4), ("всем", 10.5, 10.9), ("сегодня", 11.0, 11.5),
     ("играем.", 11.6, 12.0),
     ("Ну", 14.0, 14.2), ("держись", 14.3, 14.9), ("сейчас", 15.0, 15.5), ("будет", 15.6, 16.0), ("жёстко", 16.1, 16.6)]


def test_snap_start_to_phrase_and_end_extends():
    assert core.snap_to_phrases(W, 14.8, 15.4, 100, CFG) == (13.9, 16.75)


def test_snap_limits_and_disabled():
    far = [("а", 0.0, 0.3), ("б", 0.4, 40.0)]
    assert core.snap_to_phrases(far, 5.0, 6.0, 100, CFG) == (5.0, 6.0)
    assert core.snap_to_phrases(W, 14.8, 15.4, 100, {**CFG, "snap_phrases": False}) == (14.8, 15.4)
    assert core.snap_to_phrases([], 14.8, 15.4, 100, CFG) == (14.8, 15.4)


def test_snap_in_pause_unchanged_and_clamped():
    assert core.snap_to_phrases(W, 13.0, 13.5, 100, CFG) == (13.0, 13.5)
    assert core.snap_to_phrases(W, 14.8, 16.3, 16.5, CFG)[1] == 16.5


def test_rating_not_ten_for_weak_video():
    r = [{"score": 1.0}, {"score": 0.5}]
    core.rate(r, 1.0)
    assert r[0]["rating"] < 4
    r = [{"score": 8.0}]
    core.rate(r, 8.0)
    assert r[0]["rating"] == 10


def test_audio_energy_seconds(tmp_path):
    from conftest import make_video
    v = make_video(tmp_path / "a.mp4", np.r_[np.full(5, 0.1), np.full(3, 1.0)])
    rms = core.audio_energy(v)
    assert 7 <= rms.size <= 9 and rms[-1] > 5 * rms[0]


def test_score_energy_short_arrays():
    for n in (10, 11, 37, 60, 61, 62):
        assert core.score_energy(np.random.default_rng(0).random(n) * 100).shape == (n,)


def test_29s_video_runs(tmp_path):
    from conftest import make_video
    v = make_video(tmp_path / "s.mp4", np.r_[np.full(14, 0.05), np.full(3, 1.0), np.full(12, 0.05)])
    sc = core.score_energy(core.audio_energy(v))
    assert sc.size >= 28 and sc.shape == core.audio_energy(v).shape


def test_whisper_fails_once_without_network(monkeypatch):
    calls = []
    core._failed.clear()
    monkeypatch.setattr(core, "model_ready", lambda n: False)
    import huggingface_hub
    def boom(*a, **k):
        calls.append(1)
        raise OSError("net")
    monkeypatch.setattr(huggingface_hub, "snapshot_download", boom)
    for _ in range(3):
        try:
            core._whisper("tiny-x")
            assert False
        except RuntimeError as e:
            assert "интернет" in str(e)
    assert len(calls) == 1
    core._failed.clear()


def test_run_without_model_gives_warn(tmp_path, monkeypatch):
    from conftest import make_video
    core._failed.clear()
    monkeypatch.setattr(core, "model_ready", lambda n: False)
    def no_net(n, p=None):
        raise RuntimeError("Нет сети")
    monkeypatch.setattr(core, "ensure_model", no_net)
    v = make_video(tmp_path / "a.mp4", np.r_[np.full(30, 0.05), np.full(4, 1.0), np.full(30, 0.05)])
    cfg = {**core.DEFAULTS, "crf": 38, "clips": 1, "pre": 8, "post": 5, "min_gap": 20}
    logs = []
    res = core.run(v, str(tmp_path / "o"), cfg, logs.append, lambda p: None, None)
    assert res and "Нет сети" in res[0]["warn"] and any("Нет сети" in l for l in logs)


def test_snap_end_waits_for_the_thought():
    w = [("и", 10.0, 11.0), ("тут.", 11.1, 12.0), ("он", 12.1, 16.0), ("сказал", 16.6, 19.0), ("всё.", 19.1, 21.0), ("Дальше", 23.0, 24.0)]
    assert core.snap_to_phrases(w, 10.0, 14.0, 100, CFG)[1] == 21.15  # короткий вздох на 16 с не конец
    nonstop = [("а", float(i), i + 0.9) for i in range(60)]
    nonstop[25] = ("а", 25.0, 25.3)  # единственная заметная пауза
    assert round(core.snap_to_phrases(nonstop, 0.0, 14.0, 100, CFG)[1], 2) == 25.45

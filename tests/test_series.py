import numpy as np
from conftest import make_video
from klipper import core


def test_common_intro_found_at_different_offsets(tmp_path):
    rng = np.random.default_rng(7)
    intro = rng.uniform(0.05, 1.0, 40)  # одна и та же «заставка»
    def ep(offset):
        e = np.full(200, 0.05) + rng.uniform(0, 0.02, 200)
        e[offset:offset + 40] = intro
        e[150:154] = rng.uniform(0.3, 1.0)  # своё событие
        return e
    a, b = ep(10), ep(60)
    r = core.common_ranges(a * 8000, b * 8000)  # масштаб как у настоящего звука (int16)
    assert r and r[0][0] <= 14 and r[0][1] >= 46
    assert all(not (140 <= s <= 160 or 140 <= e <= 160) for s, e in r)


def test_no_common_in_different_audio():
    rng = np.random.default_rng(3)
    assert core.common_ranges(rng.uniform(0.05, 1, 200) * 8000, rng.uniform(0.05, 1, 200) * 8000) == []


def test_folder_mode_skips_intro(tmp_path):
    rng = np.random.default_rng(5)
    intro = rng.uniform(0.2, 1.0, 40)
    d = tmp_path / "eps"; d.mkdir()
    for i, (off, peak) in enumerate([(5, 120), (5, 150)]):
        e = np.full(200, 0.05)
        e[off:off + 40] = intro
        e[peak:peak + 4] = 1.0
        make_video(d / f"e{i}.mp4", e)
    cfg = {**core.DEFAULTS, "clips": 1, "subtitles": False, "crf": 36, "pre": 5, "post": 5, "skip_start": 0}
    res = core.run(str(d), str(tmp_path / "out"), cfg, print, lambda p: None, None)
    assert len(res) == 2
    for c, peak in zip(sorted(res, key=lambda c: c["peak"]), (120, 150)):
        assert abs(c["peak"] - peak) <= 6  # а не заставка в начале


def test_picks_audio_track_by_language(tmp_path):
    from klipper import core
    src = str(tmp_path / "film.mkv")
    assert core._run(["-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=1", "-f", "lavfi", "-i", "sine=d=1",
                      "-f", "lavfi", "-i", "sine=f=900:d=1", "-map", "0:v", "-map", "1:a", "-map", "2:a",
                      "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=rus", "-y", src]).returncode == 0
    assert core.audio_track(src, "ru") == 1 and core.audio_track(src, "en") == 0 and core.audio_track(src, "uk") == 0

import numpy as np
from conftest import make_video
from klipper import core, chat, publish


def burst_env(n=240, peaks=(60, 120, 180)):
    e = np.full(n, 0.05)
    for p in peaks:
        e[p:p + 4] = 1.0
    return e


def test_moments_found_at_bursts(tmp_path):
    v = make_video(tmp_path / "a.mp4", burst_env())
    rms = core.audio_energy(v)
    got = sorted(m["peak"] for m in core.pick_moments(core.score_energy(rms), {**core.DEFAULTS, "clips": 3, "min_gap": 30}))
    assert all(abs(g - p) <= 6 for g, p in zip(got, (60, 120, 180)))


def test_edges_never_picked():
    sc = core.score_energy(np.r_[np.full(5, 1000.0), np.full(200, 10.0)])
    assert sc[:30].max() == 0


def test_casino_and_mask():
    assert core.is_casino([("ставлю",), ("красное",), ("рулетке",), ("ставки",)])
    assert not core.is_casino([("привет",), ("всем",)])
    assert "*" in core.mask_word("блять")


def test_rating_range():
    r = [{"score": 5.0}, {"score": 1.0}]
    core.rate(r, 5.0)
    assert r[0]["rating"] == 10 and 1 <= r[1]["rating"] <= 10


def test_chat_vod_id_and_activity():
    assert chat.vod_id("https://www.twitch.tv/videos/123456789") == "123456789"
    z = chat.activity([100.0] * 50, 300, 0, 5)
    assert z.argmax() in range(85, 110)


def test_plan_slots_skips_taken():
    import datetime as dt
    now = dt.datetime(2030, 1, 1, 10, 0)
    s = publish.plan_slots(2, ["12:00", "18:00"], {"2030-01-01T12:00:00"}, now)
    assert s == ["2030-01-01T18:00:00", "2030-01-02T12:00:00"]


def test_cut_clip_with_overlay_particles_ad(tmp_path):
    from PIL import Image
    src = make_video(tmp_path / "s.mp4", burst_env(40, (20,)))
    ad = make_video(tmp_path / "ad.mp4", np.full(2, 0.3))
    Image.new("RGBA", (200, 80), (255, 0, 0, 200)).save(tmp_path / "l.png")
    cfg = {**core.DEFAULTS, "subtitles": False, "crf": 35, "overlay_image": str(tmp_path / "l.png"),
           "particles": "snow", "ad_file": ad, "top_text": "x"}
    out = str(tmp_path / "o.mp4")
    core.cut_clip(src, {"start": 10, "end": 18, "part_label": "Часть 1 из 2"}, out, cfg, None)
    assert abs(core.duration(out) - 10) < 1


def test_preview_frame_without_source(tmp_path):
    out = str(tmp_path / "p.jpg")
    core.preview("", {**core.DEFAULTS, "top_text": "ТЕСТ", "layout": "blur"}, out)
    from PIL import Image
    assert Image.open(out).size == (1080, 1920)

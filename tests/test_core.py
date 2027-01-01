import subprocess
import pytest
import os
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


def test_ass_text_strips_tags():
    ass = core.make_ass([("ПРИВЕТ", 0, 1)], {**core.DEFAULTS, "top_text": "a\nDialogue: x{\\an5}"}, "")
    assert "\nDialogue: x" not in ass and "{" not in ass.split("[Events]")[1]


def test_free_name_does_not_overwrite(tmp_path):
    (tmp_path / "v_01.mp4").write_bytes(b"1")
    assert core.free_name(str(tmp_path), "v", 1).endswith("v_02.mp4")


def test_part_label_ignores_format_tricks():
    assert core.part_label({"part_text": "{n.__class__} {n}/{total}"}, 2, 5) == "{n.__class__} 2/5"


def test_relative_source_and_no_audio_parts(tmp_path, monkeypatch):
    import subprocess
    monkeypatch.chdir(tmp_path)
    subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=blue:s=320x180:r=10:d=40", "-c:v", "libx264", "-preset", "ultrafast", "Громкое видео.mp4"], check=True)
    cfg = {**core.DEFAULTS, "mode": "parts", "part_len": 15, "subtitles": False, "crf": 36, "skip_casino": False}
    res = core.run("Громкое видео.mp4", "out", cfg, lambda s: None, lambda p: None, None)
    assert len(res) >= 2 and all(os.path.isfile(c["file"]) for c in res)


def test_small_blur_area_and_ad_on_silent_clip(tmp_path):
    from conftest import make_video
    import subprocess
    src = str(tmp_path / "s.mp4")
    subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=green:s=1920x1080:r=10:d=12", "-c:v", "libx264", "-preset", "ultrafast", src], check=True)
    ad = make_video(tmp_path / "ad.mp4", np.full(2, 0.3))
    out = str(tmp_path / "o.mp4")
    core.cut_clip(src, {"start": 1, "end": 7}, out, {**core.DEFAULTS, "subtitles": False, "crf": 36, "layout": "blur",
                  "blur_areas": [[0.1, 0.1, 0.2, 0.04]], "ad_file": ad}, None)
    assert core.duration(out) > 7


def test_words_use_absolute_time():
    sc = np.zeros(100)
    got = core.pick_moments(sc, {**core.DEFAULTS, "start": 600, "clips": 1, "word_boost": 5, "skip_start": 0, "min_gap": 10}, extra_hits=[650])
    assert got and got[0]["peak"] in range(648, 653)


def test_phrase_boost_matches_like_search(monkeypatch):
    from klipper import core
    ws = [("Ну,", 1.0, 1.2), ("это", 2.0, 2.2), ("«жёсть!»", 3.0, 3.4), ("какая", 4.0, 4.4), ("я", 5.0, 5.1), ("ясно", 6.0, 6.2)]
    monkeypatch.setattr(core, "transcript", lambda *a, **k: ws)
    hits = lambda q: core.phrase_boost("v", q, "m", 0, 0)
    assert hits("жесть") == [3.0] and hits("это жесть") == [2.0] and hits("я") == [5.0]
    assert hits("какая, это") == [2.0, 4.0] and hits("жесть это") == [] and hits(" , ") == []


def test_online_retries_network_errors(monkeypatch):
    monkeypatch.setattr(core, "NET_WAIT", (0, 0))
    calls = []

    def flaky(fail):
        calls.append(1)
        if len(calls) <= fail:
            raise OSError("HTTPSConnection(host='gql.twitch.tv', port=443): Failed to resolve ([Errno 11001])")
        return "ok"

    assert core.online(lambda: flaky(2)) == "ok" and len(calls) == 3
    calls.clear()
    try:
        core.online(lambda: flaky(9))
    except ValueError as e:
        assert "Нет связи с gql.twitch.tv" in str(e) and len(calls) == 3
    else:
        raise AssertionError("ждали ошибку")
    calls.clear()
    try:
        core.online(lambda: calls.append(1) or int("x"))  # не сеть: без повторов
    except ValueError:
        assert len(calls) == 1


def test_webcam_window_size():
    from klipper import core
    base = {**core.DEFAULTS, "layout": "facecam+fill"}
    g = core.layout_graph(base)  # по умолчанию вебка на пол-экрана, залипалка уступает
    assert "1080:960" in g and g.count("scale=1080:480") == 2
    g = core.layout_graph({**base, "layout": "facecam", "cam_size": 30})
    assert "1080:576" in g and "1080:1344" in g


def test_network_error_keeps_real_reason(monkeypatch):
    import pytest
    from klipper import core
    monkeypatch.setattr(core, "NET_WAIT", ())
    def boom():
        raise OSError("SSL: CERTIFICATE_VERIFY_FAILED")
    with pytest.raises(ValueError, match="(?s)расширение.*CERTIFICATE_VERIFY_FAILED"):
        core.online(boom)


def test_missing_banner_is_skipped_not_fatal(tmp_path):
    gone = str(tmp_path / "нет.png")
    cfg = {**core.DEFAULTS, "ad_file": gone, "banners": [{"file": gone, "mode": "over"}]}
    assert core.missing_ads(cfg) == [gone, gone]
    core._put_ads(str(tmp_path / "clip.mp4"), cfg)  # ни ошибки, ни запуска ffmpeg


def test_ffmpeg_reset_code_is_network_error(monkeypatch):
    import pytest
    monkeypatch.setattr(core, "NET_WAIT", ())
    def boom():
        raise RuntimeError("ERROR: ffmpeg exited with code 4294957242")
    with pytest.raises(ValueError, match="Нет связи"):
        core.online(boom)
    assert not core.NET_ERR.search("ERROR: ffmpeg exited with code 1")


def test_download_tries_old_way_first(monkeypatch, tmp_path):
    import yt_dlp
    tried = []

    class Fake:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def extract_info(self, url, download):
            tried.append(("retries" in self.opts, "impersonate" in self.opts))
            if "impersonate" not in self.opts:
                raise RuntimeError("('Connection aborted.', ConnectionResetError(10054))")
            return {"uploader_id": "nick"}

        def prepare_filename(self, info):
            return str(tmp_path / "v.mp4")
    monkeypatch.setattr(yt_dlp, "YoutubeDL", Fake)
    assert core.download("https://example.com/v", str(tmp_path)).endswith("v.mp4")
    assert tried == [(False, False), (True, False), (True, True)]


def test_browser_connection_reset_is_network_error():
    assert core.NET_ERR.search("Failed to perform, curl: (35) Recv failure: Connection was reset.")
    assert not core.NET_ERR.search("curl: (23) Failure writing output")


def test_app_uses_system_certificates():
    import pytest, subprocess, sys
    pytest.importorskip("truststore")
    root = __file__.rsplit("tests", 1)[0]
    r = subprocess.run([sys.executable, "-c", "import main, ssl; print(ssl.SSLContext.__module__)"],
                       cwd=root, capture_output=True, text=True)
    assert r.stdout.startswith("truststore"), r.stderr[-500:]


def test_long_word_shrinks_to_fit():
    ass = core.make_ass([("ок", 0, 1)], {**core.DEFAULTS, "sub_size": 78}, hook="Англо-спанылистическая метка")
    assert "{\\fs51}АНГЛО-СПАНЫЛИСТИЧЕСКАЯ" in ass
    assert "\\fs" not in core.make_ass([("ок", 0, 1)], core.DEFAULTS, hook="Короткое название").replace("\\fscx", "").replace("\\fscy", "")


def test_keep_awake_releases(monkeypatch):
    import ctypes, types
    calls = []
    monkeypatch.setattr(core.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=types.SimpleNamespace(SetThreadExecutionState=calls.append)), raising=False)
    with pytest.raises(ValueError), core.keep_awake():
        raise ValueError
    assert calls == [0x80000001, 0x80000000]


def test_black_bars(tmp_path):
    def make(name, vf):
        out = str(tmp_path / name)
        subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x280:d=2:r=10",
                        "-vf", vf, "-pix_fmt", "yuv420p", out], check=True)
        return out
    assert core.black_bars(make("bars.mp4", "pad=640:360:0:40:black"), 0, 2) == "crop=640:280:0:40"
    assert core.black_bars(make("full.mp4", "scale=640:360"), 0, 2) == ""
    assert core.black_bars(make("corner.mp4", "pad=640:360:0:0:black"), 0, 2) == ""  # чёрное только снизу: не полосы


def test_face_model_loads():
    assert core.face_boxes(np.zeros((360, 640), np.uint8), 24) == []

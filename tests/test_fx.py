import json
import os

import pytest

from klipper import core, fx


def test_clean_rejects_unknown_effects_and_files():
    assert fx.clean([{"t": "2", "k": "zoom"}, {"t": 1, "k": "boom"}]) == [{"t": 1.0, "k": "boom"}, {"t": 2.0, "k": "zoom"}]
    for bad in ([{"t": 1, "k": "rm"}], [{"t": 1, "k": "image", "file": "/etc/passwd"}], [{"k": "zoom"}]):
        with pytest.raises(ValueError):
            fx.clean(bad)


def test_all_effects_render_and_speed_shortens(tmp_path):
    src = str(tmp_path / "src.mp4")
    ff = core.ffmpeg_exe()
    assert core._run(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=12", "-f", "lavfi", "-i", "sine=f=300:d=12",
                      "-shortest", "-pix_fmt", "yuv420p", "-y", src]).returncode == 0
    pic, snd = str(tmp_path / "s.png"), str(tmp_path / "s.wav")
    core._run(["-f", "lavfi", "-i", "color=red:s=64x64:d=1", "-frames:v", "1", "-y", pic])
    core._run(["-f", "lavfi", "-i", "sine=f=700:d=1", "-y", snd])
    marks = [{"t": 1 + i * 0.5, "k": k, "file": pic if k == "image" else snd} for i, k in enumerate(fx.KINDS)]
    out = str(tmp_path / "out.mp4")
    cfg = {**core.DEFAULTS, "ed_fx": fx.clean(marks), "speed": 1.25, "nick": True, "streamer": "leva2k", "subtitles": False, "crf": 35}
    core.cut_clip(src, {"start": 0, "end": 10}, out, cfg)
    assert abs(core.duration(out) - 8) < 0.5
    core.cover(out, 2, "он выжил", str(tmp_path / "c.jpg"))
    assert os.path.getsize(tmp_path / "c.jpg") > 1000


def test_ask_before_publishing_holds_the_clip(monkeypatch):
    from klipper import publish, watcher
    st = {"plan": []}
    w = watcher.Watcher(lambda: {}, None, lambda *_: None)
    w.enqueue({"profiles": [{"id": "p1", "sources": ["twitch.tv/x"], "yt_auto": True, "ask": True, "publish_times": []}]},
              st, [{"file": "a.mp4", "title": "t"}], "twitch.tv/x")
    assert st["plan"][0]["hold"]
    monkeypatch.setattr(watcher, "load", lambda: st)
    monkeypatch.setattr(publish, "publish_one", lambda *a: pytest.fail("вышел без разрешения"))
    w.publish_due({})
    assert not st["plan"][0]["done"]


def test_own_video_opens_in_editor(tmp_path, monkeypatch):
    from klipper import server
    monkeypatch.setattr(server, "OUT_DIR", lambda: tmp_path / "out")
    src = str(tmp_path / "мой ролик.mkv")
    assert core._run(["-f", "lavfi", "-i", "testsrc2=s=321x241:r=10:d=5", "-y", src]).returncode == 0
    r = server.import_video(src)
    d = json.loads(open(r["file"][:-4] + ".klipper.json", encoding="utf8").read())
    assert os.path.isfile(r["file"]) and os.path.isfile(d["source"]) and not r["cut"] and abs(d["end"] - 5) < 0.5
    with pytest.raises(ValueError):
        server.import_video("/etc/passwd")


def test_live_preview_draft(tmp_path, monkeypatch):
    from klipper import server
    monkeypatch.setattr(server, "OUT_DIR", lambda: tmp_path / "out")
    src = str(tmp_path / "a.mp4")
    assert core._run(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=10:d=8", "-y", src]).returncode == 0
    clip = server.import_video(src)["file"]
    out = str(tmp_path / "draft.mp4")
    r = core.ed_proxy(clip[:-4] + ".klipper.json", 1, 5, {}, {**core.DEFAULTS, "top_text": "x"}, out)
    assert r == {"a": 1.0, "b": 5.0} and abs(core.duration(out) - 4) < 0.5
    assert core.extras.clip_size(out) == (540, 960)


def test_every_filler_style_draws(tmp_path):
    import random
    from klipper import filler
    for name in filler.STYLES:
        gen = getattr(filler, "_" + name)(random.Random(1), 200)
        frames = list(gen)
        assert len(frames) == 200 and frames[-1].shape == (filler.H, filler.W, 3) and (frames[0] != frames[-1]).any(), name


def test_youtube_upload_uses_system_proxy(monkeypatch):
    import httplib2
    from klipper import publish
    for k in ("https_proxy", "HTTPS_PROXY", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(publish.urllib.request, "getproxies", lambda: {"https": "https://127.0.0.1:10809"})
    publish.system_proxy()
    p = httplib2.proxy_info_from_environment("https")
    assert (p.proxy_host, p.proxy_port) == ("127.0.0.1", 10809)
    for k in ("https_proxy", "no_proxy"):
        monkeypatch.delenv(k)


def test_save_copy_of_clip(tmp_path, monkeypatch):
    from klipper import server
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"video")
    monkeypatch.setattr(server, "find_clip", lambda f: {"file": str(clip)})
    r = server.save_copy("c.mp4", str(tmp_path / "мой клип"))
    assert open(r["path"], "rb").read() == b"video" and r["path"].endswith("мой клип.mp4")
    with pytest.raises(ValueError):
        server.save_copy("c.mp4", "relative.mp4")


def test_clip_files_named_by_title(tmp_path):
    from klipper import core, server
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "Смешной момент.mp4").write_bytes(b"x")  # такое имя уже занято в другой папке
    f = tmp_path / "v_01.mp4"
    f.write_bytes(b"x")
    meta = tmp_path / "v_01.klipper.json"
    meta.write_text("{}", "utf8")
    c = {"file": str(f), "title": "Смешной момент.", "meta": str(meta), "thumb": "", "srt": ""}
    core.title_names([c], str(tmp_path), "v")
    assert c["file"] == str(tmp_path / "Смешной момент 2.mp4") and c["meta"].endswith("Смешной момент 2.klipper.json")
    assert server.clip_order(c["file"], c)["record"] == "v"
    assert core.file_title('a | b: "c"?') == "a b c"


def test_video_ad_length_for_timeline(tmp_path):
    from klipper import core
    src, ad = str(tmp_path / "v.mp4"), str(tmp_path / "ad.mp4")
    core._run(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=15:d=4", "-pix_fmt", "yuv420p", "-y", src])
    core._run(["-f", "lavfi", "-i", "color=c=red:s=360x640:r=15:d=3", "-pix_fmt", "yuv420p", "-y", ad])
    meta = tmp_path / "c.klipper.json"
    meta.write_text('{"source": "%s", "cfg": {"subtitles": false}}' % src, "utf8")
    r = core.ad_stage(str(meta), 1.0, {"ad_file": ad}, {}, str(tmp_path / "s.jpg"))
    assert 2.8 < r["ad_len"] < 3.2


def test_own_clip_gets_current_style(tmp_path, monkeypatch):
    from klipper import server
    monkeypatch.setattr(server, "OUT_DIR", lambda: tmp_path / "out")
    src = str(tmp_path / "clip.mp4")
    assert core._run(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=10:d=5", "-y", src]).returncode == 0
    r = server.style_video(src, {"subtitles": False, "top_text": "Привет", "layout": "blur"})
    d = json.loads(open(r["file"][:-4] + ".klipper.json", encoding="utf8").read())
    assert d["cfg"]["top_text"] == "Привет" and d["layout"] == "blur"
    assert core.extras.clip_size(r["file"]) == (1080, 1920)

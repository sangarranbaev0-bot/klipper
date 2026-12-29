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

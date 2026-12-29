import json, os, subprocess
from pathlib import Path

from klipper import core, watcher


def test_reserve_edit_and_cleanup(tmp_path):
    src = str(tmp_path / "stream.mp4")
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=220",
                    "-f", "lavfi", "-i", "sine=d=220", "-shortest", "-g", "50", "-preset", "ultrafast", "-pix_fmt", "yuv420p", src], check=True)
    cfg = {**core.DEFAULTS, "subtitles": False, "device": "cpu", "crf": 36}
    out = str(tmp_path / "out" / "a.mp4")
    os.makedirs(tmp_path / "out")
    m = {"start": 100.0, "end": 110.0, "_meta": True}
    core.cut_clip(src, m, out, cfg)
    core.keep_reserve(src, m, out, m["_x"]["meta"], stream=False)
    os.remove(src)  # скачанное удалено, правка всё равно возможна
    d = json.loads(Path(m["_x"]["meta"]).read_text("utf8"))
    assert d["start"] == 90 and d["end"] == 100 and 188 < core.duration(d["source"]) < 196  # 90 + 10 + 90
    new = core.rerender(m["_x"]["meta"], 60, 120, {"cuts": [[70, 80], [100, 105]]}, cfg)
    assert abs(core.duration(new["file"]) - 45) < 1
    d2 = json.loads(Path(new["meta"]).read_text("utf8"))
    assert d2["source"] == d["source"] and d2["cuts"] == [[70, 80], [100, 105]]
    # запас удаляется только вместе с последним клипом, который на него ссылается
    folder = (tmp_path / "out").resolve()
    assert watcher.spare_source(m["_x"]["meta"], folder) is None
    os.remove(new["meta"])
    assert watcher.spare_source(m["_x"]["meta"], folder) == Path(d["source"]).resolve()


def test_editor_changes_ad_size(tmp_path, monkeypatch):
    import json, subprocess
    from klipper import core
    src = str(tmp_path / "s.mp4")
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=320x240:d=10",
                    "-pix_fmt", "yuv420p", src], check=True)
    meta = tmp_path / "a_1.klipper.json"
    meta.write_text(json.dumps({"source": src, "start": 0, "end": 8, "words": [],
                                "cfg": {"ad_scale": 80, "subtitles": False, "mask_profanity": False}}), "utf8")
    seen = []
    monkeypatch.setattr(core, "cut_clip", lambda s, m, out, cfg, words=None: seen.append(cfg["ad_scale"]))
    core.rerender(str(meta), 0, 8, {}, {})
    core.rerender(str(meta), 0, 8, {"ad_scale": 150}, {})
    core.rerender(str(meta), 0, 8, {"ad_scale": 999}, {})
    assert seen == [80, 150, 200]


def test_rerender_blur_areas(tmp_path, monkeypatch):
    import json
    from klipper import core
    src = tmp_path / "s.mp4"
    src.write_bytes(b"x")
    meta = tmp_path / "a_01.klipper.json"
    meta.write_text(json.dumps({"source": str(src), "start": 0, "end": 5, "cfg": {"blur_areas": [[0, 0, .1, .1]]}}))
    got = []

    def cut(src, m, out, cfg, words):
        got.append(cfg["blur_areas"])
        return None
    monkeypatch.setattr(core, "cut_clip", cut)
    monkeypatch.setattr(core, "duration", lambda p: 10.0)
    for edits, cfg in (({}, {"blur_areas": [[.5, .5, .2, .2]], "subtitles": False}),
                       ({"blur": [[.8, 0, .2, .2]]}, {"subtitles": False}), ({"blur": []}, {"subtitles": False})):
        core.rerender(str(meta), 0, 5, edits, cfg)
    assert [len(a) for a in got] == [2, 1, 0] and got[1] == [[.8, 0, .2, .2]]


def test_rerender_adds_ad_from_editor(tmp_path, monkeypatch):
    import json
    from klipper import core
    src, ad = tmp_path / "s.mp4", tmp_path / "ad.png"
    src.write_bytes(b"x")
    ad.write_bytes(b"x")
    meta = tmp_path / "a_01.klipper.json"
    meta.write_text(json.dumps({"source": str(src), "start": 0, "end": 5, "cfg": {}}))
    got = []
    monkeypatch.setattr(core, "cut_clip", lambda s, m, out, cfg, words: got.append(cfg))
    monkeypatch.setattr(core, "duration", lambda p: 10.0)
    core.rerender(str(meta), 0, 5, {"ad_file": str(ad), "ad_scale": 150}, {"subtitles": False})
    assert got[0]["banners"][0]["file"] == str(ad) and got[0]["ad_scale"] == 150 and got[0]["ad_time"] == "middle"

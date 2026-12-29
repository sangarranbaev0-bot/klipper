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
    assert new["meta"] == m["_x"]["meta"]  # клип один, запас уходит вместе с ним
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


def test_ad_stage_and_position(tmp_path):
    import json, subprocess
    from klipper import core, extras
    src, ad = str(tmp_path / "s.mp4"), str(tmp_path / "ad.png")
    ff = [core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i"]
    subprocess.run(ff + ["testsrc2=s=640x360:d=5:r=10", "-pix_fmt", "yuv420p", "-c:v", "libx264", src], check=True)
    subprocess.run(ff + ["color=red:s=200x100", "-frames:v", "1", ad], check=True)
    meta = tmp_path / "a_01.klipper.json"
    meta.write_text(json.dumps({"source": src, "start": 0, "end": 4, "cfg": {}}))
    r = core.ad_stage(str(meta), 1, {"ad_file": ad, "ad_xy": [0.25, 2]}, {"subtitles": False}, str(tmp_path / "st.jpg"))
    assert r["xy"] == [0.25, 1.0] and r["size"] == 0.6 and os.path.getsize(r["ad"]) and os.path.getsize(tmp_path / "st.jpg")
    b = extras.clean_banners([{"file": ad, "xy": [0.25, 0.5]}])[0]
    assert extras._place(b, "x") == "W*0.2500-w/2:H*0.5000-h/2"
    out = core.rerender(str(meta), 0, 4, {"ad_file": ad, "ad_xy": [0.5, 0.2]}, {"subtitles": False})
    px = subprocess.run(ff[:4] + ["-ss", "2", "-i", out["file"], "-frames:v", "1", "-vf", "crop=2:2:540:384,format=rgb24",
                                  "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    assert px[0] > 200 and px[1] < 60 and px[2] < 60  # реклама там, куда перетащили


def test_edit_keeps_one_clip(tmp_path):
    src = str(tmp_path / "s.mp4")
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=320x240:d=12",
                    "-pix_fmt", "yuv420p", src], check=True)
    cfg = {**core.DEFAULTS, "subtitles": False, "device": "cpu", "crf": 36}
    out = str(tmp_path / "a_01.mp4")
    m = {"start": 0.0, "end": 8.0, "_meta": True}
    core.cut_clip(src, m, out, cfg)
    meta = Path(m["_x"]["meta"])
    d = json.loads(meta.read_text("utf8"))
    meta.write_text(json.dumps({**d, "title": "Моё название"}), "utf8")
    os.utime(out, (1000000, 1000000))
    for end in (6, 4):
        new = core.rerender(str(meta), 0, end, {}, cfg)
    assert new["file"] == out and new["meta"] == str(meta) and new["title"] == "Моё название"
    assert abs(core.duration(out) - 4) < 0.5 and os.path.getmtime(out) == 1000000
    assert sorted(p.name for p in tmp_path.glob("a_0*")) == ["a_01.jpg", "a_01.klipper.json", "a_01.mp4"]


def test_editor_positions_and_timing(tmp_path, monkeypatch):
    src, ad = str(tmp_path / "s.mp4"), tmp_path / "ad.png"
    Path(src).write_bytes(b"x")
    ad.write_bytes(b"x")
    meta = tmp_path / "a_01.klipper.json"
    meta.write_text(json.dumps({"source": src, "start": 0, "end": 8, "words": [],
                                "cfg": {"top_text": "Моё", "banners": [{"file": str(ad), "size": 50}]}}), "utf8")
    cfg = core._edit_cfg(json.loads(meta.read_text("utf8")), str(tmp_path), {"ad_at": 3, "ad_dur": 2, "top_y": 0.4, "sub_y": 5}, {})
    assert (cfg["ad_at"], cfg["ad_dur"], cfg["top_y"], cfg["sub_y"]) == (3, 2, 0.4, 0.95)
    ass = core.make_ass([("слово", 0, 1)], {**cfg, "sub_y": 0.5})
    assert ",768,1\n" in ass and ",8,60,60,960,1" in ass  # надпись на 0.4, субтитры на 0.5 высоты 1920
    off = core._edit_cfg(json.loads(meta.read_text("utf8")), str(tmp_path), {"ad_off": True}, {"banners": [{"file": str(ad)}]})
    assert off["banners"] == [] and off["ad_file"] == ""


def test_library_order_and_delete_without_sidecar(tmp_path, monkeypatch):
    from klipper import server
    monkeypatch.setattr(server, "OUT_DIR", lambda: tmp_path)
    monkeypatch.setattr(server.watcher, "STATE", tmp_path / "state.json", raising=False)
    for n in ("game_1_01", "game_1_part_02"):
        (tmp_path / (n + ".mp4")).write_bytes(b"x")
        (tmp_path / (n + ".jpg")).write_bytes(b"x")
    a, b = (server.clip_order(tmp_path / (n + ".mp4"), {"scores": {"q": 8}}) for n in ("game_1_01", "game_1_part_02"))
    assert a["group"] == b["group"] and a["record"] == "game_1" and a["rating"] == 8
    server.discard_clip(str(tmp_path / "game_1_01.mp4"))
    assert not list(tmp_path.glob("game_1_01.*")) and len(list((tmp_path / "_discarded").iterdir())) == 2


def test_manual_frames(tmp_path):
    src = str(tmp_path / "s.mp4")
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=red:s=320x180:d=6,format=yuv420p[a];color=blue:s=320x180:d=6,format=yuv420p[b];[a][b]hstack",
                    "-t", "6", src], check=True)
    meta = {"source": src, "cfg": {"subtitles": False, "device": "cpu", "layout": "center"}}
    cfg = core._edit_cfg(meta, str(tmp_path), {"shots": [[1, 0, 0, .5, 1], [3, .5, 0, .5, 1]]}, {})
    out = str(tmp_path / "o.mp4")
    core.cut_clip(src, {"start": 0, "end": 5}, out, cfg)

    def pixel(t):
        r = subprocess.run([core.ffmpeg_exe(), "-loglevel", "error", "-ss", str(t), "-i", out, "-frames:v", "1",
                            "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
        return "red" if r[0] > r[2] + 80 else "blue" if r[2] > r[0] + 80 else "mix"
    assert [pixel(0.4), pixel(2), pixel(4)] == ["mix", "red", "blue"]
    cam = core._edit_cfg(meta, str(tmp_path), {"cam": [0, 0, .3, .5]}, {})
    assert cam["cam_manual"] and cam["layout"] == "facecam+center" and cam["facecam"] == [0, 0, .3, .5]
    core.cut_clip(src, {"start": 0, "end": 4}, str(tmp_path / "c.mp4"), {**cam, "man_shots": [[1, 0, 0, .5, 1]]})

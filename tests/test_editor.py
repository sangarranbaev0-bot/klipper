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

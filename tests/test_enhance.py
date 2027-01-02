import os, subprocess, sys

import pytest

from klipper import core, enhance

FAKE = """import sys, shutil, pathlib
a = sys.argv
for f in pathlib.Path(a[a.index('-i') + 1]).iterdir():
    shutil.copy(f, pathlib.Path(a[a.index('-o') + 1]) / f.name)
"""


def clip(path, sec):
    assert core._run(["-f", "lavfi", "-i", f"testsrc2=s=360x640:r=30:d={sec}", "-f", "lavfi", "-i", f"sine=d={sec}",
                      "-shortest", "-pix_fmt", "yuv420p", "-y", str(path)]).returncode == 0


def info(path):
    return subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True, errors="replace").stderr


def test_keeps_size_length_and_sound(tmp_path):
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE)
    src = tmp_path / "Клип.mp4"
    clip(src, 2)  # 60 кадров: две порции
    seen = []
    enhance.run(core.ffmpeg_exe(), src, src, seen.append, cmd=[sys.executable, str(fake)])
    text = info(src)
    assert "360x640" in text and "Audio:" in text and "00:00:02" in text and seen[-1] == 1.0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fake.py", "Клип.mp4"]


def test_failed_network_leaves_clip_untouched(tmp_path):
    src = tmp_path / "a.mp4"
    clip(src, 1)
    before = src.read_bytes()
    with pytest.raises(RuntimeError):
        enhance.run(core.ffmpeg_exe(), src, src, lambda x: None, cmd=[sys.executable, "-c", "raise SystemExit(1)"])
    assert src.read_bytes() == before


@pytest.mark.skipif(not enhance.tool(), reason="нейросеть кладётся в klipper/bin при сборке")
def test_real_network(tmp_path):
    src = tmp_path / "a.mp4"
    clip(src, 0.2)
    enhance.run(core.ffmpeg_exe(), src, src, lambda x: None)
    assert "360x640" in info(src)

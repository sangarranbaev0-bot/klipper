import os, sys, subprocess
import numpy as np
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from klipper import core


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


def make_video(path, env, seconds=None, sr=16000):
    """Видео 320x180 со звуком: громкость по секундам задаёт env (шум, чтобы огибающая была ровная внутри секунды)."""
    rng = np.random.default_rng(1)
    amp = np.repeat(np.asarray(env, float), sr)
    x = (rng.standard_normal(amp.size) * amp * 8000).clip(-32000, 32000).astype("<i2")
    wav = str(path) + ".raw"
    x.tofile(wav)
    subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c=black:s=320x180:r=10:d={len(env)}", "-f", "s16le", "-ar", str(sr), "-ac", "1",
                    "-i", wav, "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(path)],
                   check=True)
    os.remove(wav)
    return str(path)


@pytest.fixture(autouse=True)
def no_stream_sample(monkeypatch):
    """Тесты не качают настоящие стримы для предпросмотра."""
    from klipper import core

    def fetch(path, link):
        raise RuntimeError("в тестах без сети")
    monkeypatch.setattr(core, "fetch_sample", fetch)

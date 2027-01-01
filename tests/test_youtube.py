import os

from klipper import core


def test_bundled_qjs_is_given_to_yt_dlp(monkeypatch):
    real = os.path.isfile
    monkeypatch.setattr(os.path, "isfile", lambda p: os.path.basename(p).startswith("qjs") or real(p))
    rt = core.js_runtimes()
    assert os.path.basename(os.path.dirname(rt["quickjs"]["path"])) == "bin" and "deno" in rt
    from yt_dlp import YoutubeDL
    YoutubeDL({"quiet": True, "js_runtimes": rt}).close()  # формат параметра принимается

import json

from conftest import make_video

from klipper import core, extras


class Model:
    def transcribe(self, audio, **kw):
        assert audio.dtype.name == "float32" and audio.size > 16000  # массив, а не путь: av не нужен
        class W: word, start, end = " привет", 0.1, 0.5
        class S: words = [W()]
        return [S()], None


def test_old_clip_gets_ai_text(tmp_path, monkeypatch):
    clip = make_video(str(tmp_path / "a.mp4"), [0.2, 0.2, 0.2])
    meta = tmp_path / "a.klipper.json"
    meta.write_text(json.dumps({"words": []}), "utf8")
    monkeypatch.setattr(core, "_whisper", lambda name: Model())
    monkeypatch.setattr(core, "_ollama_up", lambda cfg: True)
    monkeypatch.setattr(extras, "ai_improve", lambda text, cfg, scores=None: ("Т " + text, "О"))
    got = core.ai_meta(clip, str(meta), dict(core.DEFAULTS, out_dir=str(tmp_path)))
    assert got == {"title": "Т привет", "description": "О", "tags": ["#twitch", "#shorts", "#playerok"], "ai": True}
    assert json.loads(meta.read_text("utf8"))["title"] == "Т привет"


def test_gpu_failure_falls_back_to_cpu(monkeypatch):
    import requests
    seen = []

    class R:
        def __init__(s, code): s.status_code = code
        def raise_for_status(s): assert s.status_code == 200
        def json(s): return {"response": json.dumps({"title": "Т", "description": "О", "tags": []})}

    def post(url, json=None, timeout=0):
        seen.append(json["options"].get("num_gpu"))
        return R(500 if len(seen) == 1 else 200)

    monkeypatch.setattr(extras, "_CPU", [])
    monkeypatch.setattr(requests, "post", post)
    assert extras.ai_improve("текст", core.DEFAULTS) == ("Т", "О")
    assert extras.ai_improve("текст", core.DEFAULTS) == ("Т", "О")
    assert seen == [None, 0, 0]  # второй раз сразу на процессоре


def test_folder_nick(tmp_path):
    assert core.folder_nick(str(tmp_path / "leva2k"), {}) == "leva2k"
    assert core.folder_nick(str(tmp_path / "Klipper"), {}) == ""
    assert core.folder_nick(str(tmp_path), {"out_dir": str(tmp_path)}) == ""

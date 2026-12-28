import subprocess

import numpy as np

from klipper import core, dialog


def test_camera_follows_speaker(tmp_path, monkeypatch):
    # слева красный «человек», справа синий; рот (мигающий квадрат) шевелится сначала у левого, потом у правого
    boxes = [(160, 200, 100, 100), (700, 200, 100, 100)]
    src, out = str(tmp_path / "s.mp4"), str(tmp_path / "o.mp4")
    mouth = "drawbox=x={}:y=270:w=40:h=24:color=white:t=fill:enable='between(t,{},{})*lt(mod(n,4),2)'"
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=960x540:r=16:d=10",
                    "-f", "lavfi", "-i", "sine=d=10", "-vf",
                    "drawbox=x=0:y=0:w=480:h=540:color=red:t=fill,drawbox=x=480:y=0:w=480:h=540:color=blue:t=fill,"
                    + mouth.format(190, 0, 5) + "," + mouth.format(730, 5, 10), "-shortest", "-pix_fmt", "yuv420p", src],
                   check=True)
    monkeypatch.setattr(dialog, "faces", lambda *a: boxes)
    found, cuts = dialog.plan(src, 0, 10)
    assert [i for _, i in cuts] == [0, 1] and 4 <= cuts[1][0] <= 6, cuts
    cfg = {**core.DEFAULTS, "layout": "dialog", "subtitles": False, "device": "cpu"}
    core.cut_clip(src, {"start": 0, "end": 10}, out, cfg)

    def color(t):
        raw = subprocess.run([core.ffmpeg_exe(), "-loglevel", "error", "-ss", str(t), "-i", out, "-frames:v", "1",
                              "-vf", "scale=9:16", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(-1, 3).mean(axis=0)

    assert color(2)[0] > color(2)[2] and color(8)[2] > color(8)[0]
    # вырезанные паузы сдвигают моменты переключения
    # вместе с вебкой и залипалкой: камера на говорящем занимает верхнее окно, залипалка снизу
    core.cut_clip(src, {"start": 0, "end": 10}, out, {**cfg, "layout": "facecam+fill+dialog", "filler_video": src})

    def top(t):
        raw = subprocess.run([core.ffmpeg_exe(), "-loglevel", "error", "-ss", str(t), "-i", out, "-frames:v", "1",
                              "-vf", "crop=1080:600:0:0,scale=9:5", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(-1, 3).mean(axis=0)

    assert top(2)[0] > top(2)[2] and top(8)[2] > top(8)[0]
    for lay in ("facecam+blur", "fill", "fill+blur", "fill+dialog", "filler"):
        core.cut_clip(src, {"start": 0, "end": 3}, out, {**cfg, "layout": lay, "filler_video": src, "cut_pauses": True})
        assert core.extras.clip_size(out) == (1080, 1920), lay
    assert "gte(t,3.00)" in dialog.graph(boxes, [(0.0, 0), (5.0, 1)], keep=[(0.0, 2.0), (4.0, 10.0)])


def test_filler_without_own_video(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    src, out = str(tmp_path / "s.mp4"), str(tmp_path / "o.mp4")
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=4", "-pix_fmt", "yuv420p", src], check=True)
    core.cut_clip(src, {"start": 0, "end": 3}, out, {**core.DEFAULTS, "layout": "filler", "subtitles": False, "device": "cpu"})
    assert core.extras.clip_size(out) == (1080, 1920) and (tmp_path / ".klipper_filler_default.mp4").is_file()


def test_render_reports_progress(tmp_path):
    src, out, seen = str(tmp_path / "s.mp4"), str(tmp_path / "o.mp4"), []
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=20", "-pix_fmt", "yuv420p", src], check=True)
    core.cut_clip(src, {"start": 0, "end": 15}, out, {**core.DEFAULTS, "subtitles": False, "device": "cpu", "_progress": seen.append})
    assert seen == sorted(seen) and len(seen) > 1 and 0.9 < seen[-1] <= 1


def test_stalled_download_gives_up():
    import socket, threading, time
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    held = []

    def serve():
        while True:
            try:
                c = srv.accept()[0]
            except OSError:
                return
            held.append(c)  # ответили заголовком и замолчали
            c.recv(4096)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\nContent-Length: 1000000\r\n\r\n")

    threading.Thread(target=serve, daemon=True).start()
    args = [x if x != "60000000" else "2000000" for x in core.NO_HANG]
    t = time.time()
    r = subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", *args, "-i", f"http://127.0.0.1:{srv.getsockname()[1]}/v.mp4",
                        "-f", "null", "-"], capture_output=True, timeout=60)
    srv.close()
    assert r.returncode != 0 and time.time() - t < 45


def test_model_download_does_not_block(monkeypatch):
    import threading, time
    go, calls = threading.Event(), []
    monkeypatch.setattr(core, "ensure_model", lambda n: (calls.append(n), go.wait(5)))
    t = time.time()
    core.fetch_later("x")
    core.fetch_later("x")
    assert time.time() - t < 1
    go.set()
    core._fetching["x"].join(5)
    assert calls == ["x"]


def test_stronger_ai_only_on_strong_pc_and_only_if_downloaded(monkeypatch):
    from klipper import aisetup
    base, big = aisetup.MODEL, aisetup.STRONG
    monkeypatch.setattr(aisetup, "best_model", lambda: big)
    monkeypatch.setattr(aisetup, "has_model", lambda m: True)
    assert core.llm_model({"ollama_model": base}) == big
    assert core.llm_model({"ollama_model": "my:1b"}) == "my:1b"
    assert core.llm_model({"ollama_model": base, "device": "cpu"}) == base
    monkeypatch.setattr(aisetup, "has_model", lambda m: False)
    assert core.llm_model({"ollama_model": base}) == base


def test_model_by_video_memory(monkeypatch):
    from klipper import aisetup
    for out, want in (("8188\n", aisetup.STRONG), ("4096\n", aisetup.MODEL), ("", aisetup.MODEL)):
        aisetup.best_model.cache_clear()
        monkeypatch.setattr(aisetup.subprocess, "run", lambda *a, _o=out, **k: type("R", (), {"stdout": _o})())
        assert aisetup.best_model() == want
    aisetup.best_model.cache_clear()


def test_cpu_clip_skips_video_card(monkeypatch):
    seen = []
    monkeypatch.setattr(core, "DEVICE", "auto")
    monkeypatch.setattr(core, "hw_encoder", lambda: "h264_mf")
    monkeypatch.setattr(core, "_ff", lambda a, **k: (seen.append(a), type("R", (), {"returncode": 0})())[1])
    args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    core._run(args)
    core._run(args, cpu=True)
    assert "h264_mf" in seen[0] and "80" in seen[0] and "libx264" in seen[1]


def test_old_nvidia_card_gets_speech_on_gpu(monkeypatch):
    import faster_whisper
    tried = []

    class Old:
        def __init__(self, src, device, compute_type):
            tried.append((device, compute_type))
            if compute_type == "int8_float16":
                raise ValueError("float16 не поддерживается")

        def transcribe(self, *a, **k):
            return [], None

    monkeypatch.setattr(faster_whisper, "WhisperModel", Old)
    monkeypatch.setattr(core, "ensure_model", lambda n: None)
    monkeypatch.setattr(core, "_models", {})
    monkeypatch.setattr(core, "DEVICE", "auto")
    core._whisper("small")
    assert tried == [("cuda", "int8_float16"), ("cuda", "int8_float32")]

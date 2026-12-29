import pytest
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


def test_dialog_follows_action_without_faces(tmp_path, monkeypatch):
    # лиц нет: сначала дёргается предмет слева, потом справа
    src = str(tmp_path / "m.mp4")
    box = "drawbox=x={}:y=240:w=60:h=60:color=white:t=fill:enable='between(t,{},{})*lt(mod(n,4),2)'"
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=960x540:r=16:d=10",
                    "-f", "lavfi", "-i", "sine=d=10", "-vf", box.format(150, 0, 5) + "," + box.format(750, 5, 10),
                    "-shortest", "-pix_fmt", "yuv420p", src], check=True)
    monkeypatch.setattr(dialog, "faces", lambda *a: [])
    boxes, cuts = dialog.plan(src, 0, 10)
    xs = [boxes[i][0] + boxes[i][2] / 2 for _, i in cuts]
    assert len(cuts) == 2 and xs[0] < 320 and xs[1] > 640 and 4 <= cuts[1][0] <= 6.5, (boxes, cuts)


def test_pause_with_action_on_screen_stays():
    x = np.random.RandomState(0).randn(30 * core.SR).astype(np.float32) * 3000
    x[10 * core.SR:13 * core.SR] = 0
    curve = np.ones(240)
    curve[80:104] = 30.0
    assert core.extras.pause_keep([], x, 30) is not None
    assert core.extras.pause_keep([], x, 30, motion=(curve, 8)) is None


def test_dialog_follows_action_without_faces(tmp_path, monkeypatch):
    # лиц нет: сначала дёргается предмет слева, потом справа
    src = str(tmp_path / "m.mp4")
    box = "drawbox=x={}:y=240:w=60:h=60:color=white:t=fill:enable='between(t,{},{})*lt(mod(n,4),2)'"
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=960x540:r=16:d=10",
                    "-f", "lavfi", "-i", "sine=d=10", "-vf", box.format(150, 0, 5) + "," + box.format(750, 5, 10),
                    "-shortest", "-pix_fmt", "yuv420p", src], check=True)
    monkeypatch.setattr(dialog, "faces", lambda *a: [])
    boxes, cuts = dialog.plan(src, 0, 10)
    xs = [boxes[i][0] + boxes[i][2] / 2 for _, i in cuts]
    assert len(cuts) == 2 and xs[0] < 320 and xs[1] > 640 and 4 <= cuts[1][0] <= 6.5, (boxes, cuts)


def test_pause_with_action_on_screen_stays():
    x = np.random.RandomState(0).randn(30 * core.SR).astype(np.float32) * 3000
    x[10 * core.SR:13 * core.SR] = 0
    curve = np.ones(240)
    curve[80:104] = 30.0
    assert core.extras.pause_keep([], x, 30) is not None
    assert core.extras.pause_keep([], x, 30, motion=(curve, 8)) is None


def test_library_lists_saved_clips_only(tmp_path, monkeypatch):
    import json, urllib.request
    from klipper import server
    (tmp_path / "nick" / "_отрезки").mkdir(parents=True)
    for p in ("nick/a.mp4", "nick/a.jpg", "nick/_отрезки/part.mp4", "v1.audio.mp4", "nick/b.mp4.bn.mp4", "nick/c.mp4"):
        (tmp_path / p).write_bytes(b"x")
    monkeypatch.setattr(server, "OUT_DIR", lambda: tmp_path)
    srv, url = server.serve()
    try:
        req = urllib.request.Request(url + "api/library", b"{}",
                                     {"Content-Type": "application/json", "X-Klipper-Token": server.TOKEN})
        got = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10).read()
    finally:
        srv.shutdown()
    assert [(c["rel"], c["thumb"]) for c in json.loads(got)["clips"]] == [("nick/a.mp4", "nick/a.jpg")]
    assert json.loads(got)["clips"][0]["who"] == "nick"


def test_source_is_what_moves_with_the_sound(tmp_path, monkeypatch):
    # большой предмет слева мелькает в тишине, маленький справа — в такт звуку
    src = str(tmp_path / "c.mp4")
    box = "drawbox=x={}:y=240:w={}:h={}:color=white:t=fill:enable='{}(mod(t,1),0.5)*lt(mod(n,4),2)'"
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=960x540:r=16:d=8",
                    "-f", "lavfi", "-i", "aevalsrc=sin(880*2*PI*t)*lt(mod(t\\,1)\\,0.5):d=8",
                    "-vf", box.format(150, 80, 80, "gte") + "," + box.format(750, 60, 60, "lt"),
                    "-shortest", "-pix_fmt", "yuv420p", src], check=True)
    monkeypatch.setattr(dialog, "faces", lambda *a: [])
    boxes, cuts = dialog.plan(src, 0, 8)
    assert boxes[cuts[-1][1]][0] > 640, (boxes, cuts)


def test_screen_is_seen_only_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(core.extras, "see", lambda jpg, cfg: "кадр" if jpg[:2] == b"\xff\xd8" else "")
    src = str(tmp_path / "v.mp4")
    subprocess.run([core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=320x240:d=2",
                    "-pix_fmt", "yuv420p", src], check=True)
    assert core.screen_text(src, 1, {"vision": True}) == "кадр" and core.screen_text(src, 1, {}) == ""


def test_editor_opens_old_clip_by_sidecar(tmp_path, monkeypatch):
    from klipper import server
    (tmp_path / "out").mkdir()
    for p in ("out/a.mp4", "out/a.klipper.json", "out/b.mp4", "c.mp4", "c.klipper.json"):
        (tmp_path / p).write_bytes(b"{}")
    monkeypatch.setattr(server, "OUT_DIR", lambda: tmp_path / "out")
    monkeypatch.setitem(server.job, "clips", [])
    assert server.find_clip(str(tmp_path / "out/a.mp4"))["meta"].endswith("a.klipper.json")
    for bad in ("out/b.mp4", "c.mp4"):  # без данных и вне папки клипов
        with pytest.raises(ValueError):
            server.find_clip(str(tmp_path / bad))


def test_smooth_switch_and_steady_spots():
    spot = lambda x: (x, 100, 120, 120)
    assert dialog.steady([spot(0), spot(0), spot(600), spot(0), spot(0), spot(0)]) == [None, None, None, None, spot(0), None]
    g = dialog.graph([(100, 100, 80, 80), (700, 100, 80, 80)], [(0.0, 0), (3.0, 1)])
    assert "clip((t-3.00)/0.35,0,1)" in g and "eval=frame" in g

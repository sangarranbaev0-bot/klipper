"""Ссылка: качается только звук и нужные отрезки, а не вся запись. Настоящий yt-dlp и локальный HLS."""
import functools, http.server, json, os, subprocess, threading
import numpy as np
from conftest import make_video
from test_core import burst_env
from klipper import core


def serve(folder, hits):
    class H(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): hits.append(self.path)
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(H, directory=str(folder)))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def pcm(path):
    raw = subprocess.run([core.ffmpeg_exe(), "-v", "error", "-i", path, "-ac", "1", "-ar", "2000", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16).astype(float)


def make_hls(tmp_path):
    src = make_video(tmp_path / "v.mp4", burst_env())
    d = tmp_path / "hls"
    d.mkdir()
    ff = [core.ffmpeg_exe(), "-y", "-loglevel", "error", "-i", src]
    hls = ["-f", "hls", "-hls_time", "2", "-hls_playlist_type", "vod"]
    subprocess.run(ff + ["-c:v", "libx264", "-g", "50", "-c:a", "aac", *hls, str(d / "video.m3u8")], check=True)
    subprocess.run(ff + ["-vn", "-c:a", "aac", *hls, str(d / "audio.m3u8")], check=True)
    (d / "master.m3u8").write_text(
        '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Audio_Only",URI="audio.m3u8"\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=640x360,CODECS="avc1.4d401e,mp4a.40.2"\nvideo.m3u8\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=96000,CODECS="mp4a.40.2",AUDIO="a"\naudio.m3u8\n', "utf8")
    return d


def test_stream_downloads_only_audio_and_parts(tmp_path, monkeypatch):
    hits, logs = [], []
    srv = serve(make_hls(tmp_path), hits)
    monkeypatch.setattr(core, "PART_PAD", 2)
    monkeypatch.setenv("PATH", "")  # как у пользователя: ffmpeg только тот, что внутри программы
    cfg = {"clips": 1, "subtitles": False, "skip_casino": False, "mask_profanity": False, "use_chat": False,
           "ai_pick": False, "len_min": 5, "length": 8}
    dropped = []
    monkeypatch.setattr(core, "drop_temps", dropped.extend)  # ниже проверяем сам отрезок
    res = core.run(f"http://127.0.0.1:{srv.server_port}/master.m3u8", str(tmp_path / "o"), cfg, logs.append, lambda p: None, None)
    srv.shutdown()
    assert os.path.getsize(res[0]["file"]) > 1000, logs
    assert any("только звук" in l for l in logs) and not any("всё видео" in l for l in logs), logs
    parts = os.listdir(tmp_path / "o" / "_отрезки")
    total = core.duration(str(tmp_path / "v.mp4"))
    part = str(tmp_path / "o" / "_отрезки" / parts[0])
    assert len(parts) == 1 and core.duration(part) < total - 10
    assert part in dropped and any(".audio." in f for f in dropped)
    off = int(parts[0].split(".")[1].split("-")[0])  # отрезок начинается точно с этой секунды записи
    a, b = pcm(part), pcm(str(tmp_path / "v.mp4"))
    n = len(a) + len(b)
    found = np.argmax(np.fft.irfft(np.fft.rfft(b, n) * np.conj(np.fft.rfft(a, n)), n)[:len(b)]) / 2000
    assert abs(found - off) < 0.3, (found, off)  # субтитры и границы клипа не съезжают
    meta = json.load(open(res[0]["meta"], encoding="utf8"))
    assert res[0]["start"] > meta["start"]  # в списке время по всей записи, в sidecar по отрезку


def test_failed_part_never_downloads_whole_video(tmp_path, monkeypatch):
    real, asked = core.download, []

    def broken(url, folder, *a, **k):
        asked.append((k.get("fmt"), k.get("part")))
        if k.get("part"):
            raise OSError("ffmpeg exited with code 1")
        return real(url, folder, *a, **k)

    srv = serve(make_hls(tmp_path), [])
    monkeypatch.setattr(core, "download", broken)
    monkeypatch.setattr(core, "NET_WAIT", (0, 0, 0))
    monkeypatch.setenv("PATH", "")
    cfg = {"clips": 1, "subtitles": False, "skip_casino": False, "mask_profanity": False, "use_chat": False,
           "ai_pick": False, "len_min": 5, "length": 8}
    try:
        core.run(f"http://127.0.0.1:{srv.server_port}/master.m3u8", str(tmp_path / "o"), cfg,
                 lambda s: None, lambda p: None, None)
        raise AssertionError("ждали ошибку")
    except RuntimeError as e:
        assert "Весь стрим специально не качаю" in str(e)
    finally:
        srv.shutdown()
    assert [f for f, p in asked if not p] == ["ba"]  # целиком скачан только звук

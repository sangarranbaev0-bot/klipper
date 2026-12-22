import json, urllib.request, urllib.error
import pytest
from klipper import server


def call(url, path, body=None, get=False):
    h = {"X-Klipper-Token": server.TOKEN, "Content-Type": "application/json"}
    req = urllib.request.Request(url + path.lstrip("/"), headers=h, **({} if get else {"data": json.dumps(body or {}).encode()}))
    try:
        return json.loads(urllib.request.urlopen(req).read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read() or b"{}") | {"http": e.code}


@pytest.fixture
def env(tmp_path, monkeypatch):
    out = tmp_path / "out"; out.mkdir()
    monkeypatch.setattr(server, "SETTINGS", tmp_path / "settings.json")
    server.save_settings({**server.core.DEFAULTS, "out_dir": str(out)})
    mp4 = out / "c1.mp4"; mp4.write_bytes(b"x")
    thumb = out / "c1.mp4.jpg"; thumb.write_bytes(b"j")
    meta = out / "c1.mp4.klipper.json"
    meta.write_text(json.dumps({"source": "/nope.mp4", "start": 10, "end": 40, "words": [{"w": "привет", "s": 10.1, "e": 10.5}]}))
    clip = {"file": str(mp4), "thumb": str(thumb), "meta": str(meta), "srt": "", "start": 10, "end": 40}
    monkeypatch.setitem(server.job, "clips", [clip])
    monkeypatch.setitem(server.job, "running", False)
    srv, url = server.serve(0)
    yield url, out, clip
    srv.shutdown()


def test_clipmeta_returns_words(env):
    url, out, clip = env
    r = call(url, "api/clipmeta?file=" + clip["file"], get=True)
    assert r["words"][0]["w"] == "привет" and r["start"] == 10


def test_foreign_clip_is_refused(env):
    url, out, clip = env
    r = call(url, "api/clipmeta?file=/etc/passwd", get=True)
    assert r["http"] == 404
    assert "error" in call(url, "api/clip/discard", {"file": "/etc/passwd"})


def test_discard_moves_files(env):
    url, out, clip = env
    assert call(url, "api/clip/discard", {"file": clip["file"]})["ok"]
    assert not (out / "c1.mp4").exists() and (out / "_discarded" / "c1.mp4").exists()
    assert server.job["clips"] == []


def test_rerender_replaces_clip_and_blocks_during_job(env, monkeypatch):
    url, out, clip = env
    new = {**clip, "file": str(out / "c2.mp4"), "start": 12, "end": 30}
    monkeypatch.setattr(server.core, "rerender", lambda mp, s, e, ed, cfg, **k: new, raising=False)
    r = call(url, "api/rerender", {"file": clip["file"], "start": 12, "end": 30, "edits": {"words": {"0": ""}}})
    assert r["clip"]["start"] == 12 and server.job["clips"][0]["file"].endswith("c2.mp4")
    server.job["running"] = True
    assert "нарезка" in call(url, "api/rerender", {"file": new["file"], "start": 1, "end": 5})["error"].lower()
    server.job["running"] = False


def test_signals_and_search_pass_through(env, monkeypatch):
    url, out, clip = env
    monkeypatch.setattr(server.core, "signals", lambda src, cfg, cancel=None: {"dur": 5, "t": [0], "audio": [0.1], "chat": [], "score": [0], "moments": []}, raising=False)
    monkeypatch.setattr(server.core, "search_phrases", lambda src, q, cfg, cancel=None: [{"start": 1, "end": 2, "text": q}], raising=False)
    assert call(url, "api/signals", {"source": "/x.mp4"})["dur"] == 5
    assert call(url, "api/search", {"source": "/x.mp4", "query": "привет"})["matches"][0]["text"] == "привет"
    assert "error" in call(url, "api/search", {"source": "/x.mp4", "query": " "})
    assert server.job["running"] is False  # слот освобождён


def test_clip_route_serves_only_media(env):
    url, out, clip = env
    req = urllib.request.Request(url + "clip/c1.mp4.jpg")
    assert urllib.request.urlopen(req).status == 200
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(url + "clip/c1.mp4.klipper.json")
    assert e.value.code == 404


def test_google_client_file_is_validated_and_state_reports_it(env, tmp_path, monkeypatch):
    url, out, clip = env
    from klipper import publish
    monkeypatch.setattr(publish, "USER_CLIENT", str(tmp_path / "gc.json"))
    monkeypatch.setattr(publish, "bundled_client", lambda: False)
    bad = tmp_path / "bad.json"; bad.write_text("{}")
    assert "error" in call(url, "api/google/client", {"path": str(bad)})
    assert call(url, "api/state", get=True)["google"]["ready"] is False
    good = tmp_path / "good.json"; good.write_text(json.dumps({"installed": {"client_id": "i", "client_secret": "s"}}))
    assert call(url, "api/google/client", {"path": str(good)})["ok"]
    assert call(url, "api/state", get=True)["google"]["ready"] is True


def test_youtube_connect_flow_and_disconnect(env, tmp_path, monkeypatch):
    import time
    url, out, clip = env
    from klipper import publish
    monkeypatch.setattr(publish, "TOKENS", str(tmp_path / "yt"))
    monkeypatch.setattr(publish, "google_client_path", lambda c="": "/x.json")
    monkeypatch.setattr(publish, "yt_connect", lambda sf="", name="": "Мой канал")
    server.save_settings(server.merge_settings({"profiles": [{"id": "a", "name": "A", "sources": ["twitch.tv/a"]}]}))
    assert call(url, "api/yt/connect", {"profile": "a"})["ok"]
    for _ in range(50):
        st = call(url, "api/state", get=True)["yt"]
        if st["state"] != "waiting":
            break
        time.sleep(0.05)
    assert st["state"] == "ok" and st["channel"] == "Мой канал"
    assert "error" in call(url, "api/yt/connect", {"profile": "nope"})
    assert call(url, "api/yt/disconnect", {"profile": "a"})["ok"]


def test_autopilot_flag_is_saved_and_watch_started(env, monkeypatch):
    url, out, clip = env
    started = []
    monkeypatch.setattr(server, "set_watch", lambda on: started.append(on))
    assert call(url, "api/watch", {"on": True, "settings": {}})["ok"]
    assert server.load_settings()["autopilot"] is True and started == [True]

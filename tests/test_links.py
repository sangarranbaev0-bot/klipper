import json, os, time
import pytest
from klipper import server, watcher, publish, safe
from tests.test_server2 import call

PROF = {"id": "a1", "name": "Alpha", "sources": ["twitch.tv/alpha"], "ads": [{"file": "/ads/b.mp4", "mode": "stop", "at": 4, "size": 40}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    out = tmp_path / "out"; out.mkdir()
    monkeypatch.setattr(server, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(watcher, "STATE", tmp_path / "state.json")
    server.save_settings({**server.core.DEFAULTS, "out_dir": str(out), "profiles": [PROF]})
    monkeypatch.setitem(server.job, "running", False)
    srv, url = server.serve(0)
    yield url, out
    srv.shutdown()


def test_clean_profiles_ads():
    p = safe.clean_profiles([{**PROF, "ads": [{"file": "/a.mp4", "mode": "x", "size": "9999", "pos": "evil", "at": "zz"},
                                              {"file": ""}] + [{"file": "/b.mp4"}] * 9}])[0]
    assert len(p["ads"]) == 5 and p["ads"][0] == {"file": "/a.mp4", "mode": "over", "at": 0, "until": 0, "size": 100,
                                                    "pos": "bottom", "dur": 5, "bg": "", "loop": False, "scale": 100}


def test_old_single_banner_migrates():
    p = safe.clean_profiles([{"id": "x", "ad_image": "/old.png", "ad_pos": "top", "ad_size": 40}])[0]
    assert p["ads"][0]["file"] == "/old.png" and p["ads"][0]["pos"] == "top" and p["ads"][0]["size"] == 40 and "ad_image" not in p


def test_with_ad_by_source_and_id():
    cfg = {"profiles": safe.clean_profiles([PROF, {"id": "b2", "name": "B", "sources": ["twitch.tv/beta"]}])}
    assert publish.with_ad(cfg, "https://twitch.tv/alpha")["banners"][0]["file"] == "/ads/b.mp4"
    assert publish.with_ad(cfg, pid="a1")["banners"][0]["mode"] == "stop"
    assert "banners" not in publish.with_ad(cfg, "twitch.tv/beta")  # у другой связки баннеров нет
    assert "banners" not in publish.with_ad(cfg, "twitch.tv/zzz")
    assert publish.with_ad(cfg, pid="b2")["out_sub"] == "B"  # у каждого стримера своя папка
    assert publish.with_ad(cfg, "twitch.tv/zzz") is cfg


def test_records_list(monkeypatch):
    ent = [{"url": "https://twitch.tv/videos/1", "title": "Стрим 1", "duration": 3600, "timestamp": 1700000000},
           {"url": "https://twitch.tv/videos/2", "title": "Стрим 2", "upload_date": "20231105"}, {"title": "без ссылки"}]
    monkeypatch.setattr(watcher, "_ydl", lambda url, flat=True, n=5: {"entries": ent})
    r = watcher.records("twitch.tv/alpha")
    assert [x["url"] for x in r] == ["https://twitch.tv/videos/1", "https://twitch.tv/videos/2"]
    assert r[1]["date"] == "2023-11-05" and r[0]["duration"] == 3600
    with pytest.raises(ValueError):
        watcher.records("kick.com/x")


def test_lib_add_dedup_and_cap():
    st = {}
    watcher.lib_add(st, ["a1"], [{"file": "x.mp4", "title": "t"}])
    watcher.lib_add(st, ["a1"], [{"file": "x.mp4"}] + [{"file": f"f{i}.mp4"} for i in range(150)])
    assert len(st["lib"]["a1"]) == 100 and st["lib"]["a1"][-1]["file"] == "f149.mp4"


def test_make_clip_uses_latest_record_banner_and_remembers(env, monkeypatch):
    url, out = env
    seen = {}
    f = out / "c.mp4"; f.write_bytes(b"x")
    monkeypatch.setattr(watcher, "latest_url", lambda s: "https://twitch.tv/videos/1")

    def fake_run(src, outdir, cfg, log, prog, cancel):
        seen.update(src=src, ad=cfg["banners"][0]["file"], mode=cfg["banners"][0]["mode"])
        return [{"file": str(f), "title": "Клип", "rating": 9, "start": 1, "end": 20}]
    monkeypatch.setattr(server.core, "run", fake_run)
    assert call(url, "api/start", {"source": "twitch.tv/alpha", "profile": "a1", "latest": True, "settings": {}}).get("ok")
    for _ in range(50):
        if not server.job["running"]:
            break
        time.sleep(.1)
    assert seen == {"src": "https://twitch.tv/videos/1", "ad": "/ads/b.mp4", "mode": "stop"}
    assert server.job["link"] == "a1" and server.job["t0"] > 0
    r = call(url, "api/linkclips", {"profile": "a1"})
    assert [c["title"] for c in r["clips"]] == ["Клип"]
    assert call(url, "api/linkclips", {"profile": "zz"})["clips"] == []
    f.unlink()
    assert call(url, "api/linkclips", {"profile": "a1"})["clips"] == []  # удалённый файл не показываем


def test_make_clip_unknown_profile(env):
    url, _ = env
    assert "error" in call(url, "api/start", {"source": "x", "profile": "nope", "settings": {}})


def test_latest_url_kick_refused():
    with pytest.raises(ValueError):
        watcher.latest_url("kick.com/foo")


def test_records_endpoint_and_folder(env, monkeypatch):
    url, out = env
    monkeypatch.setattr(watcher, "records", lambda s: [{"title": "t", "url": "u", "duration": 1, "date": "d"}])
    assert call(url, "api/records", {"profile": "a1"})["records"][0]["url"] == "u"
    assert "error" in call(url, "api/records", {"profile": "zz"})
    f = out / "Alpha" / "c.mp4"; f.parent.mkdir(); f.write_bytes(b"x")
    import urllib.request
    h = {"X-Klipper-Token": server.TOKEN}
    assert urllib.request.urlopen(urllib.request.Request(url + "clip/Alpha/c.mp4", headers=h)).read() == b"x"
    assert urllib.request.urlopen(urllib.request.Request(url + "clip/c.mp4", headers=h)).read() == b"x"  # по одному имени тоже находит
    with pytest.raises(Exception):
        urllib.request.urlopen(urllib.request.Request(url + "clip/..%2Fsettings.json", headers=h))


class _Q:
    def __init__(self, r): self.r = r
    def execute(self): return self.r


class _FakeYT:
    def channels(self): return self
    def list(self, **k): return _Q({"items": [{"statistics": {"subscriberCount": "1200", "viewCount": "50000", "videoCount": "40"}}]})
    def reports(self): return self
    def query(self, **k):
        self.q = k
        return _Q({"rows": [[900, 1800, 55, 12, 30, 5]]})


def _tok(tmp_path, monkeypatch, scopes):
    monkeypatch.setattr(publish, "TOKENS", str(tmp_path))
    (tmp_path / "token_a1.json").write_text(json.dumps({"scopes": scopes}))


def test_yt_stats_numbers_and_period(tmp_path, monkeypatch):
    _tok(tmp_path, monkeypatch, [publish.STATS_SCOPE])
    monkeypatch.setattr(publish, "_creds", lambda *a, **k: object())
    fake = _FakeYT()
    r = publish.yt_stats("a1", 28, build=lambda *a, **k: fake)
    assert r == {"days": 28, "subs": 1200, "total_views": 50000, "videos": 40, "views": 900, "hours": 30.0,
                 "likes": 55, "comments": 12, "subs_gain": 25}
    assert "channel==MINE" == fake.q["ids"] and fake.q["startDate"] < fake.q["endDate"]
    assert publish.yt_stats("a1", 0, build=lambda *a, **k: fake) and fake.q["startDate"] == "2005-04-23"


def test_yt_stats_old_token_asks_to_reconnect(tmp_path, monkeypatch):
    _tok(tmp_path, monkeypatch, ["https://www.googleapis.com/auth/youtube.upload"])
    assert not publish.yt_stats_ok("a1")
    with pytest.raises(PermissionError):
        publish.yt_stats("a1", 28, build=lambda *a, **k: _FakeYT())


def test_stats_endpoint_cache_and_period(env, monkeypatch):
    url, _ = env
    n = []
    monkeypatch.setattr(publish, "yt_stats", lambda pid, days: n.append(days) or {"views": 1})
    assert call(url, "api/yt/stats", {"profile": "a1", "days": 7}) == {"views": 1}
    call(url, "api/yt/stats", {"profile": "a1", "days": 7})
    assert n == [7]                                      # второй раз из кэша
    call(url, "api/yt/stats", {"profile": "a1", "days": 7, "fresh": True})
    assert n == [7, 7]
    assert "error" in call(url, "api/yt/stats", {"profile": "a1", "days": 5})
    assert "error" in call(url, "api/yt/stats", {"profile": "zz", "days": 7})
    monkeypatch.setattr(publish, "yt_stats", lambda pid, days: (_ for _ in ()).throw(PermissionError("Подключи YouTube заново")))
    assert "заново" in call(url, "api/yt/stats", {"profile": "a1", "days": 28})["error"]


class _FakeClipYT(_FakeYT):
    def videos(self): return self
    def list(self, **k):
        return _Q({"items": [{"snippet": {"title": "T", "publishedAt": "2026-12-01T10:00:00Z"},
                              "statistics": {"viewCount": "500", "likeCount": "40", "commentCount": "3"}}]})
    def query(self, **k):
        self.q = k
        return _Q({"rows": [["2026-12-01", 10, 60, 2, 1, 1], ["2026-12-02", 30, 120, 4, 0, 2]]})


def test_clip_stats_numbers(tmp_path, monkeypatch):
    _tok(tmp_path, monkeypatch, [publish.STATS_SCOPE])
    monkeypatch.setattr(publish, "_creds", lambda *a, **k: object())
    fake = _FakeClipYT()
    r = publish.yt_clip_stats("a1", "VID", 0, build=lambda *a, **k: fake)
    assert fake.q["filters"] == "video==VID" and fake.q["startDate"] == "2026-12-01"
    assert (r["views"], r["hours"], r["likes"], r["comments"], r["subs_gain"]) == (40, 3.0, 6, 1, 3)
    assert r["daily"] == [10, 30] and r["total_views"] == 500 and r["published"] == "2026-12-01"


def test_clip_vid_saved_and_stats_endpoint(env, monkeypatch):
    url, out = env
    f = out / "a.mp4"; f.write_bytes(b"x")
    st = watcher.load(); watcher.lib_add(st, ["a1"], [{"file": str(f), "title": "t"}]); watcher.save(st)
    assert "error" in call(url, "api/yt/clipstats", {"profile": "a1", "rel": "a.mp4"})   # ещё не на YouTube
    st = watcher.load(); watcher.lib_set_vid(st, "a1", str(f), "VID"); watcher.save(st)
    assert call(url, "api/linkclips", {"profile": "a1"})["clips"][0]["yt"] == "VID"
    n = []
    monkeypatch.setattr(publish, "yt_clip_stats", lambda pid, vid, days: n.append(vid) or {"views": 7})
    assert call(url, "api/yt/clipstats", {"profile": "a1", "rel": "a.mp4", "days": 28}) == {"views": 7}
    call(url, "api/yt/clipstats", {"profile": "a1", "rel": "a.mp4", "days": 28})
    assert n == ["VID"]
    assert "error" in call(url, "api/yt/clipstats", {"profile": "a1", "rel": "../x.mp4"})


def test_max_clips_limits_enqueue():
    w = watcher.Watcher(lambda: {}, None, lambda m: None)
    p = safe.clean_profiles([{**PROF, "yt_auto": True, "max_clips": "2", "publish_times": ["09:00", "9:00"]}])[0]
    assert p["max_clips"] == 2 and p["publish_times"] == ["09:00"]
    st = {"plan": []}
    w.enqueue({"profiles": [p]}, st, [{"file": f"{i}.mp4"} for i in range(5)], "twitch.tv/alpha")
    assert [q["file"] for q in st["plan"]] == ["0.mp4", "1.mp4"]


def test_preset_per_link_applies_look_only():
    pr = {"Ночной": {"sub_size": 99, "find_laugh": 2, "particles": "embers", "tg_token": "SECRET", "profiles": []}}
    cfg = {"profiles": safe.clean_profiles([{**PROF, "preset": "Ночной"}]), "sub_size": 78}
    out = publish.with_ad(cfg, pid="a1", presets=pr)
    assert out["sub_size"] == 99 and out["find_laugh"] == 2 and out["particles"] == "embers"
    assert "tg_token" not in out and out["profiles"] == cfg["profiles"]
    assert publish.with_ad(cfg, pid="a1")["sub_size"] == 78                          # без пресета настройки общие


def test_find_sliders_are_numbers_and_embers_allowed():
    from klipper import core
    c = safe.clean_settings({"find_shots": "9", "find_wow": 4, "particles": "embers"}, core.DEFAULTS)
    assert c == {"find_shots": 9, "find_wow": 4, "particles": "embers"}


def test_sound_score_and_wow_words():
    import numpy as np
    from klipper import core
    f = {"shot": [0] * 5 + [1.0] + [0] * 4, "laugh": [0] * 10}
    s = core.sound_score(f, 10, {"find_shots": 8, "find_laugh": 7})
    assert s.argmax() == 5 and s[5] > 1 and s[0] == 0
    assert core.sound_score(f, 10, {"find_shots": 0, "find_laugh": 7}).sum() == 0     # ползунок 0 выключает признак
    assert core.wow_times([("Ого!", 3, 4), ("ничего", 9, 10), ("себе", 10, 11), ("привет", 12, 13)]) == [3, 10]


def test_feat_block_finds_shot_and_scream():
    import numpy as np
    from klipper import core
    rng = np.random.default_rng(1); sr = core.SR
    x = rng.normal(0, 300, (12, sr)).astype(np.float32)
    x[4, 8000:8300] += rng.normal(0, 20000, 300) * np.exp(-np.arange(300) / 40)
    x[8] += 9000 * np.sin(2 * np.pi * 2500 * np.arange(sr) / sr)
    f = core._feat_block(x)
    assert f["shot"].argmax() == 4 and f["scream"].argmax() == 8 and f["shot"][0] == 0


def test_subtitle_position_in_ass():
    from klipper import core
    cfg = {**core.DEFAULTS}
    w = [("привет", 0.0, 0.5)]
    a = core.make_ass(w, cfg)
    assert ",2,60,60," in a.split("Style: Default")[1].split("\n")[0]
    top = core.make_ass(w, {**cfg, "sub_pos": "top"}).split("Style: Default")[1].split("\n")[0]
    assert ",8,60,60,200,1" in top
    mid = core.make_ass(w, {**cfg, "sub_pos": "middle"}).split("Style: Default")[1].split("\n")[0]
    assert ",2,60,60," in mid and "60,60,9" in mid.replace(",2,60,60,", ",2,60,60,")
    assert safe.clean_settings({"sub_pos": "evil"}, core.DEFAULTS) == {}


def test_ai_rerank_and_fallback(monkeypatch):
    from klipper import core, extras
    cand = [{"start": 0, "end": 30, "score": 5.0}, {"start": 40, "end": 70, "score": 4.0}]
    monkeypatch.setattr(core, "transcribe_clip", lambda s, a, b, c: [("слово", 0, 1)])
    monkeypatch.setattr(extras, "ai_rate", lambda t, c: 9.0 if not hasattr(core, "_n") else 1.0)
    seq = iter([2.0, 9.0])
    monkeypatch.setattr(extras, "ai_rate", lambda t, c: next(seq))
    core._ai_rerank(cand, "x", {}, 100, lambda m: None, None)
    assert cand[0]["start"] == 40 and cand[0]["ai"] == 9.0  # ИИ перевесил звук
    monkeypatch.setattr(extras, "ai_rate", lambda t, c: None)
    c2 = [{"start": 0, "end": 30, "score": 5.0}, {"start": 40, "end": 70, "score": 4.0}]
    core._ai_rerank(c2, "x", {}, 100, lambda m: None, None)
    assert c2[0]["start"] == 0  # ИИ молчит: порядок по звуку
    assert extras.ollama_ready({"ollama_url": "http://evil.example:11434"}) is False
    assert extras.ai_rate("достаточно длинный текст", {"ollama_url": "http://evil.example"}) is None


def test_aisetup_download_pull_and_guards(tmp_path, monkeypatch):
    import http.server, threading, json
    from klipper import aisetup

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            b = b'{"models":[]}'; self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        def do_POST(self):
            self.send_response(200); self.end_headers()
            for d in ({"status": "pulling", "total": 100, "completed": 50}, {"status": "success"}):
                self.wfile.write(json.dumps(d).encode() + b"\n")
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(aisetup, "BASE", f"http://127.0.0.1:{srv.server_port}")
    seen = []
    aisetup.pull("m", lambda f, t: seen.append(f))
    assert seen[0] == 0.5 and aisetup.ready()
    with pytest.raises(RuntimeError):  # чужой хост не качаем
        aisetup._download("https://evil.example/x.exe", str(tmp_path / "x"), lambda f, t: None)
    with pytest.raises(RuntimeError):
        aisetup._download("http://github.com/x", str(tmp_path / "x"), lambda f, t: None)
    srv.shutdown()
    assert aisetup.ready() is False


def test_watcher_tick_persists_init(monkeypatch):
    from klipper import watcher

    def fake_poll(ch, st, **k):
        st.setdefault("init", {})["c"] = True
        return []
    monkeypatch.setattr(watcher, "poll", fake_poll)
    monkeypatch.setattr(watcher, "watch_list", lambda cfg: ["c"])
    w = watcher.Watcher(lambda: {}, None, lambda m: None)
    monkeypatch.setattr(w, "publish_due", lambda cfg: None)
    w.tick()
    assert watcher.load().get("init", {}).get("c") is True  # иначе YouTube каждый раз «первый обход» и ничего не режется


def test_poll_survives_one_bad_channel():
    from klipper import watcher
    calls = []

    def lst(url, tab):
        if "bad" in url:
            raise RuntimeError("yt-dlp")
        calls.append(url)
        return []
    st = {"seen": {}, "live": {}}
    watcher.poll(["https://www.youtube.com/@bad", "https://www.youtube.com/@good"], st, lst=lst)
    assert any("good" in u for u in calls) and "init" in st and "https://www.youtube.com/@bad" not in st["init"]


def test_download_note_is_readable_and_log_does_not_grow():
    from klipper import core, server
    n = core.download_note({"downloaded_bytes": 340 << 20, "total_bytes_estimate": 1000 << 20, "speed": 5 * 1048576})
    assert n == "Скачано 340 МБ из ~1000 · 5.0 МБ/с"
    old = list(server.job["log"])
    server.job["log"] = []
    server.log_line("Скачано 1 МБ")
    server.log_line("Скачано 2 МБ")
    assert server.job["log"] == ["Скачано 2 МБ"]
    server.job["log"] = old


def test_reconnect_marker_and_countdown(tmp_path, monkeypatch):
    import sys, types

    class RefreshError(Exception):
        pass

    class Cred:
        valid, refresh_token = False, "r"

        def refresh(self, _):
            raise RefreshError

        def to_json(self):
            return "{}"

    flow = types.SimpleNamespace(from_client_secrets_file=lambda *a: types.SimpleNamespace(run_local_server=lambda **k: Cred()))
    for name, attrs in {"google.auth.transport.requests": {"Request": object},
                        "google.oauth2.credentials": {"Credentials": types.SimpleNamespace(from_authorized_user_file=lambda f: Cred())},
                        "google_auth_oauthlib.flow": {"InstalledAppFlow": flow}}.items():
        monkeypatch.setitem(sys.modules, name, types.SimpleNamespace(**attrs))
    _tok(tmp_path, monkeypatch, [])
    txt = tmp_path / "channel_a1.txt"
    txt.write_text("K")
    os.utime(txt, (1000, 1000))
    assert publish.yt_until("a1") == 1000 + 7 * 86400 and not publish.yt_expired("a1")
    with pytest.raises(RuntimeError):
        publish._creds("", "a1", login=False)
    assert publish.yt_expired("a1")
    monkeypatch.setattr(publish, "google_client_path", lambda c="": "x")
    publish._creds("", "a1", force=True)  # переподключение поверх старого входа
    assert not publish.yt_expired("a1") and publish.yt_until("a1") > 1000 + 7 * 86400

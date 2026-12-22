import json, time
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
                                                    "pos": "bottom", "dur": 5, "bg": ""}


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

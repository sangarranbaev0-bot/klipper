import json, sys, types
import pytest
from klipper import server


class FakeResp:
    def __init__(self, code, data): self.status_code, self._d = code, data
    def json(self): return self._d
    def raise_for_status(self): pass


def test_update_check(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResp(200, {"tag_name": "v9.0.0", "html_url": "u"}))
    r = server.check_update("me/klipper")
    assert r["new"] is True and r["latest"] == "v9.0.0"
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResp(200, {"tag_name": "v1.0.0", "html_url": "u"}))
    assert server.check_update("me/klipper")["new"] is False
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResp(404, {}))
    with pytest.raises(ValueError):
        server.check_update("me/klipper")
    with pytest.raises(ValueError):
        server.check_update("не репозиторий")


def test_autostart_mac(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(server.Path, "home", classmethod(lambda c: tmp_path))
    (tmp_path / "Library/LaunchAgents").mkdir(parents=True)
    server.set_autostart(True)
    pl = tmp_path / "Library/LaunchAgents/local.klipper.plist"
    assert "RunAtLoad" in pl.read_text()
    server.set_autostart(False)
    assert not pl.exists()


def test_autostart_windows(monkeypatch):
    store = {}
    w = types.SimpleNamespace(HKEY_CURRENT_USER=1, KEY_SET_VALUE=2, REG_SZ=3,
                              OpenKey=lambda *a: "k",
                              SetValueEx=lambda k, n, r, t, v: store.__setitem__(n, v),
                              DeleteValue=lambda k, n: store.pop(n))
    monkeypatch.setitem(sys.modules, "winreg", w)
    monkeypatch.setattr(sys, "platform", "win32")
    server.set_autostart(True)
    assert "main.py" in store["Klipper"]
    server.set_autostart(False)
    assert store == {}


def test_chat_hash_error_message(monkeypatch):
    import requests
    from klipper import chat
    monkeypatch.setattr(requests, "post", lambda *a, **k: FakeResp(200, [{"errors": [{"message": "PersistedQueryNotFound"}]}]))
    with pytest.raises(RuntimeError, match="новый хеш"):
        chat.fetch("1", 100)


def test_report_has_no_tokens(tmp_path, monkeypatch):
    import zipfile
    server.SETTINGS.write_text(json.dumps({"tg_token": "SECRET123", "caption": "hi"}), "utf8")
    z = zipfile.ZipFile(server.make_report())
    assert b"SECRET123" not in b"".join(z.read(n) for n in z.namelist())


def test_install_update_downloads_and_launches(monkeypatch, tmp_path):
    import requests
    import hashlib
    class R:
        text = hashlib.sha256(b"abcdef").hexdigest() + "  Klipper.dmg"
        headers = {"Content-Length": "6"}
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def raise_for_status(self): pass
        def iter_content(self, n): yield b"abc"; yield b"def"
    monkeypatch.setattr(requests, "get", lambda *a, **k: R())  # только для файла .sha256
    from klipper import fastget

    def fake(url, dest, cb, check=None):
        open(dest, "wb").write(b"abcdef"); cb(6, 6)
    monkeypatch.setattr(fastget, "download", fake)
    started = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(server.subprocess, "Popen", lambda cmd: started.append(cmd))
    server.UPD.update(info={"new": True, "url": "u", "latest": "v9",
                            "assets": [("Klipper.dmg", "https://github.com/x/y/releases/download/v9/Klipper.dmg"),
                                       ("Klipper.dmg.sha256", "https://github.com/x/y/releases/download/v9/Klipper.dmg.sha256")]},
                      state="idle", pct=0, err="")
    server.install_update()
    assert server.UPD["state"] == "ready" and server.UPD["pct"] == 100
    assert started[0][0] == "open" and open(started[0][1], "rb").read() == b"abcdef"


def test_install_update_rejects_foreign_url(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    server.UPD["info"] = {"new": True, "url": "u", "latest": "v9", "assets": [("Klipper.dmg", "https://evil.example/Klipper.dmg")]}
    with pytest.raises(ValueError):
        server.install_update()


def test_install_update_rejects_bad_checksum(monkeypatch):
    import requests
    class R:
        text = "0" * 64 + "  Klipper.dmg"
        headers = {"Content-Length": "3"}
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def raise_for_status(self): pass
        def iter_content(self, n): yield b"abc"
    monkeypatch.setattr(requests, "get", lambda *a, **k: R())
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(server.subprocess, "Popen", lambda cmd: pytest.fail("установщик запущен"))
    u = "https://github.com/x/y/releases/download/v9/"
    server.UPD["info"] = {"new": True, "url": "u", "latest": "v9", "assets": [("Klipper.dmg", u + "Klipper.dmg"), ("Klipper.dmg.sha256", u + "Klipper.dmg.sha256")]}
    server.install_update()
    assert server.UPD["state"] == "error"


def test_settings_from_api_are_filtered():
    from klipper import core
    ok = server.merge_settings({"fx_border_color": "ff0000,drawtext=textfile=/etc/passwd", "facecam": [0, 0, 5, 1],
                                "unknown_key": 1, "particles": "x", "clips": "3", "top_text": "привет"})
    assert ok["fx_border_color"] == core.DEFAULTS["fx_border_color"]
    assert ok["facecam"] == core.DEFAULTS["facecam"] and "unknown_key" not in ok
    assert ok["particles"] == "" and ok["clips"] == 3 and ok["top_text"] == "привет"


def test_secret_mask_keeps_token():
    server.safe.write_json(server.SETTINGS, {"tg_token": "REAL"})
    assert server.merge_settings({"tg_token": "***"})["tg_token"] == "REAL"


def test_redact_hides_telegram_token():
    from klipper import safe
    assert "123:ABC" not in safe.redact("Max retries url: /bot123:ABC-d/sendVideo")


def test_publish_only_current_clips(tmp_path):
    f = tmp_path / "x.mp4"
    f.write_bytes(b"1")
    server.job["clips"] = []
    srv, url = server.serve(0)
    import urllib.request, urllib.error
    r = urllib.request.Request(url + "api/publish", json.dumps({"file": str(f), "target": "telegram"}).encode(),
                               {"Content-Type": "application/json", "X-Klipper-Token": server.TOKEN})
    assert "только клипы" in json.loads(urllib.request.urlopen(r).read())["error"]


def test_clip_with_cyrillic_name_is_served(tmp_path, monkeypatch):
    import urllib.parse, urllib.request
    monkeypatch.setattr(server, "OUT", tmp_path)
    (tmp_path / "Громкое_видео_01.mp4").write_bytes(b"x" * 100)
    srv, url = server.serve(0)
    r = urllib.request.urlopen(url + "clip/" + urllib.parse.quote("Громкое_видео_01.mp4"))
    assert r.status == 200
    req = urllib.request.Request(url + "clip/" + urllib.parse.quote("Громкое_видео_01.mp4"), headers={"Range": "bytes=-10"})
    assert len(urllib.request.urlopen(req).read()) == 10


def test_plan_ops_use_stable_ids(tmp_path):
    from klipper import watcher
    watcher.save({"seen": {}, "live": {}, "plan": [
        {"id": "a", "when": "2099-01-01T10:00:00", "target": "telegram", "file": "1.mp4", "done": True},
        {"id": "b", "when": "2099-01-01T11:00:00", "target": "telegram", "file": "2.mp4", "done": False},
        {"id": "c", "when": "2099-01-01T12:00:00", "target": "telegram", "file": "3.mp4", "done": False}]})
    srv, url = server.serve(0)
    import urllib.request
    def op(name, **b):
        r = urllib.request.Request(url + "api/plan/" + name, json.dumps(b).encode(), {"Content-Type": "application/json", "X-Klipper-Token": server.TOKEN})
        urllib.request.urlopen(r).read()
    op("up", id="b")  # сосед выше уже выложен: порядок и время не меняются
    assert [p["id"] for p in watcher.load()["plan"]] == ["a", "b", "c"]
    op("up", id="c")
    assert [p["id"] for p in watcher.load()["plan"]] == ["a", "c", "b"]
    op("remove", id="a")
    assert [p["id"] for p in watcher.load()["plan"]] == ["c", "b"]


def test_api_requires_session_key():
    import urllib.request, urllib.error
    srv, url = server.serve(0)
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(url + "api/state")
    assert e.value.code == 403
    ok = urllib.request.urlopen(urllib.request.Request(url + "api/state", headers={"X-Klipper-Token": server.TOKEN}))
    assert ok.status == 200
    assert server.TOKEN in urllib.request.urlopen(url).read().decode() or "__TOKEN__" not in open(server.UI / "index.html", encoding="utf8").read()


def test_token_goes_to_keychain_not_file(monkeypatch):
    store = {}
    monkeypatch.setattr(server.safe, "secret_set", lambda k, v: store.__setitem__(k, v) or True)
    monkeypatch.setattr(server.safe, "secret_get", lambda k: store.get(k, ""))
    server.save_settings({**server.core.DEFAULTS, "tg_token": "TOP-SECRET-1"})
    assert "TOP-SECRET-1" not in server.SETTINGS.read_text("utf8")
    assert server.load_settings()["tg_token"] == "TOP-SECRET-1"


# ---- профили публикации ----
def _prof(i, src, **kw):
    return {"id": i, "name": i, "sources": src, "tg_token": "t" + i, "tg_chat": "c" + i, "tg_auto": True,
            "yt_secrets": "/x/" + i + ".json", "yt_auto": True, **kw}


def test_clips_go_only_to_profile_of_their_source():
    from klipper import watcher, publish
    w = watcher.Watcher(lambda: {}, None, lambda m: None)
    cfg = {"profiles": [_prof("a", ["twitch.tv/Alpha"]), _prof("b", ["https://www.twitch.tv/beta/"])]}
    st = {"plan": []}
    w.enqueue(cfg, st, [{"file": "1.mp4"}], "https://twitch.tv/alpha")
    assert {p["profile"] for p in st["plan"]} == {"a"}
    assert {p["target"] for p in st["plan"]} == {"telegram", "youtube"}
    w.enqueue(cfg, st, [{"file": "2.mp4"}], "twitch.tv/BETA")
    assert [p["profile"] for p in st["plan"] if p["file"] == "2.mp4"] == ["b", "b"]


def test_unassigned_source_is_not_published():
    from klipper import watcher
    logs = []
    w = watcher.Watcher(lambda: {}, None, logs.append)
    st = {"plan": []}
    w.enqueue({"profiles": [_prof("a", ["twitch.tv/alpha"])], "tg_auto": True, "tg_token": "G", "tg_chat": "G"},
              st, [{"file": "1.mp4"}], "twitch.tv/other")
    assert st["plan"] == [] and "не привязан" in logs[0]


def test_without_profiles_old_global_settings_work():
    from klipper import watcher
    w = watcher.Watcher(lambda: {}, None, lambda m: None)
    st = {"plan": []}
    w.enqueue({"tg_auto": True, "publish_times": []}, st, [{"file": "1.mp4"}], "twitch.tv/any")
    assert len(st["plan"]) == 1 and "profile" not in st["plan"][0]


def test_publish_uses_only_profile_credentials(monkeypatch):
    from klipper import publish
    sent = []
    monkeypatch.setattr(publish, "tg_send", lambda *a: sent.append(a))
    cfg = {"tg_token": "GLOBAL", "tg_chat": "GLOBALCHAT", "profiles": [_prof("a", []), _prof("empty", [], tg_token="")]}
    publish.publish_one(cfg, {"target": "telegram", "file": "f", "profile": "a"})
    assert sent[0][:2] == ("ta", "ca")
    with pytest.raises(RuntimeError):  # у профиля нет токена: общий не подставляется
        publish.publish_one(cfg, {"target": "telegram", "file": "f", "profile": "empty"})
    with pytest.raises(ValueError):
        publish.publish_one(cfg, {"target": "telegram", "file": "f", "profile": "nope"})


def test_youtube_token_file_is_per_profile(monkeypatch, tmp_path):
    from klipper import publish
    import sys, types
    for m in ("googleapiclient", "googleapiclient.discovery", "googleapiclient.http"):
        monkeypatch.setitem(sys.modules, m, types.SimpleNamespace(build=None, MediaFileUpload=None))
    seen = []
    monkeypatch.setattr(publish, "yt_ok", lambda name="": True)
    monkeypatch.setattr(publish, "google_client_path", lambda c="": "/x/client.json")
    monkeypatch.setattr(publish, "_creds", lambda sf="", name="": seen.append(name) or (_ for _ in ()).throw(KeyError))
    cfg = {"profiles": [_prof("a", [], yt_secrets=str(tmp_path / "s.json")), _prof("b", [], yt_secrets=str(tmp_path / "s.json"))]}
    for pid in ("a", "b"):
        with pytest.raises(Exception):
            publish.publish_one(cfg, {"target": "youtube", "file": "f", "profile": pid})
    assert seen == ["a", "b"]


def test_profiles_are_cleaned_and_secrets_hidden(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "SETTINGS", tmp_path / "settings.json")
    store = {}
    monkeypatch.setattr(server.safe, "secret_set", lambda k, v: store.__setitem__(k, v) or True)
    monkeypatch.setattr(server.safe, "secret_get", lambda k: store.get(k, ""))
    cfg = server.merge_settings({"profiles": [{"id": "A b!", "name": "x" * 900, "tg_token": "SECRET-A", "evil": 1,
                                               "yt_privacy": "bad", "publish_times": ["12:00", "99:99", "x"], "sources": ["twitch.tv/a"]}]})
    p = cfg["profiles"][0]
    assert p["id"] == "ab" and len(p["name"]) == 500 and "evil" not in p and p["yt_privacy"] == "private" and p["publish_times"] == ["12:00"]
    server.save_settings(cfg)
    assert "SECRET-A" not in server.SETTINGS.read_text("utf8")
    assert server.load_settings()["profiles"][0]["tg_token"] == "SECRET-A"
    assert server.public_settings()["profiles"][0]["tg_token"] == "***"
    again = server.merge_settings({"profiles": [{"id": "ab", "tg_token": "***", "name": "новое"}]})  # страница вернула звёздочки
    assert again["profiles"][0]["tg_token"] == "SECRET-A"


def test_youtube_not_connected_is_clear_error(monkeypatch):
    from klipper import publish
    monkeypatch.setattr(publish, "yt_ok", lambda name="": False)
    with pytest.raises(RuntimeError, match="не подключён"):
        publish.publish_one({"profiles": [_prof("a", [])]}, {"target": "youtube", "file": "f", "profile": "a"})


def test_watch_list_merges_profile_sources_and_kick_is_skipped():
    from klipper import watcher
    cfg = {"channels": ["twitch.tv/a", " "], "profiles": [_prof("x", ["twitch.tv/b", "twitch.tv/a"]), _prof("y", ["kick.com/k"])]}
    assert watcher.watch_list(cfg) == ["twitch.tv/a", "twitch.tv/b", "kick.com/k"]
    assert watcher.kind("kick.com/k")[0] == "kick"
    seen = {"seen": {}, "live": {}}
    assert watcher.poll(["kick.com/k"], seen, lst=lambda *a: 1 / 0, live=lambda u: 1 / 0) == []  # Kick не уходит на Twitch


def test_run_install_reports_error_instead_of_silence():
    from klipper import server
    server.UPD.update(info=None, state="idle", err="")
    server.run_install()
    assert server.UPD["state"] == "error" and "Новой версии" in server.UPD["err"]
    server.UPD.update(state="idle", err="")  # не оставляем ошибку другим тестам

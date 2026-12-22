import json, sys, types
import pytest
from klipper import server


class FakeResp:
    def __init__(self, code, data): self.status_code, self._d = code, data
    def json(self): return self._d
    def raise_for_status(self): pass


def test_update_check(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResp(200, {"tag_name": "v1.2.0", "html_url": "u"}))
    r = server.check_update("me/klipper")
    assert r["new"] is True and r["latest"] == "v1.2.0"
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
    class R:
        headers = {"Content-Length": "6"}
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def raise_for_status(self): pass
        def iter_content(self, n): yield b"abc"; yield b"def"
    monkeypatch.setattr(requests, "get", lambda *a, **k: R())
    started = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(server.subprocess, "Popen", lambda cmd: started.append(cmd))
    server.UPD.update(info={"new": True, "url": "u", "latest": "v9",
                            "assets": [("Klipper.dmg", "https://github.com/x/y/releases/download/v9/Klipper.dmg")]},
                      state="idle", pct=0, err="")
    server.install_update()
    assert server.UPD["state"] == "ready" and server.UPD["pct"] == 100
    assert started[0][0] == "open" and open(started[0][1], "rb").read() == b"abcdef"


def test_install_update_rejects_foreign_url(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    server.UPD["info"] = {"new": True, "url": "u", "latest": "v9", "assets": [("Klipper.dmg", "https://evil.example/Klipper.dmg")]}
    with pytest.raises(ValueError):
        server.install_update()

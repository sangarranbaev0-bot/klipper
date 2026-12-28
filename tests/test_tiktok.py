import json
import threading
import urllib.request
from urllib.parse import parse_qs, urlparse

import pytest

from klipper import publish, tiktok


class R:
    def __init__(self, j=None, status=201):
        self.j, self.status_code = j, status

    def json(self):
        return self.j


def test_connect_upload_and_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(tiktok, "TOKENS", str(tmp_path / "tt"))
    monkeypatch.setattr(tiktok, "CHUNK", 10)
    ok = {"error": {"code": "ok"}}
    asked, ranges = [], []

    def post(url, **k):
        asked.append((url, k.get("data") or k.get("json")))
        if url.endswith("/oauth/token/"):
            return R({"access_token": "a", "refresh_token": "r", "expires_in": 86400})
        if url.endswith("/init/"):
            return R({**ok, "data": {"upload_url": "https://up", "publish_id": "p1"}})
        return R({**ok, "data": {"status": "SEND_TO_USER_INBOX"}})

    def put(url, data, headers, **k):
        ranges.append((headers["Content-Range"], len(data)))
        return R()

    monkeypatch.setattr(tiktok.requests, "post", post)
    monkeypatch.setattr(tiktok.requests, "put", put)
    monkeypatch.setattr(tiktok.requests, "get", lambda *a, **k: R({**ok, "data": {"user": {"display_name": "Я"}}}))

    def browser(url):  # «пользователь разрешил»: TikTok возвращает в программу код
        q = parse_qs(urlparse(url).query)
        assert len(q["code_challenge"][0]) == 64 and q["scope"] == [tiktok.SCOPES]
        back = f"{tiktok.REDIRECT}?code=c&state={q['state'][0]}"
        threading.Thread(target=lambda: urllib.request.build_opener(urllib.request.ProxyHandler({})).open(back)).start()

    assert tiktok.connect("key", "sec", "p", wait=20, opener=browser) == "Я" and tiktok.ok("p")
    f = tmp_path / "c.mp4"
    f.write_bytes(b"x" * 35)
    item = {"file": str(f), "target": "tiktok", "profile": "p"}
    cfg = {"tt_key": "key", "tt_secret": "sec", "profiles": [{"id": "p", "name": "B"}]}
    publish.publish_one(cfg, item)
    assert ranges == [("bytes 0-9/35", 10), ("bytes 10-19/35", 10), ("bytes 20-34/35", 15)]
    monkeypatch.setattr(tiktok.requests, "post", lambda *a, **k: R({"error": {"code": "spam_risk_too_many_pending_share"}}))
    with pytest.raises(RuntimeError, match="5 неопубликованных"):
        publish.publish_one(cfg, item)
    tiktok.disconnect("p")
    with pytest.raises(RuntimeError, match="не подключён"):
        publish.publish_one(cfg, item)

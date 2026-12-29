"""TikTok: клип уходит черновиком во «Входящие» аккаунта, публикуют его в приложении TikTok.
Нужно своё приложение на developers.tiktok.com (хватает Sandbox, без проверки)."""
import hashlib
import json
import os
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from . import safe

API = "https://open.tiktokapis.com/v2"
AUTH = "https://www.tiktok.com/v2/auth/authorize/"
PORT = 3455
REDIRECT = f"http://127.0.0.1:{PORT}/callback/"  # этот адрес вписывают в приложении TikTok
SCOPES = "user.info.basic,video.upload"
TOKENS = os.path.join(os.path.expanduser("~"), ".klipper_tt")
CHUNK = 32 * 1024 * 1024
ERRORS = {
    "spam_risk_too_many_pending_share": "в TikTok уже 5 неопубликованных черновиков за сутки: опубликуй их или подожди",
    "spam_risk_user_banned_from_posting": "TikTok запретил этому аккаунту публиковать",
    "scope_not_authorized": "нет права на загрузку: в приложении TikTok включи video.upload и подключи заново",
    "access_token_invalid": "TikTok просит подключить аккаунт заново",
    "rate_limit_exceeded": "TikTok: слишком часто, подожди минуту",
}


def _tok(name):
    return os.path.join(TOKENS, f"token_{name or 'main'}.json")


def _load(name):
    try:
        with open(_tok(name), encoding="utf8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def ok(name=""):
    return bool(_load(name).get("refresh_token"))


def account(name=""):
    return _load(name).get("name", "")


def disconnect(name=""):
    try:
        os.unlink(_tok(name))
    except OSError:
        pass


def _token_request(key, secret, **data):
    r = requests.post(API + "/oauth/token/", data={"client_key": key, "client_secret": secret, **data}, timeout=30).json()
    if not r.get("access_token"):
        raise RuntimeError("TikTok не пустил: " + str(r.get("error_description") or r.get("error") or "нет ответа")
                           + ". Проверь Client key и Client secret и подключи заново")
    r["until"] = time.time() + int(r.get("expires_in") or 0)
    return r


def _save(name, tok):
    os.makedirs(TOKENS, exist_ok=True)
    safe.write_json(_tok(name), tok)


def access(key, secret, name=""):
    """Действующий токен: живёт сутки, обновляется сам."""
    t = _load(name)
    if not t.get("refresh_token"):
        raise RuntimeError("TikTok не подключён")
    if t.get("until", 0) < time.time() + 120:
        new = _token_request(key, secret, grant_type="refresh_token", refresh_token=t["refresh_token"])
        t.update(new)
        _save(name, t)
    return t["access_token"]


def _data(r):
    j = r.json()
    e = j.get("error") or {}
    if e.get("code", "ok") != "ok":
        raise RuntimeError("TikTok: " + ERRORS.get(e["code"], f"{e['code']} {e.get('message', '')}".strip()))
    return j.get("data") or {}


def auth_url(key, verifier, state):
    # TikTok для настольных программ ждёт SHA-256 в hex, а не base64url, как в обычном PKCE
    return AUTH + "?" + urlencode({"client_key": key, "response_type": "code", "scope": SCOPES, "redirect_uri": REDIRECT,
                                   "state": state, "code_challenge_method": "S256",
                                   "code_challenge": hashlib.sha256(verifier.encode()).hexdigest()})


def connect(key, secret, name="", wait=300, opener=webbrowser.open):
    """Открывает вход TikTok в браузере и ждёт ответ. Возвращает имя аккаунта."""
    if not key or not secret:
        raise RuntimeError("Впиши Client key и Client secret приложения TikTok: «Все настройки» → «Публикация»")
    verifier, state, got = secrets.token_urlsafe(48), secrets.token_urlsafe(16), {}

    class Back(BaseHTTPRequestHandler):
        def do_GET(self):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if q.get("state") == state:  # чужой запрос на этот порт не принимаем
                got.update(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<h2>Готово. Вернись в Клиппер, эту вкладку можно закрыть.</h2>".encode())

        def log_message(self, *a):
            pass

    with HTTPServer(("127.0.0.1", PORT), Back) as srv:
        srv.timeout = 1
        opener(auth_url(key, verifier, state))
        end = time.time() + wait
        while not got and time.time() < end:
            srv.handle_request()
    if not got.get("code"):
        raise RuntimeError("Вход в TikTok не завершён: " + (got.get("error_description") or got.get("error") or "нет ответа из браузера"))
    tok = _token_request(key, secret, grant_type="authorization_code", code=got["code"], redirect_uri=REDIRECT,
                         code_verifier=verifier)
    try:
        u = _data(requests.get(API + "/user/info/", params={"fields": "display_name"},
                               headers={"Authorization": "Bearer " + tok["access_token"]}, timeout=30))
        tok["name"] = (u.get("user") or {}).get("display_name", "")
    except Exception:
        tok["name"] = ""  # имя только для показа
    _save(name, tok)
    return tok["name"]


def refresh_name(key, secret, name=""):
    """Перечитывает имя аккаунта: его могли поменять в TikTok."""
    u = _data(requests.get(API + "/user/info/", params={"fields": "display_name"},
                           headers={"Authorization": "Bearer " + access(key, secret, name)}, timeout=30))
    new, tok = (u.get("user") or {}).get("display_name", ""), _load(name)
    if new and tok and tok.get("name") != new:
        tok["name"] = new
        _save(name, tok)


def upload(key, secret, path, name="", pause=3):
    """Отправляет файл черновиком. Возвращает номер отправки."""
    head = {"Authorization": "Bearer " + access(key, secret, name), "Content-Type": "application/json; charset=UTF-8"}
    size = os.path.getsize(path)
    chunk = size if size <= 2 * CHUNK else CHUNK
    n = size // chunk  # остаток уходит вместе с последним куском
    d = _data(requests.post(API + "/post/publish/inbox/video/init/", headers=head, timeout=30, json={
        "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": n}}))
    with open(path, "rb") as f:
        for i in range(n):
            a = i * chunk
            body = f.read(chunk if i < n - 1 else size - a)
            r = requests.put(d["upload_url"], data=body, timeout=600, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(body)),
                "Content-Range": f"bytes {a}-{a + len(body) - 1}/{size}"})
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"TikTok не принял файл (код {r.status_code})")
    for _ in range(20):  # TikTok обрабатывает файл: если забракует, лучше узнать сейчас
        s = _data(requests.post(API + "/post/publish/status/fetch/", headers=head, timeout=30,
                                json={"publish_id": d["publish_id"]}))
        if s.get("status") == "FAILED":
            raise RuntimeError("TikTok не принял ролик: " + str(s.get("fail_reason", "")))
        if s.get("status") != "PROCESSING_UPLOAD":
            break
        time.sleep(pause)
    return d["publish_id"]

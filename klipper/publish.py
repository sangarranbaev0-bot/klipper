"""Публикация клипов: Telegram (свой бот) и YouTube Shorts (свои ключи Google) + план по слотам."""
import datetime as dt
import os
import requests

from .safe import redact

API = "https://api.telegram.org"


def tg_connect(token):
    """После нажатия «Старт» в своём боте возвращает id чата."""
    r = requests.get(f"{API}/bot{token}/getUpdates", timeout=20).json()
    if not r.get("ok"):
        raise RuntimeError(r.get("description", "Telegram не принял токен"))
    for u in reversed(r["result"]):
        m = u.get("message") or {}
        if m.get("chat"):
            return str(m["chat"]["id"])
    raise RuntimeError("Открой своего бота в Telegram и нажми «Старт», потом повтори")


def tg_send(token, chat_id, path, caption="", as_file=False):
    if os.path.getsize(path) > 49 * 1024 * 1024:  # лимит бота 50 МБ
        raise RuntimeError("Файл больше 50 МБ, Telegram-бот не примет")
    method, field = ("sendDocument", "document") if as_file else ("sendVideo", "video")
    with open(path, "rb") as f:
        r = requests.post(f"{API}/bot{token}/{method}",
                          data={"chat_id": chat_id, "caption": caption[:1000], "supports_streaming": "true"},
                          files={field: f}, timeout=600).json()
    if not r.get("ok"):
        raise RuntimeError(r.get("description", "Telegram отказал"))


def yt_upload(secrets_file, path, title, desc="", tags=(), privacy="private"):
    """Нужен свой OAuth-клиент Google (client_secret.json). Токен запоминается рядом с ним."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    tok = os.path.join(os.path.dirname(secrets_file), "klipper_youtube_token.json")
    cred = Credentials.from_authorized_user_file(tok, scopes) if os.path.exists(tok) else None
    if not cred or not cred.valid:
        if cred and cred.refresh_token:
            cred.refresh(Request())
        else:
            cred = InstalledAppFlow.from_client_secrets_file(secrets_file, scopes).run_local_server(port=0)
        fd = os.open(tok, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(cred.to_json())
    yt = build("youtube", "v3", credentials=cred)
    body = {"snippet": {"title": title[:100], "description": desc + "\n#Shorts", "tags": list(tags)},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
    req = yt.videos().insert(part="snippet,status", body=body, media_body=MediaFileUpload(path, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]


def plan_slots(n, times, taken, now=None):
    """n ближайших свободных времён публикации. times — ['12:00','18:00'] каждый день."""
    now = now or dt.datetime.now()
    out, day = [], now.date()
    slots = sorted(dt.time.fromisoformat(t) for t in times)
    if not slots:
        return []
    while len(out) < n:
        for s in slots:
            when = dt.datetime.combine(day, s)
            if when > now and when.isoformat() not in taken:
                out.append(when.isoformat())
                if len(out) == n:
                    break
        day += dt.timedelta(days=1)
    return out


def publish_one(cfg, item):
    """item: {file, caption, target}. target: telegram | youtube."""
    if item["target"] == "telegram":
        tg_send(cfg["tg_token"], cfg["tg_chat"], item["file"], item.get("caption", ""), cfg.get("tg_as_file", False))
    elif item["target"] == "youtube":
        tags = [t.strip() for t in cfg.get("yt_tags", "").split(",") if t.strip()]
        yt_upload(cfg["yt_secrets"], item["file"], item.get("caption") or cfg.get("yt_title", "Клип"),
                  cfg.get("yt_desc", ""), tags, cfg.get("yt_privacy", "private"))
    else:
        raise ValueError("неизвестная цель: " + item["target"])

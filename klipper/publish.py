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


def _creds(secrets_file, name=""):
    """Вход в YouTube. Токен лежит рядом с client_secret.json, у каждого профиля свой файл."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    tok = os.path.join(os.path.dirname(secrets_file), f"klipper_youtube_token{'_' + name if name else ''}.json")
    cred = Credentials.from_authorized_user_file(tok, scopes) if os.path.exists(tok) else None
    if not cred or not cred.valid:
        if cred and cred.refresh_token:
            cred.refresh(Request())
        else:
            cred = InstalledAppFlow.from_client_secrets_file(secrets_file, scopes).run_local_server(port=0)
        fd = os.open(tok, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(cred.to_json())
    return cred


def yt_connect(secrets_file, name=""):
    """Открывает браузер Google: выбери нужный канал. Дальше загрузки идут без вопросов."""
    _creds(secrets_file, name)


def yt_upload(secrets_file, path, title, desc="", tags=(), privacy="private", name=""):
    """Нужен свой OAuth-клиент Google (client_secret.json)."""
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    yt = build("youtube", "v3", credentials=_creds(secrets_file, name))
    body = {"snippet": {"title": title[:100], "description": desc + "\n#Shorts", "tags": list(tags)},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
    req = yt.videos().insert(part="snippet,status", body=body, media_body=MediaFileUpload(path, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]


def norm_src(x):
    """twitch.tv/Имя, https://www.twitch.tv/имя/ и «имя» из разных мест сравниваются одинаково."""
    x = str(x).strip().lower().split("?")[0].rstrip("/")
    for pre in ("https://", "http://", "www."):
        x = x.removeprefix(pre)
    return x


def profiles_for(cfg, source):
    """Профили, к которым относится источник. Пустой список: клип никуда не уйдёт."""
    key = norm_src(source)
    return [p for p in cfg.get("profiles") or [] if key in {norm_src(x) for x in p.get("sources", [])}]


def find_profile(cfg, pid):
    for p in cfg.get("profiles") or []:
        if p["id"] == pid:
            return p
    raise ValueError("Профиль публикации не найден")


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
    """item: {file, caption, target, profile?}. С профилем берутся только его ключи и каналы, общие настройки не подмешиваются."""
    name = ""
    if item.get("profile"):
        cfg = find_profile(cfg, item["profile"])
        name = cfg["id"]
    if item["target"] == "telegram":
        if not cfg.get("tg_token") or not cfg.get("tg_chat"):
            raise RuntimeError("Не заполнены токен и чат Telegram" + (f" в профиле «{cfg.get('name')}»" if name else ""))
        tg_send(cfg["tg_token"], cfg["tg_chat"], item["file"], item.get("caption", ""), cfg.get("tg_as_file", False))
    elif item["target"] == "youtube":
        if not cfg.get("yt_secrets"):
            raise RuntimeError("Не указан client_secret.json для YouTube" + (f" в профиле «{cfg.get('name')}»" if name else ""))
        tags = [t.strip() for t in cfg.get("yt_tags", "").split(",") if t.strip()]
        yt_upload(cfg["yt_secrets"], item["file"], item.get("caption") or cfg.get("yt_title", "Клип"),
                  cfg.get("yt_desc", ""), tags, cfg.get("yt_privacy", "private"), name)
    else:
        raise ValueError("неизвестная цель: " + item["target"])

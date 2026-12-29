"""Публикация клипов: Telegram (свой бот) и YouTube Shorts (свои ключи Google) + план по слотам."""
import datetime as dt
import json
import os
import re
import requests
import urllib.request

from . import extras, safe, tiktok
from .safe import redact

API = "https://api.telegram.org"


def tg_connect(token):
    """После нажатия «Старт» в своём боте возвращает (id чата, как он называется)."""
    r = requests.get(f"{API}/bot{token}/getUpdates", timeout=20).json()
    if not r.get("ok"):
        raise RuntimeError(r.get("description", "Telegram не принял токен"))
    for u in reversed(r["result"]):
        m = u.get("message") or {}
        if m.get("chat"):
            c = m["chat"]  # название показываем в интерфейсе: чужой человек мог написать боту первым
            return str(c["id"]), str(c.get("title") or c.get("username") or c.get("first_name") or "")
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


STATS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly", STATS_SCOPE,
          "openid", "https://www.googleapis.com/auth/userinfo.email"]  # почта только для показа под названием канала
TOKENS = os.path.join(os.path.expanduser("~"), ".klipper_yt")
USER_CLIENT = os.path.join(os.path.expanduser("~"), ".klipper_google_client.json")


def google_client_path(custom=""):
    """Файл доступа Google: указанный вручную, выбранный пользователем или вшитый в программу при сборке."""
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (custom, USER_CLIENT, os.path.join(here, "google_client.json")):
        if p and os.path.isfile(p):
            return p
    return ""


def bundled_client():
    return os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "google_client.json"))


def _tok(name, ext="json"):
    return os.path.join(TOKENS, f"{'token' if ext == 'json' else 'channel'}_{name or 'main'}.{ext}")


def yt_ok(name=""):
    return os.path.isfile(_tok(name))


def yt_channel(name=""):
    try:
        with open(_tok(name, "txt"), encoding="utf8") as f:
            return f.read().strip()
    except OSError:
        return ""


TOKEN_DAYS = 7  # проект Google в режиме Testing: вход действует 7 дней


def yt_until(name=""):
    """Когда (unix-время) Google попросит войти снова: считаем от последнего входа."""
    try:
        return int(os.path.getmtime(_tok(name, "txt"))) + TOKEN_DAYS * 86400
    except OSError:
        return 0


def yt_expired(name=""):
    """Google уже отказал сохранённому входу."""
    return os.path.isfile(_tok(name, "dead"))


def _alive(name):
    try:
        os.unlink(_tok(name, "dead"))
    except OSError:
        pass


def _mail(name):
    return os.path.join(TOKENS, f"email_{name or 'main'}.txt")


def yt_email(name=""):
    try:
        with open(_mail(name), encoding="utf8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _save_email(cred, name):
    """Почта аккаунта Google. Без неё вход всё равно рабочий, поэтому ошибки не мешают."""
    try:
        mail = requests.get("https://openidconnect.googleapis.com/v1/userinfo", timeout=30,
                            headers={"Authorization": "Bearer " + cred.token}).json().get("email", "")
    except Exception:
        mail = ""
    try:
        if mail:
            fd = os.open(_mail(name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf8") as f:
                f.write(mail)
        else:
            os.unlink(_mail(name))  # не показываем почту прежнего аккаунта
    except OSError:
        pass


def yt_disconnect(name=""):
    for path in (_tok(name), _tok(name, "txt"), _tok(name, "dead"), _mail(name)):
        try:
            os.unlink(path)
        except OSError:
            pass


def system_proxy():
    """Загрузка на YouTube идёт через httplib2, а он не видит прокси Windows (так работают многие VPN). Передаём его явно."""
    found = urllib.request.getproxies()
    url = found.get("https") or found.get("http")
    if not url or os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY"):
        return
    os.environ["https_proxy"] = "http://" + url.split("://")[-1]
    if not (os.environ.get("no_proxy") or os.environ.get("NO_PROXY")):
        os.environ["no_proxy"] = "127.0.0.1,localhost"  # интерфейс программы и Ollama остаются напрямую


def _creds(secrets_file="", name="", login=True, force=False):
    """Вход в YouTube. У каждого профиля свой токен в папке пользователя, а не рядом с программой (она может быть только для чтения)."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    system_proxy()
    tok = _tok(name)
    if login:
        secrets_file = google_client_path(secrets_file)
        if not secrets_file:
            raise RuntimeError("Нет файла доступа Google (client_secret.json)")
    cred = None
    if os.path.exists(tok) and not force:  # force: «Переподключить» всегда открывает вход Google
        try:
            cred = Credentials.from_authorized_user_file(tok)  # права берём из самого токена: старый токен без статистики продолжает грузить видео
            if not cred.valid:
                if not cred.refresh_token:
                    raise ValueError
                cred.refresh(Request())
                _alive(name)
        except Exception as e:
            if type(e).__name__ != "RefreshError" and not isinstance(e, ValueError):
                raise  # нет сети и подобное: не открываем вход заново
            cred = None  # токен старый, отозван или без нужных прав: входим заново
            with open(_tok(name, "dead"), "w"):
                pass  # интерфейс покажет «Переподключить»
    if cred is None and not login:
        raise RuntimeError("YouTube просит переподключить: нажми «Переподключить»")
    if cred is None:
        cred = InstalledAppFlow.from_client_secrets_file(secrets_file, SCOPES).run_local_server(port=0)
        _alive(name)
        if os.path.exists(_tok(name, "txt")):
            os.utime(_tok(name, "txt"))  # новый вход: отсчёт 7 дней заново
    os.makedirs(TOKENS, exist_ok=True)
    safe.write_json(tok, json.loads(cred.to_json()))
    return cred


def yt_stats_ok(name=""):
    """Есть ли у сохранённого входа право читать статистику (токены до версии 1.1.4 его не имеют)."""
    try:
        with open(_tok(name), encoding="utf8") as f:
            return STATS_SCOPE in (json.load(f).get("scopes") or [])
    except (OSError, ValueError):
        return False


def yt_stats(name="", days=28, build=None):
    """Статистика канала: всего (подписчики, просмотры, видео) и за days дней (0 — за всё время)."""
    if build is None:
        from googleapiclient.discovery import build
    if not yt_stats_ok(name):
        raise PermissionError("Подключи YouTube заново: в программе появилось разрешение на статистику")
    cred = _creds("", name, login=False)
    st = build("youtube", "v3", credentials=cred).channels().list(part="statistics", mine=True).execute()["items"][0]["statistics"]
    end = dt.date.today()
    start = end - dt.timedelta(days=days) if days else dt.date(2005, 4, 23)
    r = build("youtubeAnalytics", "v2", credentials=cred).reports().query(
        ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
        metrics="views,estimatedMinutesWatched,likes,comments,subscribersGained,subscribersLost").execute()
    v, m, lk, cm, g, lost = [float(x or 0) for x in ((r.get("rows") or [[0] * 6])[0] + [0] * 6)[:6]]
    return {"days": days, "subs": None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0)),
            "total_views": int(st.get("viewCount", 0)), "videos": int(st.get("videoCount", 0)),
            "views": int(v), "hours": round(m / 60, 1), "likes": int(lk), "comments": int(cm), "subs_gain": int(g - lost)}


def yt_clip_stats(name, vid, days=0, build=None):
    """Статистика одного ролика: всего и за days дней (0 — с выхода), плюс просмотры по дням."""
    if build is None:
        from googleapiclient.discovery import build
    if not yt_stats_ok(name):
        raise PermissionError("Подключи YouTube заново: в программе появилось разрешение на статистику")
    cred = _creds("", name, login=False)
    items = build("youtube", "v3", credentials=cred).videos().list(part="statistics,snippet", id=vid).execute().get("items")
    if not items:
        raise LookupError("Ролик не найден на YouTube: возможно, он удалён")
    it = items[0]
    pub = dt.date.fromisoformat(it["snippet"]["publishedAt"][:10])
    end = dt.date.today()
    start = max(pub, end - dt.timedelta(days=days)) if days else pub
    r = build("youtubeAnalytics", "v2", credentials=cred).reports().query(
        ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(), dimensions="day", sort="day",
        filters="video==" + vid, metrics="views,estimatedMinutesWatched,likes,comments,subscribersGained").execute()
    rows = r.get("rows") or []
    tot = [sum(float(x[i] or 0) for x in rows) for i in range(1, 6)]
    st = it.get("statistics", {})
    return {"days": days, "title": it["snippet"].get("title", ""), "published": pub.isoformat(), "vid": vid,
            "total_views": int(st.get("viewCount", 0)), "total_likes": int(st.get("likeCount", 0)),
            "total_comments": int(st.get("commentCount", 0)),
            "views": int(tot[0]), "hours": round(tot[1] / 60, 1), "likes": int(tot[2]), "comments": int(tot[3]),
            "subs_gain": int(tot[4]), "daily": [int(float(x[1] or 0)) for x in rows][-60:]}


def yt_connect(secrets_file="", name=""):
    """Открывает браузер Google: выбери нужный канал. Возвращает его название, дальше загрузки идут без вопросов."""
    from googleapiclient.discovery import build
    try:
        with open(_tok(name), encoding="utf8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = None
    cred = _creds(secrets_file, name, force=True)
    items = build("youtube", "v3", credentials=cred).channels().list(part="snippet", mine=True).execute().get("items", [])
    title = items[0]["snippet"]["title"] if items else ""
    if not title:
        if old:
            safe.write_json(_tok(name), old)  # выбрали не тот аккаунт: прежний вход не теряем
        else:
            yt_disconnect(name)
        raise RuntimeError("У этого аккаунта Google нет канала YouTube. Создай канал и повтори")
    fd = os.open(_tok(name, "txt"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf8") as f:
        f.write(title)
    _save_email(cred, name)
    return title


def yt_refresh_channel(name="", build=None):
    """Перечитывает название канала: его могли переименовать на YouTube."""
    if build is None:
        from googleapiclient.discovery import build
    cred = _creds("", name, login=False)
    items = build("youtube", "v3", credentials=cred).channels().list(part="snippet", mine=True).execute().get("items", [])
    title = items[0]["snippet"]["title"] if items else ""
    if title and title != yt_channel(name):
        f, old = _tok(name, "txt"), None
        if os.path.exists(f):
            old = os.stat(f)
        with open(f, "w", encoding="utf8") as out:
            out.write(title)
        if old:
            os.utime(f, (old.st_atime, old.st_mtime))  # по дате файла считаются 7 дней входа
    return title


def yt_upload(secrets_file, path, title, desc="", tags=(), privacy="private", name="", publish_at=""):
    """Нужен свой OAuth-клиент Google (client_secret.json)."""
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    yt = build("youtube", "v3", credentials=_creds(secrets_file, name))
    w, h = extras.clip_size(path)
    if w <= h and "#shorts" not in desc.lower():  # горизонтальное видео не помечаем как Shorts
        desc += "\n#Shorts"
    body = {"snippet": {"title": title[:100], "description": desc, "tags": list(tags)},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
    if publish_at:  # отложенный выход: YouTube требует «private» и сам открывает ролик в это время
        body["status"].update(privacyStatus="private", publishAt=publish_at)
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


def ahead(cfg, item):
    """Открытый ролик на будущее: его сразу отдаём YouTube с временем выхода."""
    if item["target"] != "youtube" or item.get("when", "") <= (dt.datetime.now() + dt.timedelta(minutes=1)).isoformat():
        return False
    if item.get("profile"):
        cfg = next((p for p in cfg.get("profiles") or [] if p["id"] == item["profile"]), {})
    return (item.get("privacy") or cfg.get("yt_privacy")) == "public"


def publish_one(cfg, item):
    """item: {file, caption, target, profile?}. С профилем берутся только его ключи и каналы, общие настройки не подмешиваются."""
    name, app = "", cfg
    later = ahead(cfg, item)  # до подмены cfg профилем: ahead ищет профиль в общих настройках
    if item.get("profile"):
        cfg = find_profile(cfg, item["profile"])
        name = cfg["id"]
    if item["target"] == "telegram":
        if not cfg.get("tg_token") or not cfg.get("tg_chat"):
            raise RuntimeError("Не заполнены токен и чат Telegram" + (f" в профиле «{cfg.get('name')}»" if name else ""))
        tg_send(cfg["tg_token"], cfg["tg_chat"], item["file"], item.get("desc") or item.get("caption", ""),
                cfg.get("tg_as_file", False))
    elif item["target"] == "youtube":
        if name and not yt_ok(name):
            raise RuntimeError(f"YouTube не подключён в профиле «{cfg.get('name')}»")
        if not google_client_path(cfg.get("yt_secrets", "")):
            raise RuntimeError("Нет файла доступа Google для YouTube")
        tags = [t.strip() for t in cfg.get("yt_tags", "").split(",") if t.strip()]
        desc = item.get("desc") or cfg.get("yt_desc", "")
        tags = list(dict.fromkeys(tags + re.findall(r"#(\w+)", desc)))[:15]
        at = ""
        if later:
            at = dt.datetime.fromisoformat(item["when"]).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return yt_upload(cfg.get("yt_secrets", ""), item["file"], item.get("caption") or cfg.get("yt_title") or "Клип",
                         desc, tags, item.get("privacy") or cfg.get("yt_privacy", "private"), name, at)
    elif item["target"] == "tiktok":  # ключи приложения общие, вход у каждой связки свой
        if not tiktok.ok(name):
            raise RuntimeError("TikTok не подключён" + (f" в профиле «{cfg.get('name')}»" if name else ""))
        tiktok.upload(app.get("tt_key", ""), app.get("tt_secret", ""), item["file"], name)
    else:
        raise ValueError("неизвестная цель: " + item["target"])


def with_ad(cfg, source="", pid="", presets=None):
    """Копия настроек для нарезки связки: её баннеры, номер связки и своя папка стримера (клипы разных стримеров не смешиваются)."""
    profs = [p for p in cfg.get("profiles") or [] if (p.get("id") == pid if pid else p in profiles_for(cfg, source))]
    if not profs:
        return cfg
    name = re.sub(r"[^\w\- ]", "", str(profs[0].get("name") or "")).strip()[:40] or profs[0]["id"]
    extra = {"link": profs[0]["id"], "out_sub": name}
    look = (presets or {}).get(profs[0].get("preset") or "")
    if isinstance(look, dict):  # у стримера свой пресет нарезки и оформления
        from .safe import LOOK
        extra.update({k: v for k, v in look.items() if k in LOOK})
    if profs[0].get("video_format"):  # формат, выбранный в связке
        extra["video_format"] = profs[0]["video_format"]
    for k in ("ad_time", "ad_pause"):
        if profs[0].get(k):
            extra[k] = profs[0][k]
    ads = [b for p in profs for b in p.get("ads") or []]
    if ads:
        extra["banners"] = ads
    return dict(cfg, **extra)

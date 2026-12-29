"""Чат Twitch как сигнал: всплеск сообщений = что-то произошло.

Источники: ссылка на запись twitch.tv/videos/ID (скачиваем повтор чата) или
файл чата JSON из TwitchDownloader. Берём только время каждого сообщения.
"""
import json, re
import numpy as np
import requests

GQL = "https://gql.twitch.tv/gql"
CLIENT_ID = "ue6666qo983tsx6so1t0vnawi233wa"  # публичный id плеера, тот же использует yt-dlp
# shortcut: хэш запроса Twitch иногда меняет; тогда fetch упадёт, а клиппер продолжит по звуку
HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"


def vod_id(url):
    m = re.search(r"twitch\.tv/videos/(\d+)", url or "")
    return m.group(1) if m else None


def load_json(path):
    d = json.load(open(path, encoding="utf8"))
    items = d["comments"] if isinstance(d, dict) else d
    return [float(c.get("content_offset_seconds", c.get("contentOffsetSeconds", 0))) for c in items]


def fetch(vid, total, cancel=None, progress=None, client_id=None, sha=None):
    """Времена всех сообщений повтора чата. Листаем по времени (так Twitch не просит проверку)."""
    times, off = [], 0  # Twitch принимает только целые секунды
    while off < total:
        if cancel and cancel.is_set():
            raise InterruptedError
        body = [{"operationName": "VideoCommentsByOffsetOrCursor",
                 "variables": {"videoID": vid, "contentOffsetSeconds": off},
                 "extensions": {"persistedQuery": {"version": 1, "sha256Hash": sha or HASH}}}]
        r = requests.post(GQL, json=body, headers={"Client-ID": client_id or CLIENT_ID}, timeout=20)
        r.raise_for_status()
        j = r.json()[0]
        if "errors" in j:
            m = j["errors"][0].get("message", "ошибка Twitch")
            if "PersistedQuery" in m:
                m += ". Twitch сменил внутренний запрос: впиши новый хеш в «Хеш запроса чата» на вкладке «Нарезка» или загрузи чат файлом JSON"
            raise RuntimeError(m)
        edges = ((j.get("data") or {}).get("video") or {}).get("comments", {}).get("edges") or []
        if not edges:
            off += 30  # пустое место в чате, прыгаем дальше
            continue
        got = [e["node"]["contentOffsetSeconds"] for e in edges]
        times += [t for t in got if t >= off]  # ответ может начинаться чуть раньше запрошенной секунды
        off = int(max(off, max(got))) + 1
        if progress:
            progress(min(off / total, 1))
    return times


def activity(times, n, start=0, delay=5, window=7):
    """Всплеск чата по секундам (z-оценка), сдвинут на задержку реакции зрителей."""
    c = np.zeros(n, dtype=np.float32)
    for t in times:
        i = int(t - start - delay)  # реакция приходит позже события
        if 0 <= i < n:
            c[i] += 1
    if n < 10 or c.sum() == 0:
        return np.zeros(n, dtype=np.float32)
    sm = np.convolve(c, np.ones(window) / window, mode="same")
    base = np.convolve(sm, np.ones(121) / 121, mode="same")
    z = (sm - base) / (sm.std() + 1e-6)
    z[:30] = 0
    z[-30:] = 0
    return z

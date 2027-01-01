"""Чат Twitch как сигнал: всплеск сообщений = что-то произошло.

Источники: ссылка на запись twitch.tv/videos/ID (скачиваем повтор чата) или
файл чата JSON из TwitchDownloader. Берём только время каждого сообщения.
"""
import json, re, time
import numpy as np
import requests

GQL = "https://gql.twitch.tv/gql"
CLIENT_ID = "ue6666qo983tsx6so1t0vnawi233wa"  # публичный id плеера, тот же использует yt-dlp
# shortcut: хэш запроса Twitch иногда меняет; тогда fetch упадёт, а клиппер продолжит по звуку
HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"


def vod_id(url):
    m = re.search(r"twitch\.tv/videos/(\d+)", url or "")
    return m.group(1) if m else None


def _msg(t, name, color, text):
    return [float(t), str(name or "зритель")[:25], str(color or ""), " ".join(str(text or "").split())[:90]]


def load_json(path, texts=None):
    """texts — список, куда дописать [секунда, ник, цвет, сообщение] для окна чата на клипе."""
    d = json.load(open(path, encoding="utf8"))
    items = d["comments"] if isinstance(d, dict) else d
    sec = lambda c: float(c.get("content_offset_seconds", c.get("contentOffsetSeconds", 0)))
    if texts is not None:
        for c in items:
            m, u = c.get("message") or {}, c.get("commenter") or {}
            texts.append(_msg(sec(c), u.get("display_name"), m.get("user_color"), m.get("body")))
    return [sec(c) for c in items]


def _wait(cancel, sec):
    if cancel and cancel.wait(sec):
        raise InterruptedError
    if not cancel:
        time.sleep(sec)


def _page(vid, off, cancel, client_id, sha):
    """Одна страница чата. Сбой сети или перегрузка Twitch: ждём и пробуем ещё, а не бросаем весь чат."""
    body = [{"operationName": "VideoCommentsByOffsetOrCursor",
             "variables": {"videoID": vid, "contentOffsetSeconds": off},
             "extensions": {"persistedQuery": {"version": 1, "sha256Hash": sha or HASH}}}]
    for wait in (2, 5, 10, 0):
        try:
            r = requests.post(GQL, json=body, headers={"Client-ID": client_id or CLIENT_ID}, timeout=20)
            r.raise_for_status()
            j = r.json()[0]
            if "errors" not in j:
                return ((j.get("data") or {}).get("video") or {}).get("comments", {}).get("edges") or []
            m = j["errors"][0].get("message", "ошибка Twitch")
            if "PersistedQuery" in m:
                raise RuntimeError(m + ". Twitch сменил внутренний запрос: впиши новый хеш в «Хеш запроса чата» на вкладке «Нарезка» или загрузи чат файлом JSON")
            err = RuntimeError(m)
        except (requests.RequestException, ValueError) as e:
            err = e
        if not wait:
            raise err
        _wait(cancel, wait)


def fetch(vid, total, cancel=None, progress=None, client_id=None, sha=None, log=None, texts=None):
    """Времена всех сообщений повтора чата. Листаем по времени (так Twitch не просит проверку).
    Если связь пропала посередине, отдаём то, что успели скачать."""
    times, off, empty, last = [], 0, 0, 0.0  # Twitch принимает только целые секунды
    while off < total:
        if cancel and cancel.is_set():
            raise InterruptedError
        _wait(cancel, max(0.0, last + 0.12 - time.monotonic()))  # Twitch пускает около 100 запросов за 10 секунд
        last = time.monotonic()
        try:
            edges = _page(vid, off, cancel, client_id, sha)
        except InterruptedError:
            raise
        except Exception as e:
            if not times:
                raise
            if log:
                log(f"Чат скачан не весь: до {off // 60}-й минуты из {int(total) // 60} ({e})")
            break
        if not edges:
            if empty < 2:  # сверх лимита Twitch отвечает пустой страницей: подождать и спросить снова
                empty += 1
                _wait(cancel, 5)
            else:
                empty, off = 0, off + 30  # и правда пусто, прыгаем дальше
            continue
        empty = 0
        got = [e["node"]["contentOffsetSeconds"] for e in edges]
        times += [t for t in got if t >= off]  # ответ может начинаться чуть раньше запрошенной секунды
        for e, t in zip(edges, got) if texts is not None else []:
            n = e["node"]
            m = n.get("message") or {}
            if t >= off:
                texts.append(_msg(t, (n.get("commenter") or {}).get("displayName"), m.get("userColor"),
                                  "".join(f.get("text") or "" for f in m.get("fragments") or [])))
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

"""Автонарезка: следит за каналами и режет новые записи сама, потом ставит клипы в план публикаций.

Twitch: стрим закончился → через `delay` сек берём последнюю запись. YouTube: каждое новое видео/эфир.
Первый обход только запоминает уже вышедшее, старьё не режем.
"""
import datetime as dt
from .safe import redact
import json
import os
import re
import threading
import uuid
import time
from pathlib import Path

from . import publish, safe

STATE = Path.home() / ".klipper_state.json"


PLAN_LOCK = threading.RLock()  # любое «прочитал план, поменял, записал» идёт под этим замком


def load():
    try:
        st = json.loads(STATE.read_text("utf8"))
    except Exception:
        st = {"seen": {}, "live": {}, "plan": []}
    for p in st.setdefault("plan", []):
        p.setdefault("id", uuid.uuid4().hex[:10])  # стабильный номер: индекс в списке меняется, когда список правят
    return st


def save(st):
    safe.write_json(STATE, st)


def kind(ch):
    ch = ch.strip()
    if "kick.com" in ch:
        return "kick", ch  # слежки за Kick нет: без этой ветки ник ушёл бы на Twitch и порезал бы чужой канал
    if "youtube.com" in ch or ch.startswith("@"):
        return "yt", ch if ch.startswith("http") else f"https://www.youtube.com/{ch}"
    m = re.search(r"(?:twitch\.tv|kick\.com)/([\w]+)", ch)
    name = m.group(1) if m else ch.strip("/")
    return "tw", f"https://www.twitch.tv/{name}"


def _ydl(url, flat=True, n=5):
    from yt_dlp import YoutubeDL
    with YoutubeDL({"quiet": True, "extract_flat": flat, "playlistend": n, "skip_download": True}) as y:
        return y.extract_info(url, download=False)


def is_live(url):
    try:
        return bool(_ydl(url, False).get("is_live"))
    except Exception:
        return False  # yt-dlp бросает ошибку, когда канал не в эфире


def latest(url, tab):
    """[(id, url, duration)] свежие записи канала."""
    info = _ydl(f"{url}/{tab}")
    return [(e["id"], e.get("url") or e.get("webpage_url"), e.get("duration") or 0)
            for e in info.get("entries", []) if e.get("id")]


def lib_add(st, pids, clips):
    """Запоминает сделанные клипы за связками: вкладка связки показывает их и после перезапуска."""
    now = time.strftime("%Y-%m-%d %H:%M")
    for pid in pids:
        L = st.setdefault("lib", {}).setdefault(pid, [])
        have = {x["file"] for x in L}
        for c in clips:
            if c.get("file") and c["file"] not in have:
                L.append({"file": c["file"], "title": c.get("title") or "", "rating": c.get("rating") or 0,
                          "start": c.get("start") or 0, "end": c.get("end") or 0, "when": now})
        del L[:-100]


def lib_set_vid(st, pid, file, vid):
    """Запоминает номер ролика на YouTube у клипа: по нему считается статистика клипа."""
    for c in st.get("lib", {}).get(pid, []):
        if c["file"] == file:
            c["yt"] = vid


def records(source, n=10):
    """Свежие записи канала для выбора: [{title, url, duration, date}]."""
    k, url = kind(source)
    if k == "kick":
        raise ValueError("Kick не поддерживается: вставь ссылку на запись")
    out = []
    for tab in (["videos?filter=archives&sort=time"] if k == "tw" else ["streams", "videos"]):
        for e in _ydl(f"{url}/{tab}", True, n).get("entries", []):
            u = e.get("url") or e.get("webpage_url")
            if not u or any(x["url"] == u for x in out):
                continue
            ts, ud = e.get("timestamp"), str(e.get("upload_date") or "")
            date = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else (f"{ud[:4]}-{ud[4:6]}-{ud[6:8]}" if len(ud) == 8 else "")
            out.append({"title": str(e.get("title") or "")[:120], "url": u, "duration": e.get("duration") or 0, "date": date})
    if not out:
        raise ValueError("Не нашёл записей у этого канала")
    return out[:n]


def latest_url(source):
    """Адрес самой свежей записи канала для ручной кнопки «Сделать клип»."""
    k, url = kind(source)
    if k == "kick":
        raise ValueError("Kick не поддерживается: вставь ссылку на запись во вкладке «Вручную»")
    tabs = ["videos?filter=archives&sort=time"] if k == "tw" else ["streams", "videos"]
    for tab in tabs:
        for _, u, _ in latest(url, tab)[:1]:
            if u:
                return u
    raise ValueError("Не нашёл записей у этого канала")


def watch_list(cfg):
    """Каналы для слежки: общий список и источники всех связок «стример → мой канал»."""
    own = [c for c in cfg.get("channels") or [] if str(c).strip()]
    prof = [x for p in cfg.get("profiles") or [] for x in p.get("sources", [])]
    return list(dict.fromkeys(own + prof))


def poll(channels, st, delay=300, now=time.time, live=is_live, lst=latest):
    """Один обход. Возвращает [(канал, url_записи)] что пора резать."""
    todo = []
    def one(ch):
        k, url = kind(ch)
        if k == "kick":
            return
        seen = st["seen"].setdefault(ch, [])
        first = ch not in st.get("init", {})
        if k == "tw":
            was, nowlive = st["live"].get(ch), live(url)
            if nowlive:
                st["live"][ch] = {"t": now(), "on": True}
                return
            if was and was.get("on"):
                st["live"][ch] = {"t": now(), "on": False}   # эфир закончился, ждём delay
                return
            if was and not was.get("on") and not was.get("done") and now() - was["t"] >= delay:
                was["done"] = True
                for vid, u, _ in lst(url, "videos?filter=archives&sort=time")[:1]:
                    if vid not in seen:
                        todo.append((ch, u or f"https://www.twitch.tv/videos/{vid}", vid))
            elif first:
                seen.extend(v for v, _, _ in lst(url, "videos?filter=archives&sort=time"))
        else:
            vids = lst(url, "videos") + lst(url, "streams")
            if first:
                seen.extend(v for v, _, _ in vids)
            else:
                todo += [(ch, u, vid) for vid, u, d in vids if vid not in seen and d > 60]  # Shorts пропускаем
        st.setdefault("init", {})[ch] = True

    for ch in channels:
        try:
            one(ch)
        except Exception:  # сбой одного канала не должен останавливать остальные
            continue
    return todo


class Watcher(threading.Thread):
    def __init__(self, get_cfg, run_job, log, every=60, presets=None):
        super().__init__(daemon=True)
        self.get_cfg, self.run_job, self.log, self.every = get_cfg, run_job, log, every
        self.stop = threading.Event()
        self.presets = presets or (lambda: {})

    def run(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as e:
                self.log(f"Автонарезка: {redact(e)}")
            self.stop.wait(self.every)

    def tick(self):
        cfg = self.get_cfg()
        with PLAN_LOCK:
            st = load()
        found = []
        for ch, url, vid in poll(watch_list(cfg), st):
            self.log(f"Автонарезка: новая запись {ch}")
            try:
                clips = self.run_job(url, publish.with_ad(cfg, ch, presets=self.presets()))  # блокирует, пока режет; баннер связки уже в настройках
            except Exception as e:  # не отмечаем запись просмотренной: попробуем в следующий раз, но не бесконечно
                n = st.setdefault("fails", {}).get(vid, 0) + 1
                st["fails"][vid] = n
                self.log(f"Автонарезка: {ch}: {redact(e)} (попытка {n} из 3)")
                if n < 3:
                    st["seen"][ch] = [v for v in st["seen"][ch] if v != vid]
                    if st["live"].get(ch):
                        st["live"][ch]["done"] = False  # Twitch: даём ещё попытку
                    continue
                clips = []
            st["seen"][ch].append(vid)
            found.append((ch, clips))
        with PLAN_LOCK:  # свежий план, чтобы не затереть то, что пользователь поправил, пока шла нарезка
            fresh = load()
            fresh["seen"], fresh["live"], fresh["fails"] = st["seen"], st["live"], st.get("fails", {})
            fresh["init"] = st.get("init", {})
            for ch, clips in found:
                lib_add(fresh, [p["id"] for p in publish.profiles_for(cfg, ch)], clips)
                self.enqueue(cfg, fresh, clips, ch)
            save(fresh)
        self.publish_due(cfg)

    def enqueue(self, cfg, st, clips, source=""):
        """Клипы источника идут только в профили, которым он назначен. Если профили заведены, а источник ни к одному не привязан, ничего не публикуется."""
        if cfg.get("profiles"):
            profs = publish.profiles_for(cfg, source)
            if clips and not profs:
                self.log(f"Автонарезка: источник {source} не привязан к профилю публикации, клипы не опубликованы")
        else:
            profs = [dict(cfg, id=None)]  # профилей нет: общие настройки, как раньше
        for p in profs:
            targets = [t for t, on in (("telegram", p.get("tg_auto")), ("youtube", p.get("yt_auto"))) if on]
            mx = int(p.get("max_clips") or 0)
            send = clips[:mx] if mx else clips  # лучшие клипы первыми; остальные остаются в папке, но не публикуются
            if not targets or not send:
                continue
            taken = {q["when"] for q in st["plan"] if q.get("profile") == p["id"]}
            times = p.get("publish_times") or []
            slots = publish.plan_slots(len(send), times, taken) if times else [dt.datetime.now().isoformat()] * len(send)
            for c, when in zip(send, slots):  # лучшие клипы первыми, в ближайшие слоты
                for t in targets:
                    item = {"file": c["file"], "target": t, "when": when, "done": False, "id": uuid.uuid4().hex[:10],
                            "caption": p.get("caption", "")}
                    if p["id"]:
                        item["profile"] = p["id"]
                    st["plan"].append(item)

    def publish_due(self, cfg):
        """Публикует созданное по расписанию. Сеть работает без замка, результат записывается по id."""
        with PLAN_LOCK:
            due = [dict(p) for p in load()["plan"] if not p["done"] and p["when"] <= dt.datetime.now().isoformat()]
        for p in due:
            err = vid = None
            try:
                vid = publish.publish_one(cfg, p)
                self.log(f"Опубликовано: {os.path.basename(p['file'])} → {p['target']}")
            except Exception as e:
                err = redact(e)  # не повторяем бесконечно, ошибка видна в плане
                self.log(f"Не вышло опубликовать {os.path.basename(p['file'])}: {err}")
            with PLAN_LOCK:
                st = load()
                if vid and p.get("profile"):
                    lib_set_vid(st, p["profile"], p["file"], vid)
                for q in st["plan"]:
                    if q["id"] == p["id"]:
                        q["done"] = True
                        if err:
                            q["error"] = err
                save(st)

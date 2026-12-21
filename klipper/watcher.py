"""Автонарезка: следит за каналами и режет новые записи сама, потом ставит клипы в план публикаций.

Twitch: стрим закончился → через `delay` сек берём последнюю запись. YouTube: каждое новое видео/эфир.
Первый обход только запоминает уже вышедшее, старьё не режем.
"""
import datetime as dt
import json
import os
import re
import threading
import time
from pathlib import Path

from . import publish

STATE = Path.home() / ".klipper_state.json"


def load():
    try:
        return json.loads(STATE.read_text("utf8"))
    except Exception:
        return {"seen": {}, "live": {}, "plan": []}


def save(st):
    STATE.write_text(json.dumps(st, ensure_ascii=False), "utf8")


def kind(ch):
    ch = ch.strip()
    if "youtube.com" in ch or ch.startswith("@"):
        return "yt", ch if ch.startswith("http") else f"https://www.youtube.com/{ch}"
    m = re.search(r"(?:twitch\.tv|kick\.com)/([\w]+)", ch)
    name = m.group(1) if m else ch.strip("/")
    return "tw", f"https://www.twitch.tv/{name}"


def _ydl(url, flat=True):
    from yt_dlp import YoutubeDL
    with YoutubeDL({"quiet": True, "extract_flat": flat, "playlistend": 5, "skip_download": True}) as y:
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


def poll(channels, st, delay=300, now=time.time, live=is_live, lst=latest):
    """Один обход. Возвращает [(канал, url_записи)] что пора резать."""
    todo = []
    for ch in channels:
        k, url = kind(ch)
        seen = st["seen"].setdefault(ch, [])
        first = ch not in st.get("init", {})
        if k == "tw":
            was, nowlive = st["live"].get(ch), live(url)
            if nowlive:
                st["live"][ch] = {"t": now(), "on": True}
                continue
            if was and was.get("on"):
                st["live"][ch] = {"t": now(), "on": False}   # эфир закончился, ждём delay
                continue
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
    return todo


class Watcher(threading.Thread):
    def __init__(self, get_cfg, run_job, log, every=60):
        super().__init__(daemon=True)
        self.get_cfg, self.run_job, self.log, self.every = get_cfg, run_job, log, every
        self.stop = threading.Event()

    def run(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as e:
                self.log(f"Автонарезка: {e}")
            self.stop.wait(self.every)

    def tick(self):
        cfg = self.get_cfg()
        st = load()
        for ch, url, vid in poll(cfg.get("channels", []), st):
            self.log(f"Автонарезка: новая запись {ch}")
            clips = self.run_job(url, cfg)  # блокирует, пока режет
            st["seen"][ch].append(vid)
            self.enqueue(cfg, st, clips)
        self.publish_due(cfg, st)
        save(st)

    def enqueue(self, cfg, st, clips):
        targets = [t for t, on in (("telegram", cfg.get("tg_auto")), ("youtube", cfg.get("yt_auto"))) if on]
        if not targets or not clips:
            return
        taken = {p["when"] for p in st["plan"]}
        times = cfg.get("publish_times") or []
        slots = publish.plan_slots(len(clips), times, taken) if times else [dt.datetime.now().isoformat()] * len(clips)
        for c, when in zip(clips, slots):  # лучшие клипы первыми, в ближайшие слоты
            for t in targets:
                st["plan"].append({"file": c["file"], "target": t, "when": when, "done": False,
                                   "caption": cfg.get("caption", "")})

    def publish_due(self, cfg, st):
        for p in st["plan"]:
            if not p["done"] and p["when"] <= dt.datetime.now().isoformat():
                try:
                    publish.publish_one(cfg, p)
                    p["done"] = True
                    self.log(f"Опубликовано: {os.path.basename(p['file'])} → {p['target']}")
                except Exception as e:
                    p["error"] = str(e)
                    p["done"] = True  # не повторяем бесконечно, ошибка видна в плане
                    self.log(f"Не вышло опубликовать {os.path.basename(p['file'])}: {e}")

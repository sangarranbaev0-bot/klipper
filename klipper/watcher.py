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

from . import core, publish, safe

STATE = Path.home() / ".klipper_state.json"


PLAN_LOCK = threading.RLock()  # любое «прочитал план, поменял, записал» идёт под этим замком
PUB_LOCK = threading.Lock()  # публикует кто-то один: иначе расписание и автопилот зальют ролик дважды


def post_text(c, extra=""):
    """Простое описание ролика: название и хештеги клипа."""
    tags = " ".join("#" + str(t).lstrip("#") for t in c.get("tags") or []) or "#shorts"
    return "\n\n".join(x for x in (c.get("description") or c.get("title") or "", extra, tags) if x)


def interrupted():
    """При запуске: загрузку, оборванную закрытием программы, не повторяем сами, чтобы не задвоить ролик."""
    with PLAN_LOCK:
        st = load()
        for p in st["plan"]:
            if p.pop("sending", None) and not p["done"]:
                p.update(done=True, error="Загрузка прервалась. Проверь, появился ли ролик на канале, и запланируй заново")
        save(st)


def made_add(clips):
    """Запоминает нарезанные клипы: вкладка «Публикация» показывает их и после перезапуска."""
    keys = ("file", "title", "description", "rating", "start", "end", "tags", "thumb", "srt", "meta")
    with PLAN_LOCK:
        st = load()
        new = {c["file"]: {k: c.get(k) for k in keys} for c in clips if c.get("file")}
        st["made"] = ([x for x in st.get("made", []) if x["file"] not in new] + list(new.values()))[-500:]
        save(st)


def made_import(root):
    """Один раз подбирает клипы, нарезанные до появления вкладки «Публикация»."""
    with PLAN_LOCK:
        if load().get("imported"):
            return
        found = []
        for m in sorted(Path(root).rglob("*.klipper.json"), key=lambda p: p.stat().st_mtime):
            base = str(m)[: -len(".klipper.json")]
            if "_discarded" in m.parts or not os.path.isfile(base + ".mp4"):
                continue
            try:
                d = json.loads(m.read_text("utf8"))
                found.append({"file": base + ".mp4", "title": d.get("title"), "description": d.get("description"), "tags": d.get("tags"), "meta": str(m),
                              "start": d.get("start"), "end": d.get("end"),
                              "thumb": base + ".jpg" if os.path.isfile(base + ".jpg") else ""})
            except (OSError, ValueError, AttributeError):
                continue
        made_add(found)
        st = load()
        st["imported"] = True
        save(st)


def unpublished(st, root):
    """Клипы, которые ещё нигде не вышли: свежие первыми, с ближайшим назначенным временем."""
    root, out = Path(root).resolve(), []
    sent = {p["file"] for p in st["plan"] if p["done"] and not p.get("error")} | set(st.get("trash", {}))
    for c in st.get("made", [])[::-1]:
        f = Path(c["file"]).resolve()
        if c["file"] in sent or not f.is_file() or not f.is_relative_to(root):
            continue
        mine = [p for p in st["plan"] if p["file"] == c["file"]]
        wait = sorted(p["when"] for p in mine if not p["done"])
        out.append(dict(c, rel=f.relative_to(root).as_posix(), when=wait[0] if wait else "",
                        error=next((p["error"] for p in reversed(mine) if p.get("error")), "")))
    return out


def spare_source(meta_file, folder):
    """Кусок-источник клипа из служебной папки, если на него не ссылается никакой другой клип в folder."""
    def source(f):
        try:
            return Path(json.loads(Path(f).read_text("utf8"))["source"]).resolve()
        except Exception:
            return None
    src = source(meta_file)
    if not src or src.parent.name not in ("_отрезки", "_запас") or src.parent.parent != folder:
        return None
    if any(source(f) == src for f in folder.glob("*.klipper.json") if f != Path(meta_file)):
        return None
    return src


def cleanup(cfg, roots, now=None):
    """Удаляет клипы: вышедшие через `delete_days` дней после выхода, неопубликованные через `keep_days` после
    нарезки. То, что ждёт выхода или не вышло из-за ошибки, не трогает. Заодно убирает брошенные недокачки."""
    days = float(cfg.get("delete_days") or 0)
    keep = float(cfg.get("keep_days") or 0)
    now = now or time.time()
    for r in roots:
        for x in [*Path(r).rglob("*.part"), *Path(r).rglob("*.ytdl")]:
            try:
                if now - x.stat().st_mtime > 86400:
                    x.unlink()
            except OSError:
                pass
    gone = []
    with PLAN_LOCK:
        st = load()
        trash = st.get("trash", {})
        busy = {p["file"] for p in st["plan"] if not p["done"] or p.get("error")}
        old = [f for f, when in trash.items() if days > 0 and now - when >= days * 86400]
        if keep > 0:
            for c in st.get("made", []):
                try:
                    if c["file"] not in trash and now - os.path.getmtime(c["file"]) >= keep * 86400:
                        old.append(c["file"])
                except OSError:
                    pass
        for f in old:
            if f in busy:
                continue
            path = Path(f).resolve()
            if path.suffix.lower() == ".mp4" and any(path.is_relative_to(Path(r).resolve()) for r in roots):
                base = path.with_suffix("")
                extra = [Path(f"{base}{x}") for x in (".jpg", ".srt", ".klipper.json")]
                extra.append(Path(core.clean_copy(path)))
                if src := spare_source(extra[2], path.parent):  # запас для редактора после удаления клипа не нужен
                    extra.append(src)
                try:
                    for x in [path, *extra]:
                        x.unlink(missing_ok=True)
                except OSError:
                    continue  # файл открыт в плеере: попробуем в следующий раз
                gone.append(f)
            trash.pop(f, None)
        if gone:
            st["made"] = [c for c in st.get("made", []) if c["file"] not in gone]
        save(st)
    return gone


def load():
    st = {"seen": {}, "live": {}, "plan": []}
    for i in range(20):
        try:
            st = json.loads(STATE.read_text("utf8"))
        except FileNotFoundError:
            pass
        except OSError:  # Windows: файл на миг занят заменой. Пустой план вместо него стёр бы всё
            if i == 19:
                raise
            time.sleep(0.05)
            continue
        except ValueError:
            os.replace(STATE, str(STATE) + ".bad")  # испорченный файл не затираем молча
        break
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
    with YoutubeDL({"quiet": True, "extract_flat": flat, "playlistend": n, "skip_download": True, "js_runtimes": core.js_runtimes()}) as y:
        return core.online(lambda: y.extract_info(url, download=False))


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


LIVE_EVERY = 900  # во время эфира берём очередной кусок записи раз в 15 минут
LIVE_CLIPS = 2


def poll(channels, st, delay=300, now=time.time, live=is_live, lst=latest, log=None, cut=False):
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
            vod = "videos?filter=archives&sort=time"
            keep = {x: was[x] for x in ("vid", "pos", "fail") if was and x in was}  # сколько эфира уже порезано
            if nowlive:
                rec = st["live"][ch] = {**(keep if was and was.get("on") else {}), "t": now(), "on": True}
                for vid, u, d in lst(url, vod)[:1] if cut else []:
                    if rec.get("vid") != vid:
                        rec.update(vid=vid, pos=0, fail=0)
                    end = int(d) - 60  # самый край записи ещё дописывается
                    if vid not in seen and end - rec["pos"] >= LIVE_EVERY:
                        rec["part"] = [rec["pos"], end]
                        todo.append((ch, u or f"https://www.twitch.tv/videos/{vid}", vid))
                return
            if was and was.get("on"):
                st["live"][ch] = {**keep, "t": now(), "on": False}   # эфир закончился, ждём delay
                return
            if was and not was.get("on") and not was.get("done") and now() - was["t"] >= delay:
                last = lst(url, vod)[:1]
                was["done"] = True  # только после ответа: иначе сбой сети терял запись навсегда
                for vid, u, d in last:
                    if vid in seen:
                        continue
                    if was.get("vid") == vid and was.get("pos"):  # часть уже нарезана в эфире: только остаток
                        if d - was["pos"] < 60:
                            seen.append(vid)
                            continue
                        was["part"] = [was["pos"], int(d)]
                    todo.append((ch, u or f"https://www.twitch.tv/videos/{vid}", vid))
            elif first:
                seen.extend(v for v, _, _ in lst(url, vod))
        else:
            vids = lst(url, "videos") + lst(url, "streams")
            if first:
                seen.extend(v for v, _, _ in vids)
            else:
                todo.extend((ch, u, vid) for vid, u, d in vids if vid not in seen and d > 60)  # Shorts пропускаем
        st.setdefault("init", {})[ch] = True

    for ch in channels:
        try:
            one(ch)
        except Exception as e:  # сбой одного канала не должен останавливать остальные
            if log:
                log(f"Автонарезка: {ch}: {redact(e)}")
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
        every = int(cfg.get("watch_min") or 1)
        due = every <= 1 or time.time() - getattr(self, "polled", 0) >= every * 60 - 5
        if due:
            self.polled = time.time()
        for ch, url, vid in poll(watch_list(cfg), st, log=self.log, cut=bool(cfg.get("cut_live"))) if due else []:
            rec = st["live"].get(ch) or {}
            part = rec.pop("part", None) if rec.get("vid") == vid else None
            on_air = bool(part and rec.get("on"))
            self.log(f"Автонарезка: {'кусок эфира' if on_air else 'новая запись'} {ch}")
            try:
                mine = publish.with_ad(cfg, ch, presets=self.presets())  # баннер связки уже в настройках
                if part:
                    mine = {**mine, "_part": part, **({"clips": LIVE_CLIPS} if on_air else {})}
                clips = self.run_job(url, mine)  # блокирует, пока режет
            except Exception as e:  # не отмечаем запись просмотренной: попробуем в следующий раз, но не бесконечно
                n = st.setdefault("fails", {}).get(vid, 0) + 1
                st["fails"][vid] = n
                self.log(f"Автонарезка: {ch}: {redact(e)} (попытка {n} из 3)")
                if on_air:  # кусок повторим; после трёх неудач пропускаем его
                    rec["fail"] = rec.get("fail", 0) + 1
                    if rec["fail"] >= 3:
                        rec.update(pos=part[1], fail=0)
                    continue
                if n < 3:
                    st["seen"][ch] = [v for v in st["seen"][ch] if v != vid]
                    if st["live"].get(ch):
                        st["live"][ch]["done"] = False  # Twitch: даём ещё попытку
                    continue
                clips = []
            if on_air:
                rec.update(pos=part[1], fail=0)  # запись целиком ещё не просмотрена
            else:
                st["seen"].setdefault(ch, []).append(vid)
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
            targets = [t for t, on in (("telegram", p.get("tg_auto")), ("youtube", p.get("yt_auto")),
                                   ("tiktok", p.get("tt_auto"))) if on]
            mx = int(p.get("max_clips") or 0)
            send = clips[:mx] if mx else clips  # лучшие клипы первыми; остальные остаются в папке, но не публикуются
            if not targets or not send:
                continue
            taken = {q["when"] for q in st["plan"] if q.get("profile") == p["id"]}
            taken |= {w for pid, w in st.get("booked", []) if pid == p["id"]}  # уже отданные YouTube
            times = p.get("publish_times") or []
            slots = publish.plan_slots(len(send), times, taken) if times else [dt.datetime.now().isoformat()] * len(send)
            for c, when in zip(send, slots):  # лучшие клипы первыми, в ближайшие слоты
                for t in targets:
                    item = {"file": c["file"], "target": t, "when": when, "done": False, "id": uuid.uuid4().hex[:10],
                            "caption": p.get("caption") or c.get("title") or "", "desc": post_text(c, p.get("yt_desc", ""))}
                    if p["id"]:
                        item["profile"] = p["id"]
                    if p.get("ask"):  # ждёт «ОК» владельца, сам не выходит
                        item["hold"] = True
                    st["plan"].append(item)

    def publish_due(self, cfg):
        if not PUB_LOCK.acquire(blocking=False):
            return  # уже публикуется: остальное уйдёт на следующем обходе
        try:
            self._publish_due(cfg)
        finally:
            PUB_LOCK.release()

    def _publish_due(self, cfg):
        """Публикует созданное по расписанию. Сеть работает без замка, результат записывается по id."""
        with PLAN_LOCK:
            now = dt.datetime.now().isoformat()
            due = [dict(p) for p in load()["plan"] if not p["done"] and not p.get("hold") and (p["when"] <= now or publish.ahead(cfg, p))]
        for p in due:
            with PLAN_LOCK:  # пока грузили предыдущий, этот могли убрать или перенести
                st = load()
                q = next((q for q in st["plan"] if q["id"] == p["id"] and not q["done"]), None)
                if not q or q["when"] != p["when"]:
                    continue
                q["sending"] = True
                save(st)
            err = vid = None
            offline = False
            later = publish.ahead(cfg, p)  # уйдёт на YouTube заранее, с временем выхода
            try:
                vid = publish.publish_one(cfg, p)
                done = f"Загружено на YouTube, выйдет {p['when'][:16].replace('T', ' ')}" if later else "Опубликовано"
                self.log(f"{done}: {os.path.basename(p['file'])} → {p['target']}")
            except Exception as e:
                err = redact(e)  # не повторяем бесконечно, ошибка видна в плане
                offline = bool(core.NO_DNS.search(str(e)))
                if not (offline and p.get("wait")):  # без интернета повторяем молча, а не строкой на каждом обходе
                    self.log(f"Не вышло опубликовать {os.path.basename(p['file'])}: {err}")
            with PLAN_LOCK:
                st = load()
                if vid and p.get("profile"):
                    lib_set_vid(st, p["profile"], p["file"], vid)
                if not err:
                    # срок до удаления клипа считается от выхода ролика, а не от загрузки
                    st.setdefault("trash", {})[p["file"]] = dt.datetime.fromisoformat(p["when"]).timestamp() if later else time.time()
                if later and not err:  # дальше ролик ведёт YouTube, в программе его не держим
                    now = dt.datetime.now().isoformat()
                    st["booked"] = [b for b in st.get("booked", []) if b[1] > now] + [[p.get("profile"), p["when"]]]
                    st["plan"] = [q for q in st["plan"] if q["id"] != p["id"]]
                for q in st["plan"]:
                    if q["id"] == p["id"]:
                        q.pop("sending", None)
                        q.pop("wait", None)
                        if offline:  # нет интернета: остаётся в плане, уйдёт на следующем обходе
                            q["wait"] = "нет связи с YouTube (проверь VPN), повторю сам"
                            continue
                        q["done"] = True
                        if err:
                            q["error"] = err
                save(st)

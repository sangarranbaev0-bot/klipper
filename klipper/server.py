"""Локальный сервер: интерфейс в браузере/окне + JSON-API. Только stdlib."""
from urllib.parse import urlparse
import json
import shutil
import base64
import hmac, re, mimetypes, secrets, os, subprocess, sys, threading, time, urllib.parse, uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import aisetup, core, enhance, extras, filler, publish, safe, tiktok, watcher

UI = Path(__file__).parent / "ui"
OUT = Path.home() / "Videos" / "Klipper" if sys.platform == "win32" else Path.home() / "Movies" / "Klipper"
SETTINGS = Path.home() / ".klipper_settings.json"

PRESETS = Path.home() / ".klipper_presets.json"
OUT_DIR = lambda: Path(load_settings().get("out_dir") or OUT)
watch = {"w": None}
HISTORY = Path.home() / ".klipper_history.json"
LOG = Path.home() / ".klipper_log.txt"
PREVIEW_LOCK = threading.Lock()
SAMPLES = {}  # путь образца → "loading" или "failed"
SAMPLE_ERR = {}  # путь образца → (когда не вышло, почему)


def sample_for(source):
    """Что показать в живом предпросмотре: свой файл или отрывок стрима (качается в фоне). (источник, состояние)."""
    if source and os.path.isfile(source):
        return source, ""
    path, link = core.stream_sample(source)
    if os.path.isfile(path):
        return path, ""
    failed = SAMPLES.get(path) == "failed" and time.time() - SAMPLE_ERR.get(path, (0, ""))[0] < 60
    if SAMPLES.get(path) != "loading" and not failed:  # после неудачи пробуем снова через минуту
        SAMPLES[path] = "loading"

        def get():
            try:
                core.fetch_sample(path, link)
                SAMPLES.pop(path, None)
            except Exception as e:
                why = safe.redact(e)[:200]
                SAMPLE_ERR[path] = (time.time(), why)
                SAMPLES[path] = "failed"
                log_line("Отрывок стрима для предпросмотра не скачался: " + why)
        threading.Thread(target=get, daemon=True).start()
    # пока качается или если не вышло: показываем свой последний скачанный стрим, а не тестовую картинку
    try:
        own = max(OUT_DIR().rglob("_запас/*.mp4"), key=lambda p: p.stat().st_mtime, default=None)
    except OSError:
        own = None
    return str(own or ""), SAMPLES.get(path, "")
queue = []  # [{"source","settings"}] очередь на нарезку, идёт по одному


def read_history():
    try:
        return json.loads(HISTORY.read_text("utf8"))
    except Exception:
        return []


def hist_add(rec):
    try:
        h = json.loads(HISTORY.read_text("utf8"))
    except Exception:
        h = []
    safe.write_json(HISTORY, ([rec] + h)[:100])


def log_line(s):
    s = safe.redact(s)
    if any(s.startswith(p) and job["log"] and job["log"][-1].startswith(p) for p in ("Скачано ", "Чат скачивается: ")):
        job["log"][-1] = s  # счётчик обновляется на месте, журнал не растёт
        return
    job["log"].append(s)
    # темп нарезки: по нему интерфейс считает остаток [начало, готово, всего, когда готов последний]
    if s.startswith("Кандидатов: "):
        job["pace"] = [time.time()]
    elif (m := re.match(r"Клип (\d+)/(\d+) готов", s)) and job.get("pace"):
        job["pace"] = [job["pace"][0], int(m[1]), int(m[2]), time.time()]
    with open(LOG, "a", encoding="utf8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + s + "\n")

job = {"running": False, "log": [], "progress": 0.0, "clips": [], "error": None, "signal": None}
cancel = threading.Event()
lock = threading.Lock()


SECRETS = ("tg_token", "tt_secret")  # хранятся в системном хранилище ключей, если оно есть
TOKEN = secrets.token_urlsafe(24)  # ключ сессии: без него /api/* не отвечает, чужой локальный процесс не подключится
MODEL = {"state": "idle", "pct": 0, "err": ""}
STATS = {}  # (связка, период) -> (время, ответ): YouTube отдаёт статистику с задержкой, чаще раза в 5 минут не спрашиваем
YT = {"profile": "", "state": "idle", "channel": "", "err": ""}  # вход в YouTube идёт в браузере, страница опрашивает это состояние


TT = {"profile": "", "state": "idle", "err": ""}  # вход в TikTok, как YT


def merge_settings(new):
    """Настройки из запроса: чужие ключи отбрасываются, «***» вместо секрета означает «не менять»."""
    new = safe.clean_settings(new, core.DEFAULTS)
    new.pop("tray", None)  # меняется только галочкой (/api/tray): старые копии настроек в окне и пресетах его не затрут
    for k in SECRETS:
        if new.get(k) == "***":
            del new[k]
    cur = load_settings()
    old = {p["id"]: p.get("tg_token", "") for p in cur.get("profiles", [])}
    for p in new.get("profiles", []):
        if p.get("tg_token") == "***":
            p["tg_token"] = old.get(p["id"], "")
    return {**cur, **new}


def load_settings():
    try:
        d = {**core.DEFAULTS, **json.loads(SETTINGS.read_text("utf8"))}
    except Exception:
        d = dict(core.DEFAULTS)
    for k in SECRETS:
        if not d.get(k):
            d[k] = safe.secret_get(k)
    for p in d.get("profiles", []):
        if not p.get("tg_token"):
            p["tg_token"] = safe.secret_get("tg_token:" + p["id"])
    return d


NAMES_AT = [0.0]


def refresh_names(cfg):
    """Названия каналов и аккаунтов связок: при запуске и раз в 10 минут, в фоне."""
    for p in cfg.get("profiles", []):
        try:
            if publish.yt_ok(p["id"]) and not publish.yt_expired(p["id"]):
                title = publish.yt_refresh_channel(p["id"])
                if title and YT.get("profile") == p["id"]:
                    YT["channel"] = title
        except Exception:
            pass  # нет связи с Google: не пугаем в журнале нарезки, повторим через 10 минут
        try:
            if tiktok.ok(p["id"]) and cfg.get("tt_key") and cfg.get("tt_secret"):
                tiktok.refresh_name(cfg["tt_key"].strip(), cfg["tt_secret"].strip(), p["id"])
        except Exception:
            pass


def public_settings():
    """Настройки для страницы: секреты заменены на «***»."""
    d = load_settings()
    if time.time() - NAMES_AT[0] > 600:
        NAMES_AT[0] = time.time()
        threading.Thread(target=refresh_names, args=(dict(d, profiles=[dict(p) for p in d.get("profiles", [])]),), daemon=True).start()
    d.update({k: "***" for k in SECRETS if d.get(k)})
    d["profiles"] = [dict(p, tg_token="***" if p.get("tg_token") else "", yt_ok=publish.yt_ok(p["id"]),
                          yt_channel=publish.yt_channel(p["id"]), yt_stats=publish.yt_stats_ok(p["id"]), yt_email=publish.yt_email(p["id"]),
                          tt_ok=tiktok.ok(p["id"]), tt_name=tiktok.account(p["id"]), yt_until=publish.yt_until(p["id"]), yt_expired=publish.yt_expired(p["id"])) for p in d.get("profiles", [])]
    return d


def save_settings(cfg):
    out = dict(cfg)
    for k in SECRETS:
        if out.get(k) and safe.secret_set(k, out[k]):
            out[k] = ""  # в файл секрет не пишем, он в хранилище ключей
    out["profiles"] = [dict(p) for p in out.get("profiles", [])]
    for p in out["profiles"]:
        if p.get("tg_token") and safe.secret_set("tg_token:" + p["id"], p["tg_token"]):
            p["tg_token"] = ""
    safe.write_json(SETTINGS, out)


def find_clip(f):
    """Клип из текущей или прошлой нарезки по полному пути или имени. Чужие файлы не принимаются."""
    key = os.path.basename(str(f))
    for c in job["clips"] + [c for c in watcher.load().get("made", [])[::-1] if c["file"] == str(f)]:
        if c.get("file") and os.path.basename(c["file"]) == key:
            return c
    p = Path(str(f)).resolve()  # клип из прошлых нарезок: его данные лежат рядом с файлом
    side = p.with_suffix(".klipper.json")
    if p.suffix.lower() == ".mp4" and p.is_relative_to(OUT_DIR().resolve()) and p.is_file() and (side.is_file() or p.with_suffix(".jpg").is_file()):
        return {"file": str(p), "meta": str(side) if side.is_file() else "", "thumb": str(p.with_suffix(".jpg")), "srt": str(p.with_suffix(".srt"))}
    raise ValueError("Клип не из этой программы")


def meta_path(c):
    m = c.get("meta") or ""
    mp = Path(m).resolve() if m else None
    if not mp or not mp.is_file() or not mp.is_relative_to(OUT_DIR().resolve()):
        raise ValueError("У этого клипа нет данных для правки: пересоберите нарезку")
    return mp


def clip_meta(f):
    c = find_clip(f)
    d = json.loads(meta_path(c).read_text("utf8"))
    src = d.get("source", "")
    try:
        dur = core.duration(src) if src and os.path.isfile(src) else 0
    except Exception:
        dur = 0
    saved = d.get("cfg", {})
    ad = saved.get("ad_file") or next((b.get("file") for b in saved.get("banners") or [] if b.get("file")), "")
    image = str(ad).lower().endswith(core.extras.IMG_EXT)
    total = max(1.0, float(d.get("end") or 0) - float(d.get("start") or 0))
    try:
        length = 0 if not ad else float(saved.get("ad_dur") or 5) if image else core.duration(ad)
    except Exception:
        length = 5
    at = float(saved.get("ad_at", -1))
    at = at if at >= 0 else {"start": min(3.0, total / 2), "late": total * .8}.get(saved.get("ad_time"), total / 2)
    look = {k: saved.get(k, core.DEFAULTS[k]) for k in ("top_text", "music_file", "music_vol", "music_at", "fx_vol", "sub_size", "sub_highlight", "sub_highlight_color", "top_y", "sub_y", "cam_size")}
    look.update(speed=saved.get("speed", 1), nick=bool(saved.get("nick")), fx=saved.get("ed_fx") or [])
    look.update(shots=saved.get("man_shots") or [], cam=saved.get("facecam") if saved.get("cam_manual") else [])
    loud = []  # самые громкие моменты: для подсказок «сделать наезд» и «взять кадр»
    if dur:
        try:
            a, b = float(d.get("start") or 0), float(d.get("end") or 0)
            loud = [round(a + t, 1) for t in core.extras.zoom_times(core.extras.decode(src, a, b - a), b - a)[:3]]
        except Exception:
            pass
    return {"nick": d.get("streamer") or "", "loud": loud, "look": look, "ad": {"file": str(ad), "image": image, "at": at, "len": length},
            "source": src, "start": d.get("start", c.get("start")), "end": d.get("end", c.get("end")),
            "words": d.get("words", []), "dur": dur, "cuts": d.get("cuts", []), "pad": core.PART_PAD,
            "ad_scale": d.get("cfg", {}).get("ad_scale", 100),
            "has_ad": bool(d.get("cfg", {}).get("ad_file") or d.get("cfg", {}).get("banners")),
            "blur_areas": d.get("cfg", {}).get("blur_areas") or []}


def ai_meta(f):
    """Для клипа без названия от ИИ: придумывает и запоминает."""
    c = find_clip(f)
    path = Path(c["file"]).resolve()
    if not path.is_file() or not path.is_relative_to(OUT_DIR().resolve()):
        raise ValueError("Файл клипа не найден")
    meta = Path(c.get("meta") or "")
    meta = str(meta) if meta.is_file() and meta.resolve().is_relative_to(OUT_DIR().resolve()) else ""
    cfg = load_settings()
    cfg = {**core.DEFAULTS, **cfg}
    try:
        got = exclusive(lambda: core.ai_meta(str(path), meta, cfg))
    finally:
        core.release(cfg) if not job["running"] else None
    c.update(got)
    watcher.made_add([c])
    return got


def exclusive(fn):
    """Тяжёлая операция вне основной нарезки: пока идёт нарезка, отказываем, чтобы не делить процессор и данные."""
    with lock:
        if job["running"]:
            raise RuntimeError("Идёт нарезка, дождись конца")
        job.update(running=True, aux=True)  # aux: поиск или правка, а не нарезка
    try:
        return fn()
    finally:
        job.update(running=False, aux=False)


def clip_cfg(mp, look):
    """Настройки для правки: общие, поверх них то, что сохранено в клипе, и только потом изменения из редактора."""
    mine = safe.clean_settings(look if isinstance(look, dict) else {}, core.DEFAULTS)
    saved = json.loads(mp.read_text("utf8")).get("cfg", {})
    return {**merge_settings({}), **saved, **mine}


def rerender_clip(body):
    if watcher.PUB_LOCK.locked():
        raise ValueError("Идёт загрузка ролика: дождись конца и повтори")
    c = find_clip(body["file"])
    mp = meta_path(c)
    cfg = clip_cfg(mp, body.get("settings"))
    edits = body.get("edits") or {}
    if not isinstance(edits, dict):
        raise ValueError("Неверные правки")
    new = exclusive(lambda: core.rerender(str(mp), float(body["start"]), float(body["end"]), edits, cfg))
    job["clips"] = [new if x is c else x for x in job["clips"]]
    watcher.made_add([new])
    return {"clip": new}


ENH = {"state": "idle", "pct": 0, "err": ""}


def enhance_clip(file):
    """Запускает улучшение клипа в фоне. Оригинал остаётся в папке _original."""
    if watcher.PUB_LOCK.locked():
        raise ValueError("Идёт загрузка ролика: дождись конца и повтори")
    if job.get("running") or ENH["state"] == "work":
        raise ValueError("Идёт нарезка или другое улучшение, дождись конца")
    c = find_clip(file)
    f, mp = Path(c["file"]), meta_path(c)
    meta = json.loads(mp.read_text("utf8"))
    if meta.get("enhanced") == f.stat().st_size:
        raise ValueError("Этот клип уже улучшен")

    def work():
        keep = f.parent / "_original" / f.name
        keep.parent.mkdir(exist_ok=True)
        shutil.copy2(f, keep)
        enhance.run(core.ffmpeg_exe(), f, f, lambda x: ENH.update(pct=int(x * 100)), encode=core._run, **core.NO_WINDOW)
        safe.write_json(mp, {**meta, "enhanced": f.stat().st_size})

    def bg():
        try:
            exclusive(work)
            ENH.update(state="done", pct=100)
        except Exception as e:
            ENH.update(state="error", err=safe.redact(e))
    ENH.update(state="work", pct=0, err="")
    threading.Thread(target=bg, daemon=True).start()
    return dict(ENH)


def make_cover(body):
    """Обложка клипа: кадр на выбранной секунде и крупный текст. Кладётся рядом с клипом, как обычная обложка."""
    f = Path(find_clip(body["file"])["file"]).resolve()
    if not f.is_file() or not f.is_relative_to(OUT_DIR().resolve()):
        raise ValueError("Файл клипа не найден")
    pic = str(body.get("picture") or "").strip().strip('"')
    if pic and not (pic.lower().endswith(core.extras.IMG_EXT) and os.path.isfile(pic)):
        raise ValueError("Картинка не найдена: " + pic)
    core.cover(pic or str(f), max(0.0, float(body.get("at") or 0)), str(body.get("text") or "")[:40], str(f.with_suffix(".jpg")))
    return {"ok": True}


def rerender_all(body):
    """Оформление открытого клипа — на остальные клипы той же записи. Моменты и эффекты у каждого свои."""
    first = Path(find_clip(body["file"])["file"]).resolve()
    record = lambda p: clip_order(p, {})["record"]
    look = body.get("settings") or {}
    extra = {k: v for k, v in (body.get("edits") or {}).items() if k in ("speed", "nick", "ad_file", "ad_off", "top_y", "sub_y", "ad_xy", "ad_scale")}
    done, errors = 0, []
    for p in sorted(first.parent.glob("*.mp4")):
        if p == first or "." in p.stem or record(p) != record(first) or not p.with_suffix(".klipper.json").is_file():
            continue
        try:
            d = json.loads(p.with_suffix(".klipper.json").read_text("utf8"))
            rerender_clip({"file": str(p), "start": d["start"], "end": d["end"], "settings": look, "edits": extra})
            done += 1
        except Exception as e:
            errors.append(f"{p.name}: {safe.redact(e)[:100]}")
    return {"done": done, "errors": errors[:5]}


def import_video(path):
    """Своё видео в редактор: копия первых 3 минут в mp4 плюс данные клипа, как у нарезанного."""
    src = Path(str(path or "").strip().strip('"'))
    if src.suffix.lower() not in (".mp4", ".mov", ".mkv", ".avi", ".webm") or not src.is_file():
        raise ValueError("Выбери видеофайл (mp4, mov, mkv, avi, webm)")
    total = core.duration(str(src))
    if total < 3:
        raise ValueError("Видео короче 3 секунд")
    base = OUT_DIR() / "Мои видео"
    keep = base / "_source"  # папки с «_» библиотека не показывает
    keep.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w\- ]", "_", src.stem)[:60].strip() or "video"
    n = 1
    while (base / f"{stem}_{n:02d}.mp4").exists() or (keep / f"{stem}_{n:02d}.mp4").exists():
        n += 1
    name = f"{stem}_{n:02d}.mp4"
    end = min(total, 180.0)
    # shortcut: копия-исходник остаётся после удаления клипа; чистить, если своих видео станет много
    r = core._run(["-i", str(src.resolve()), "-t", f"{end:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                   "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:a", "aac", "-b:a", "160k",
                   "-movflags", "+faststart", "-y", str(keep / name)])
    if r.returncode:
        (keep / name).unlink(missing_ok=True)
        raise ValueError("Это видео не открылось: " + r.stderr.strip()[-200:])
    out = base / name
    shutil.copy(keep / name, out)
    core.cover(str(out), 1.0, "", str(out.with_suffix(".jpg")))
    end = core.duration(str(out))
    safe.write_json(str(out.with_suffix(".klipper.json")), {"source": str(keep / name), "start": 0, "end": end, "words": [],
                    "title": src.stem[:100], "cfg": {"subtitles": False}})
    return {"file": str(out), "cut": total > 180}


def style_video(path, look):
    """Свой готовый клип: в библиотеку и сразу с текущим оформлением (субтитры, кадр, надписи)."""
    r = import_video(path)
    end = core.duration(r["file"])
    rerender_clip({"file": r["file"], "start": 0, "end": end, "settings": look})
    return r


def save_copy(file, to):
    """«Скачать»: копия готового клипа туда, куда показал пользователь."""
    src = Path(find_clip(file)["file"])
    dst = Path(str(to or ""))
    if not dst.is_absolute() or not dst.parent.is_dir():
        raise ValueError("Выбери папку, куда сохранить")
    if dst.suffix.lower() != ".mp4":
        dst = dst.with_name(dst.name + ".mp4")
    if not (dst.exists() and dst.samefile(src)):
        shutil.copy2(src, dst)
    return {"ok": True, "path": str(dst)}


def ad_apply(body):
    """Переставить (или убрать) рекламу в одном готовом клипе."""
    if watcher.PUB_LOCK.locked():
        raise ValueError("Идёт загрузка ролика: дождись конца и повтори")
    f = Path(find_clip(body["file"])["file"]).resolve()
    if not f.is_file() or not f.is_relative_to(OUT_DIR().resolve()):
        raise ValueError("Файл клипа не найден")
    cfg = merge_settings(body.get("settings", {}))
    for p in cfg.get("profiles") or []:  # клип лежит в папке своего стримера: берём баннеры его связки
        linked = publish.with_ad(cfg, pid=p["id"], presets=presets())
        if linked.get("out_sub") == f.parent.name:
            cfg = linked
            break
    when = str(body.get("time"))
    cfg = core.pick_ad(cfg, when, str(body.get("adfile") or "").strip().strip('"'), body.get("pause"), body.get("scale"))
    if when != "none" and not (cfg["ad_file"] or cfg.get("banners")):
        raise ValueError("Не выбран файл рекламы")
    if gone := core.missing_ads(cfg):
        raise ValueError(ask_ad(gone[0]))
    exclusive(lambda: core.redo_ads(str(f), cfg))
    try:  # редактор при пересборке должен помнить выбранную рекламу и её размер
        mp = meta_path(find_clip(body["file"]))
        saved = json.loads(mp.read_text("utf8")).get("cfg", {})
        core._patch_meta(str(mp), cfg={**saved, **{k: cfg[k] for k in ("ad_file", "banners", "ad_time", "ad_pause", "ad_scale") if k in cfg}})
    except (ValueError, OSError):
        pass  # у старого клипа нет данных для правки
    return {"ok": True}


def clip_order(path, c):
    """Для группировки и сортировки: из какой записи клип (по имени без номера), когда сделан, где начинается и баллы."""
    p = Path(path)
    try:
        d = json.loads(p.with_suffix(".klipper.json").read_text("utf8"))
    except (OSError, ValueError):
        d = {}
    scores = c.get("scores") or d.get("scores") or {}
    rating = c.get("rating") or d.get("rating") or (sum(scores.values()) / len(scores) if scores else 0)
    name = d.get("record") or re.sub(r"(_part)?_\d+$", "", p.stem)
    return {"group": str(p.parent / name), "record": name, "mtime": p.stat().st_mtime,
            "start": c.get("start") if c.get("start") is not None else d.get("start") or 0, "rating": rating}


def discard_clip(f):
    c = find_clip(f)
    d = OUT_DIR() / "_discarded"
    d.mkdir(parents=True, exist_ok=True)
    for k in ("file", "thumb", "srt", "meta"):
        p = Path(c.get(k) or "")
        if p.is_file() and p.resolve().is_relative_to(OUT_DIR().resolve()):
            shutil.move(str(p), str(d / p.name))  # не удаляем насовсем, можно достать
    Path(core.clean_copy(c["file"])).unlink(missing_ok=True)
    meta = d / Path(c.get("meta") or "-").name
    if spare := watcher.spare_source(meta, Path(c["file"]).resolve().parent):
        spare.unlink(missing_ok=True)
    job["clips"] = [x for x in job["clips"] if x is not c]
    with watcher.PLAN_LOCK:  # и из расписания, и из вкладки «Публикация»
        st = watcher.load()
        st["made"] = [x for x in st.get("made", []) if x["file"] != c["file"]]
        st["plan"] = [p for p in st["plan"] if p["done"] or p["file"] != c["file"]]
        watcher.save(st)
    return {"ok": True}


def ask_ad(f):
    return f"Файл рекламы не найден: {f}. Выбери его заново («Другой файл…») или отметь «Без рекламы»."


def start_job(body):
    with lock:
        if job["running"]:
            return {"error": "Уже идёт нарезка"}
        cfg = merge_settings(body.get("settings", {}))
        save_settings(cfg)
        pid = str(body.get("profile") or "")
        if pid and not publish.find_profile(cfg, pid):
            return {"error": "Такой связки нет"}
        cfg = publish.with_ad(cfg, pid=pid, presets=presets()) if pid else cfg  # баннер связки ложится поверх клипов
        ad = body.get("ad")
        if isinstance(ad, dict):  # выбор из окна перед нарезкой
            cfg = core.pick_ad(cfg, str(ad.get("time")), str(ad.get("file") or "").strip().strip('"'), ad.get("pause"), ad.get("scale"))
            if gone := core.missing_ads(cfg):  # человек рядом: просим добавить, пока не начали резать
                return {"error": ask_ad(gone[0])}
        job.update(running=True, log=[], progress=0.0, clips=[], error=None, signal=None, link=cfg.get("link", ""), t0=time.time(), pace=None)
        cancel.clear()
        cfg = {**cfg, "_on_signal": lambda g: job.update(signal=g)}  # дорожка стрима для интерфейса

    def work():
        try:
            out = Path(cfg.get("out_dir") or OUT) / cfg.get("out_sub", "")
            src = str(body.get("source", "")).strip().strip('"')
            if body.get("latest"):  # «Сделать клип» на связке: берём свежую запись канала
                log_line("Ищу свежую запись канала…")
                src = watcher.latest_url(src)
            job["clips"] = core.run(src, str(out), cfg, log_line, lambda f: job.update(progress=max(job.get("progress") or 0, f)), cancel)
            watcher.made_add(job["clips"])
            if pid:
                with watcher.PLAN_LOCK:
                    st = watcher.load()
                    watcher.lib_add(st, [pid], job["clips"])
                    watcher.save(st)
            job["progress"] = 1.0
            hist_add({"when": time.strftime("%Y-%m-%d %H:%M"), "source": body.get("source", ""), "clips": len(job["clips"]),
                      "error": None})
        except InterruptedError:
            log_line("Остановлено")
        except Exception as e:
            job["error"] = safe.redact(e)
            log_line("Ошибка: " + str(e))
            hist_add({"when": time.strftime("%Y-%m-%d %H:%M"), "source": body.get("source", ""), "clips": 0, "error": safe.redact(e)})
        finally:
            core.release(cfg)
            job["running"] = False
            next_queued()

    threading.Thread(target=work, daemon=True).start()
    return {"ok": True}


power = {"on": False, "timer": None}  # «выключить компьютер после нарезки»: на один раз, не сохраняется
OFF_DELAY = 60


def _power_off():
    # без /f: программы с несохранённой работой не закрываются силой
    subprocess.run(["shutdown", "/s", "/t", "0"], **core.NO_WINDOW)


def set_poweroff(on):
    if power["timer"]:
        power["timer"].cancel()
    power.update(on=bool(on), timer=None)


def maybe_power_off():
    if not power["on"] or power["timer"] or queue or job["running"] or cancel.is_set():
        return
    power["timer"] = threading.Timer(OFF_DELAY, _power_off)
    power["timer"].daemon = True
    power["timer"].start()


def next_queued():
    if queue and not cancel.is_set():  # следующая в очереди
        nxt = queue.pop(0)
        if "error" in start_job(nxt):  # слот успела занять автонарезка: возвращаем задачу в начало очереди
            queue.insert(0, nxt)
    maybe_power_off()


def run_blocking(url, cfg):
    """Для автонарезки: ждёт, пока освободится обработка, и режет запись."""
    while True:
        with lock:
            if not job["running"]:
                job.update(running=True, log=[], progress=0.0, clips=[], error=None, signal=None, link=cfg.get("link", ""), t0=time.time(), pace=None)
                break
        time.sleep(5)
    cancel.clear()
    cfg = {**cfg, "_on_signal": lambda g: job.update(signal=g)}
    try:
        job["clips"] = core.run(url, str(OUT_DIR() / cfg.get("out_sub", "")), cfg, log_line,
                                lambda f: job.update(progress=max(job.get("progress") or 0, f)), cancel)
        watcher.made_add(job["clips"])
        return job["clips"]
    except Exception as e:
        job["error"] = safe.redact(e)
        log_line("Ошибка: " + safe.redact(e))
        hist_add({"when": time.strftime("%Y-%m-%d %H:%M"), "source": url, "clips": 0, "error": safe.redact(e)})
        raise
    finally:
        core.release(cfg)
        job["running"] = False
        next_queued()


def set_watch(on):
    w = watch["w"]
    if on and w and w.is_alive():
        return  # уже следит; второй порезал бы ту же запись ещё раз, настройки первый читает сам
    if w:
        w.stop.set()
        watch["w"] = None
    if on:
        watch["w"] = watcher.Watcher(load_settings, run_blocking, log_line, presets=presets)
        watch["w"].start()


BUILTIN_PRESETS = {name: {"layout": layout, "subtitles": True, "sub_style": style} for name, layout, style in (
    ("Стример + игра", "facecam", "classic"), ("Стример + игра + залипалка", "facecam+fill", "yellow"),
    ("Только экран", "center", "box"), ("Весь кадр", "blur", "minimal"), ("Диалог", "dialog", "karaoke"),
    ("Диалог + залипалка", "fill+dialog", "karaoke"))}


def own_presets():
    try:
        return json.loads(PRESETS.read_text("utf8"))
    except Exception:
        return {}


def presets():
    return {**BUILTIN_PRESETS, **own_presets()}


# ключи, которые входят в пресет оформления (не токены и не каналы)
LOOK = safe.LOOK


def set_autostart(on):
    """Запуск вместе с системой. Windows — ключ Run в реестре, macOS — LaunchAgent."""
    main = str(Path(__file__).resolve().parent.parent / "main.py")
    cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, main]
    if sys.platform == "win32":
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
        if on:
            py = Path(sys.executable).with_name("pythonw.exe")
            exe = [str(py if py.exists() else sys.executable)] if not getattr(sys, "frozen", False) else cmd
            winreg.SetValueEx(k, "Klipper", 0, winreg.REG_SZ, " ".join(f'"{c}"' for c in exe + ([main] if len(cmd) > 1 else [])))
        else:
            try:
                winreg.DeleteValue(k, "Klipper")
            except FileNotFoundError:
                pass
    elif sys.platform == "darwin":
        pl = Path.home() / "Library/LaunchAgents/local.klipper.plist"
        if on:
            import plistlib
            pl.write_bytes(plistlib.dumps({"Label": "local.klipper", "ProgramArguments": cmd,
                                           "RunAtLoad": True}))
        elif pl.exists():
            pl.unlink()
    else:
        raise RuntimeError("Автозапуск есть только для Windows и macOS")


def check_update(repo, api="https://api.github.com"):
    """Новее ли последний релиз на GitHub, чем эта версия."""
    import requests
    from . import VERSION
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
        raise ValueError("Впиши репозиторий в виде владелец/название")
    for attempt in range(3):  # обрыв связи с GitHub (VPN, антивирус) часто проходит со второго раза
        try:
            r = requests.get(f"{api}/repos/{repo}/releases/latest", timeout=15, headers={"Accept": "application/vnd.github+json"})
            break
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 2:
                raise ValueError("Нет связи с GitHub. Проверь интернет или включи/выключи VPN и нажми «Обновить» ещё раз")
            time.sleep(1)
    if r.status_code == 404:
        raise ValueError("У репозитория нет релизов (или он закрыт)")
    r.raise_for_status()
    j = r.json()
    key = lambda v: [int(x) for x in re.findall(r"\d+", v)]
    return {"current": VERSION, "latest": j["tag_name"], "new": key(j["tag_name"]) > key(VERSION), "url": j["html_url"],
            "assets": [(a["name"], a["browser_download_url"]) for a in j.get("assets", [])]}


UPDATE_REPO = "sangarranbaev0-bot/klipper"  # шит в код: подменить источник обновлений через API или настройки нельзя
AI = {"state": "idle", "pct": 0, "text": "", "err": "", "at": 0, "st": {}}  # установка и состояние локального ИИ (Ollama)


def ai_state():
    """Состояние для интерфейса; Ollama опрашивается не чаще раза в 5 секунд."""
    if time.time() - AI["at"] > 5 and AI["state"] != "work":
        AI["at"], AI["st"] = time.time(), aisetup.status(load_settings().get("ollama_model") or aisetup.MODEL)
    return {k: AI[k] for k in ("state", "pct", "text", "err")} | AI["st"]


def ai_install():
    if AI["state"] == "work":
        return
    AI.update(state="work", pct=0, text="Начинаю…", err="")

    def cb(f, t):
        AI.update(pct=int(f * 100), text=t)
    try:
        aisetup.install_all(cb, load_settings().get("ollama_model") or aisetup.MODEL)
        AI.update(state="done", at=0)
    except Exception as e:
        AI.update(state="error", err=str(e), at=0)


UPD = {"info": None, "state": "idle", "pct": 0, "err": ""}  # состояние обновления для интерфейса


def bg_check():
    try:
        UPD["info"] = check_update(UPDATE_REPO)
    except Exception:
        pass  # нет интернета или репозитория: молчим, это не ошибка программы


def run_install():
    """Запуск в потоке: любая ошибка попадает в состояние, иначе кнопка молчит."""
    try:
        install_update()
    except Exception as e:
        UPD.update(state="error", err=str(e))


def github_url(x):
    host = urlparse(x).hostname or ""
    return x.startswith("https://") and any(host == d or host.endswith("." + d) for d in ("github.com", "githubusercontent.com"))


def update_files(info):
    """Качает только изменившиеся файлы и перезапускает программу. False — не вышло, нужен полный установщик."""
    import requests
    from . import delta
    urls = {n: u for n, u in info["assets"] if u.startswith("https://github.com/")}
    man, files = urls.get("manifest.json"), urls.get("Klipper-files.zip")
    if not man or not files:
        return False

    def prog(got, total):
        UPD.update(pct=int(got * 100 / total), mb=got >> 20, tot=total >> 20, check=False)

    def checked(i, n):
        UPD.update(pct=int(i * 100 / n), mb=0, tot=0, check=True)
    try:
        r = requests.get(man, timeout=30)
        r.raise_for_status()
        delta.apply(r.json(), files, Path(sys.executable).parent, prog, github_url,
                    checked=checked, log=log_line,
                    ready=lambda: not job.get("running") and not watcher.PUB_LOCK.locked())
    except Exception as e:
        log_line(f"обновление по файлам не вышло, качаю установщик целиком: {type(e).__name__}: {e}")
        UPD.update(pct=0, mb=0, tot=0, check=False)
        return False
    UPD["state"] = "ready"
    try:  # версия в списке программ Windows
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Klipper", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, info["latest"].lstrip("v"))
    except OSError:
        pass
    subprocess.Popen([sys.executable, "--after-update"], close_fds=True, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    threading.Timer(1, lambda: os._exit(0)).start()
    return True


def install_update():
    """Скачивает установщик последней версии и запускает его. Windows — Klipper-Setup.exe, Mac — Klipper.dmg."""
    if UPD["state"] == "download":
        return  # уже качается
    if job.get("running"):
        UPD.update(state="error", err="Идёт нарезка: дождись конца и повтори, иначе она оборвётся")
        return
    if watcher.PUB_LOCK.locked():
        UPD.update(state="error", err="Идёт загрузка ролика: дождись конца и повтори")
        return
    import requests, tempfile
    info = UPD["info"]
    if not info or not info["new"]:
        raise ValueError("Новой версии нет")
    want = "Klipper-Setup.exe" if sys.platform == "win32" else "Klipper.dmg" if sys.platform == "darwin" else None
    if not want:
        raise ValueError("Автоустановка есть только для Windows и Mac, скачай релиз вручную: " + info["url"])
    url = next((u for n, u in info["assets"] if n == want), None)
    if not url or not url.startswith("https://github.com/"):
        raise ValueError("В релизе нет файла " + want)
    sha_url = next((u for n, u in info["assets"] if n == want + ".sha256"), None)
    if not sha_url or not sha_url.startswith("https://github.com/"):
        raise ValueError("В релизе нет контрольной суммы " + want + ".sha256, установка отменена")
    UPD.update(state="download", pct=0, err="")
    if sys.platform == "win32" and getattr(sys, "frozen", False) and update_files(info):
        return
    path = os.path.join(tempfile.mkdtemp(), want)
    try:
        from . import fastget

        def prog(got, total):
            UPD.update(pct=int(got * 100 / total) if total else 0, mb=got >> 20, tot=total >> 20)
        fastget.download(url, path, prog, check=github_url)
        import hashlib
        want_sha = requests.get(sha_url, timeout=30).text.split()[0].lower()
        hs = hashlib.sha256()
        with open(path, "rb") as f_:
            for ch in iter(lambda: f_.read(1 << 20), b""):
                hs.update(ch)
        if hs.hexdigest() != want_sha:
            os.unlink(path)
            raise ValueError("Контрольная сумма не совпала, файл повреждён или подменён. Установка отменена")
        UPD["state"] = "ready"
        if sys.platform == "win32":
            subprocess.Popen([path], close_fds=True, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})  # установщик заменит файлы; программе нужно закрыться
            threading.Timer(3, lambda: os._exit(0)).start()
        else:
            subprocess.Popen(["open", path])
    except Exception as e:
        UPD.update(state="error", err=str(e))


def make_report():
    """Архив для поддержки: журнал и история. Токены и ключи не включаем."""
    import zipfile
    out = OUT_DIR() / f"klipper_report_{time.strftime('%Y%m%d_%H%M%S')}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    cfg = {k: v for k, v in load_settings().items() if not any(x in k for x in ("token", "secret", "tg_chat"))}
    cfg["profiles"] = [{k: v for k, v in p.items() if k in ("id", "name", "sources", "tg_auto", "yt_auto")}
                       for p in cfg.get("profiles", [])]  # без токенов, чатов и путей к ключам
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        if LOG.exists():
            z.writestr("log.txt", safe.redact(LOG.read_text("utf8", "replace")))
        if HISTORY.exists():
            z.writestr("history.json", safe.redact(HISTORY.read_text("utf8", "replace")))
        z.writestr("settings.json", json.dumps(cfg, ensure_ascii=False, indent=1))
        z.writestr("system.txt", f"{sys.platform} python {sys.version}")
    return str(out)


def open_folder(path):
    path = str(path)
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def send_file(self, p):
        if not p.is_file():
            return self.send_error(404)
        size = p.stat().st_size
        a, b = 0, size - 1
        rng = self.headers.get("Range")
        if rng:
            try:
                s_, _, e_ = rng.removeprefix("bytes=").partition("-")
                if s_:
                    a, b = int(s_), min(int(e_) if e_ else size - 1, size - 1)
                else:  # «bytes=-500»: последние 500 байт
                    a = max(0, size - int(e_))
                if not 0 <= a <= b:
                    raise ValueError
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(b - a + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
        self.end_headers()
        with open(p, "rb") as f:
            f.seek(a)
            left = b - a + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except OSError:
                    return
                left -= len(chunk)

    def token_ok(self):
        return hmac.compare_digest(self.headers.get("X-Klipper-Token", "").encode("utf8", "replace"), TOKEN.encode())

    def bad_host(self):
        # защита от чужих сайтов (DNS rebinding): принимаем только свой адрес
        if self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
            self.send_error(403)
            return True

    def do_GET(self):
        if self.bad_host():
            return
        path = self.path.split("?")[0]
        if path.startswith("/api/") and not self.token_ok():
            return self.send_error(403)
        if path == "/":
            page = (UI / "index.html").read_text("utf8").replace("__TOKEN__", TOKEN).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            self.end_headers()
            return self.wfile.write(page)
        if path == "/api/state":
            return self.send_json({**job, "settings": public_settings(), "out_dir": str(OUT),
                                   "watching": bool(watch["w"]), "presets": presets(),
                                   "plan": watcher.load().get("plan", []), "styles": filler.STYLES,
                                   "queue": len(queue), "update": UPD, "win": os.name == "nt",
                                   "poweroff": {"on": power["on"], "soon": bool(power["timer"])}, "ai": ai_state(), "model": MODEL, "yt": YT, "tt": TT,
                                   "google": {"ready": bool(publish.google_client_path()), "bundled": publish.bundled_client()}, "history": read_history()})
        if path == "/api/frame":
            try:
                q = dict(x.split("=", 1) for x in self.path.split("?", 1)[1].split("&"))
            except (IndexError, ValueError):
                return self.send_error(400)
            src = urllib.parse.unquote(q.get("src", ""))
            if not os.path.isfile(src):
                return self.send_json({"error": "Файл не найден (для выбора области нужен файл на диске, не ссылка)"}, 404)
            r = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", q.get("t", "5"), "-i", src,
                                "-frames:v", "1", "-vf", "scale=960:-2", "-f", "mjpeg", "-"], capture_output=True, **core.NO_WINDOW)
            if not r.stdout:  # время за концом видео
                r = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", src, "-frames:v", "1",
                                    "-vf", "scale=960:-2", "-f", "mjpeg", "-"], capture_output=True, **core.NO_WINDOW)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(r.stdout)))
            self.end_headers()
            return self.wfile.write(r.stdout)
        if path.startswith("/preview/"):
            name = path[len("/preview/"):]
            if not re.fullmatch(r"\.klipper_preview(_\d+)?\.(mp4|jpg)", name):
                name = ".klipper_preview.jpg"
            return self.send_file(Path.home() / name)
        if path.startswith("/test/"):
            return self.send_file(Path.home() / ".klipper_test.mp4")
        if path.startswith("/edsrc/"):  # исходник клипа для редактора: только тот, что записан в данных своего клипа
            try:
                name = urllib.parse.unquote(path[7:])
                clips = job["clips"] + watcher.load().get("made", [])
                c = find_clip(name) if os.path.isabs(name) else \
                    next(c for c in clips[::-1] if os.path.basename(c.get("file") or "") == name)
                p = Path(json.loads(meta_path(c).read_text("utf8"))["source"])
                if p.suffix.lower() in (".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts"):
                    return self.send_file(p)
            except (StopIteration, ValueError, KeyError, OSError):
                pass
            return self.send_error(404)
        if path.startswith("/edproxy/"):
            if not re.fullmatch(r"\.klipper_proxy_\d+\.mp4", path[9:]):
                return self.send_error(404)
            return self.send_file(Path.home() / path[9:])
        if path.startswith("/clip/"):
            rel = urllib.parse.unquote(path[6:])
            base = (Path(load_settings().get("out_dir") or OUT)).resolve()
            p = (base / rel).resolve()
            if not (p.is_file() and p.is_relative_to(base)):  # старая ссылка по одному имени: ищем в папках стримеров
                name = os.path.basename(rel)
                subs = [d / name for d in base.iterdir() if d.is_dir()] if base.is_dir() else []
                p = max((x for x in subs if x.is_file()), key=lambda x: x.stat().st_mtime, default=p)
            if p.is_file() and p.is_relative_to(base) and p.suffix.lower() in (".mp4", ".jpg", ".srt"):
                return self.send_file(p)
        if path == "/api/clipmeta":
            try:
                f = urllib.parse.unquote(self.path.split("file=", 1)[1].split("&")[0])
                return self.send_json(clip_meta(f))
            except (IndexError, ValueError, OSError) as e:
                return self.send_json({"error": str(e) or "Клип не найден"}, 404)
        self.send_error(404)

    def do_POST(self):
        if self.bad_host() or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.send_error(403)  # чужая страница не может отправить JSON-запрос без разрешения (CORS)
        if not self.token_ok():
            return self.send_error(403)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.send_error(400)
        if not 0 <= n <= 5_000_000:
            return self.send_error(413)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.send_json({"error": "Запрос не разобран"})
        if self.path == "/api/start":
            try:
                return self.send_json(start_job(body))
            except Exception as e:
                return self.send_json({"error": safe.redact(e)})
        if self.path == "/api/cancel":
            cancel.set()
            return self.send_json({"ok": True})
        try:
            return self.post_api(body)
        except Exception as e:
            return self.send_json({"error": safe.redact(e)})

    def post_api(self, body):
        if self.path == "/api/watch":
            cfg = merge_settings(body.get("settings", {}))
            cfg["autopilot"] = bool(body.get("on"))
            save_settings(cfg)
            set_watch(cfg["autopilot"])
            return self.send_json({"ok": True})
        if self.path == "/api/queue":
            queue.append({"source": body["source"], "settings": body.get("settings", {})})
            return self.send_json({"ok": True, "queued": len(queue)})
        if self.path == "/api/queue/clear":
            queue.clear()
            return self.send_json({"ok": True})
        if self.path == "/api/history/clear":
            safe.write_json(HISTORY, [])
            return self.send_json({"ok": True})
        if self.path == "/api/move":
            if job.get("running") or watcher.PUB_LOCK.locked():
                raise ValueError("Сначала дождись конца нарезки и загрузки")
            from . import move
            new = move.start(body.get("folder"))
            self.send_json({"ok": True, "dir": new})
            threading.Timer(1, lambda: os._exit(0)).start()
            return
        if self.path == "/api/quit":
            self.send_json({"ok": True})
            threading.Timer(0.5, lambda: os._exit(0)).start()
            return
        if self.path == "/api/model/download":
            name = body.get("name", "small")
            if name not in ("tiny", "base", "small", "medium", "large-v3") or MODEL["state"] == "download":
                raise ValueError("Неизвестная модель или скачивание уже идёт")

            def dl():
                MODEL.update(state="download", pct=0, err="")
                try:
                    core.ensure_model(name, lambda f: MODEL.update(pct=int(f * 100)))
                    MODEL.update(state="ready", pct=100)
                except Exception as e:
                    MODEL.update(state="error", err=safe.redact(e))
            threading.Thread(target=dl, daemon=True).start()
            return self.send_json({"ok": True})
        if self.path == "/api/ai/install":
            threading.Thread(target=ai_install, daemon=True).start()
            return self.send_json({"ok": True})
        if self.path == "/api/update/install":
            threading.Thread(target=run_install, daemon=True).start()
            return self.send_json({"ok": True})
        if self.path == "/api/update":
            UPD["info"] = check_update(UPDATE_REPO)
            return self.send_json(UPD["info"])
        if self.path == "/api/report":
            return self.send_json({"file": make_report()})
        if self.path == "/api/poweroff":
            set_poweroff(body.get("on"))
            return self.send_json({"ok": True})
        if self.path == "/api/tray":
            save_settings({**load_settings(), "tray": bool(body.get("on"))})
            return self.send_json({"ok": True})
        if self.path == "/api/autostart":
            set_autostart(bool(body["on"]))
            return self.send_json({"ok": True})
        if self.path == "/api/preview":
            src, state = body.get("source", "").strip().strip('"'), ""
            name = ".klipper_preview.jpg"
            if body.get("video"):
                src, state = sample_for(src)
                name = f".klipper_preview_{time.time_ns()}.mp4"
            with PREVIEW_LOCK:  # один кадр за раз, чтобы не грузить компьютер
                core.preview(src, merge_settings(body.get("settings", {})), str(Path.home() / name))
                if body.get("video"):
                    for old in sorted(Path.home().glob(".klipper_preview_*.mp4"))[:-3]:
                        try:
                            old.unlink()
                        except OSError:  # ещё играет в окне
                            pass
            why = SAMPLE_ERR.get(core.stream_sample(body.get("source", "").strip().strip('"'))[0], (0, ""))[1] if state == "failed" else ""
            return self.send_json({"file": "/preview/" + name, "sample": state, "why": why, "own": bool(state and src)})
        if self.path == "/api/test_render":
            src = body["source"].strip().strip('"')
            if not os.path.isfile(src):
                raise ValueError("Для тест-рендера нужен видеофайл на диске")
            out = Path.home() / ".klipper_test.mp4"
            core.test_render(src, merge_settings(body.get("settings", {})), body.get("t", 5), str(out))
            return self.send_json({"file": "/test/" + str(int(time.time()))})
        if self.path == "/api/ready":
            watcher.made_import(OUT_DIR())
            with watcher.PLAN_LOCK:
                clips = watcher.unpublished(watcher.load(), OUT_DIR())
            cfg = load_settings()
            for c in clips:  # клипы, нарезанные раньше: те же хештеги, что у новых
                if "#playerok" not in (c.get("tags") or []):
                    c["tags"] = extras.make_tags(core.folder_nick(Path(c["file"]).parent, cfg))
            for c in clips:
                parts = Path(c["rel"]).parts
                c.update(clip_order(c["file"], c), who=parts[0] if len(parts) > 1 else "Без стримера")
            return self.send_json({"clips": clips})
        if self.path == "/api/aimeta":
            return self.send_json(ai_meta(str(body.get("file") or "")))
        if self.path == "/api/plan/add":
            root = OUT_DIR().resolve()
            with watcher.PLAN_LOCK:
                st = watcher.load()
                known = {str(Path(c["file"]).resolve()): c["file"] for c in
                         job["clips"] + st.get("made", []) +
                         [c for L in st.get("lib", {}).values() for c in L] if c.get("file")}
                new = []
                for it in body.get("items") or []:
                    f = Path(str(it["file"])).resolve()
                    if f.suffix.lower() != ".mp4" or str(f) not in known or not f.is_relative_to(root):
                        raise ValueError("Можно отправлять только клипы из этой программы")
                    if body.get("target") not in ("youtube", "telegram", "tiktok"):
                        raise ValueError("Неизвестно, куда публиковать")
                    when = datetime.fromisoformat(it["when"]) if it.get("when") else datetime.now()
                    item = {"file": known[str(f)], "target": body["target"], "done": False, "id": uuid.uuid4().hex[:10],
                            "when": when.replace(tzinfo=None).isoformat(), "caption": str(it.get("title") or "")[:100],
                            "desc": str(it.get("desc") or "")[:4000]}
                    if it.get("privacy") in ("private", "unlisted", "public"):
                        item["privacy"] = it["privacy"]
                    if body.get("profile"):
                        item["profile"] = str(body["profile"])
                    new.append(item)
                again = {(p["file"], p["target"]) for p in new}
                if any(p.get("sending") and (p["file"], p["target"]) in again for p in st["plan"]):
                    return self.send_json({"error": "Этот клип уже загружается: дождись конца"})  # новое время заменяет старое, а не добавляет второй выход
                st["plan"] = [p for p in st["plan"] if p["done"] or (p["file"], p["target"]) not in again] + new
                watcher.save(st)
            threading.Thread(target=publish_tick, daemon=True).start()  # то, что «сейчас», уходит сразу
            return self.send_json({"ok": True, "added": len(new)})
        if self.path.startswith("/api/plan/"):
            op, now = self.path.rsplit("/", 1)[1], False
            with watcher.PLAN_LOCK:
                st = watcher.load()
                plan = st["plan"]
                idx = next((k for k, p in enumerate(plan) if p["id"] == body.get("id")), -1)
                if op == "clear_done":
                    st["plan"] = [p for p in plan if not p["done"] or p.get("error")]
                elif idx >= 0 and plan[idx].get("sending"):
                    return self.send_json({"error": "Клип уже загружается: дождись конца"})
                elif idx >= 0:
                    if op == "when":
                        when = datetime.fromisoformat(str(body.get("when"))).replace(tzinfo=None)
                        if plan[idx]["done"]:
                            return self.send_json({"error": "Клип уже выложен"})
                        if when <= datetime.now():  # прошедшее время значило бы «выложить сейчас» случайным движением мыши
                            return self.send_json({"error": "Это время уже прошло"})
                        plan[idx]["when"] = when.isoformat()
                        plan[idx].pop("error", None)
                        plan[idx].pop("wait", None)
                    elif op == "ok":
                        plan[idx].pop("hold", None)
                        now = plan[idx]["when"] <= time.strftime("%Y-%m-%dT%H:%M:%S")
                    elif op == "remove":
                        plan.pop(idx)
                    elif op == "now":
                        plan[idx].pop("hold", None)
                        plan[idx].update(when=time.strftime("%Y-%m-%dT%H:%M:%S"), done=False, error=None)
                        now = True
                    elif op in ("up", "down") and not plan[idx]["done"]:  # меняем местами с соседом, который ещё ждёт
                        j = idx - 1 if op == "up" else idx + 1
                        if 0 <= j < len(plan) and not plan[j]["done"] and not plan[j].get("sending"):
                            plan[idx]["when"], plan[j]["when"] = plan[j]["when"], plan[idx]["when"]
                            plan[idx], plan[j] = plan[j], plan[idx]
                watcher.save(st)
            if now:  # публикуем в отдельном потоке, чтобы запрос не висел до конца загрузки
                threading.Thread(target=watcher.Watcher(load_settings, run_blocking, log_line).publish_due,
                                 args=(load_settings(),), daemon=True).start()
            return self.send_json({"ok": True})
        if self.path == "/api/preset":
            p = own_presets()
            p[body["name"]] = safe.clean_settings({k: body["settings"][k] for k in LOOK if k in body["settings"]}, core.DEFAULTS)
            safe.write_json(PRESETS, p)
            return self.send_json({"ok": True})
        if self.path == "/api/preset/delete":
            p = own_presets()
            p.pop(body["name"], None)
            safe.write_json(PRESETS, p)
            return self.send_json({"ok": True})
        if self.path == "/api/filler":
            out = Path.home() / ".klipper_fillers"
            out.mkdir(exist_ok=True)
            f = filler.generate(body["style"], str(out / f"{body['style']}_{int(time.time())}.mp4"),
                                int(body.get("seconds", 45)))
            return self.send_json({"file": f})
        if self.path == "/api/adstage":
            mp = meta_path(find_clip(body["file"]))
            jpg = str(Path.home() / ".klipper_stage.jpg")
            with PREVIEW_LOCK:
                r = core.ad_stage(str(mp), float(body["at"]), body.get("edits") or {}, clip_cfg(mp, body.get("settings")), jpg)
                url = lambda f, kind: f"data:image/{kind};base64," + base64.b64encode(Path(f).read_bytes()).decode()
                r["bg"] = url(jpg, "jpeg")
                if r["ad"]:
                    r["ad"] = url(r["ad"], "png")
            return self.send_json(r)
        if self.path == "/api/edproxy":
            mp = meta_path(find_clip(body["file"]))
            with PREVIEW_LOCK:
                for old in Path.home().glob(".klipper_proxy_*.mp4"):
                    try:
                        old.unlink()
                    except OSError:  # Windows: ещё открыт в плеере, удалим в следующий раз
                        pass
                name = f".klipper_proxy_{time.time_ns()}.mp4"
                r = core.ed_proxy(str(mp), float(body["a"]), float(body["b"]), body.get("edits") or {},
                                  clip_cfg(mp, body.get("settings")), str(Path.home() / name))
            return self.send_json({**r, "name": name})
        if self.path == "/api/media":  # картинка, звук или музыка для живого просмотра
            p = Path(str(body.get("path") or "").strip().strip('"'))
            kind = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
                    ".bmp": "image/bmp", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
                    ".aac": "audio/aac", ".flac": "audio/flac"}.get(p.suffix.lower())
            if not kind or not p.is_file() or p.stat().st_size > 30_000_000:
                raise ValueError("Файл для просмотра не открылся")
            return self.send_json({"url": f"data:{kind};base64," + base64.b64encode(p.read_bytes()).decode()})
        if self.path == "/api/save_as":
            return self.send_json(save_copy(body.get("file"), body.get("to")))
        if self.path == "/api/import":
            look = body.get("style")
            return self.send_json(style_video(body.get("path"), look) if isinstance(look, dict) else import_video(body.get("path")))
        if self.path == "/api/cover":
            return self.send_json(make_cover(body))
        if self.path == "/api/enhance":
            return self.send_json(enhance_clip(body["file"]) if body.get("file") else dict(ENH))
        if self.path == "/api/rerender_all":
            return self.send_json(rerender_all(body))
        if self.path == "/api/rerender":
            return self.send_json(rerender_clip(body))
        if self.path == "/api/ads/apply":
            return self.send_json(ad_apply(body))
        if self.path == "/api/clip/discard":
            return self.send_json(discard_clip(body["file"]))
        if self.path == "/api/signals":
            cfg = merge_settings(body.get("settings", {}))
            return self.send_json(exclusive(lambda: core.signals(str(body["source"]).strip().strip('"'), cfg)))
        if self.path == "/api/search":
            cfg = merge_settings(body.get("settings", {}))
            q = str(body.get("query", "")).strip()[:200]
            if not q:
                raise ValueError("Введите фразу для поиска")
            m = exclusive(lambda: core.search_phrases(str(body["source"]).strip().strip('"'), q, cfg))
            return self.send_json({"matches": m})
        if self.path == "/api/settings":
            save_settings(merge_settings(body.get("settings", {})))
            return self.send_json({"ok": True})
        if self.path == "/api/tg/connect":
            tok = body.get("token", "")
            if tok in ("", "***"):  # поле показывает звёздочки: берём сохранённый токен
                cfg = load_settings()
                tok = publish.find_profile(cfg, body["profile"]).get("tg_token", "") if body.get("profile") else cfg.get("tg_token", "")
            cid, who = publish.tg_connect(tok)
            return self.send_json({"chat": cid, "who": who})
        if self.path == "/api/yt/connect":
            cfg = load_settings()
            p = publish.find_profile(cfg, body["profile"]) if body.get("profile") else dict(cfg, id="", name="общий")
            client = publish.google_client_path(p.get("yt_secrets", ""))
            if not client:
                raise ValueError("Нужен файл доступа Google: выбери client_secret.json")
            if YT["state"] == "waiting":
                raise RuntimeError("Вход в YouTube уже идёт: закончи его в браузере")
            YT.update(profile=p["id"], state="waiting", channel="", err="")

            def auth():
                try:
                    title = publish.yt_connect(client, p["id"])
                    STATS.clear()
                    YT.update(state="ok", channel=title)
                    log_line(f"YouTube подключён: {title}")
                except Exception as e:
                    YT.update(state="error", err=safe.redact(e) or "Вход не удался")
                    log_line("YouTube не подключён: " + safe.redact(e))
            threading.Thread(target=auth, daemon=True).start()
            return self.send_json({"ok": True})
        if self.path == "/api/tt/connect":
            cfg = load_settings()
            pid = publish.find_profile(cfg, body["profile"])["id"] if body.get("profile") else ""
            if not cfg.get("tt_key") or not cfg.get("tt_secret"):
                raise ValueError("Впиши Client key и Client secret приложения TikTok: «Все настройки» → «Публикация»")
            if TT["state"] == "waiting":
                raise RuntimeError("Вход в TikTok уже идёт: закончи его в браузере")
            TT.update(profile=pid, state="waiting", err="")

            def login():
                try:
                    who = tiktok.connect(cfg["tt_key"].strip(), cfg["tt_secret"].strip(), pid)
                    if pid:  # подключил аккаунт — автопилот сразу шлёт в него, отдельно включать не нужно
                        now = load_settings()
                        publish.find_profile(now, pid)["tt_auto"] = True
                        save_settings(now)
                    TT.update(state="ok")
                    log_line(f"TikTok подключён: {who}")
                except Exception as e:
                    TT.update(state="error", err=safe.redact(e) or "Вход не удался")
                    log_line("TikTok не подключён: " + safe.redact(e))
            threading.Thread(target=login, daemon=True).start()
            return self.send_json({"ok": True})
        if self.path == "/api/tt/disconnect":
            pid = publish.find_profile(load_settings(), body["profile"])["id"] if body.get("profile") else ""
            tiktok.disconnect(pid)
            TT.update(profile="", state="idle", err="")
            return self.send_json({"ok": True})
        if self.path == "/api/yt/stats":
            p = publish.find_profile(load_settings(), str(body.get("profile") or ""))
            days = int(body.get("days") or 0)
            if days not in (0, 7, 28, 90, 365):
                raise ValueError("Неверный период")
            key = (p["id"], days)
            hit = STATS.get(key)
            if hit and time.time() - hit[0] < 300 and not body.get("fresh"):
                return self.send_json(hit[1])
            try:
                res = publish.yt_stats(p["id"], days)
            except PermissionError as e:
                raise ValueError(str(e))
            except Exception as e:
                msg = str(e)
                if isinstance(e, (OSError, TimeoutError)) or re.search(r"(?i)10060|10061|timed out|handshake|unable to find the server", msg):
                    raise ValueError("Нет связи с YouTube: проверь VPN и нажми «Обновить»")
                if "accessNotConfigured" in msg or "has not been used" in msg:
                    msg = "В проекте Google Cloud не включён YouTube Analytics API"
                raise ValueError(safe.redact(msg)[:300])
            STATS[key] = (time.time(), res)
            return self.send_json(res)
        if self.path == "/api/yt/clipstats":
            pid = str(body.get("profile") or "")
            p = publish.find_profile(load_settings(), pid)
            days = int(body.get("days") or 0)
            if days not in (0, 7, 28, 90, 365):
                raise ValueError("Неверный период")
            root = OUT_DIR().resolve()
            with watcher.PLAN_LOCK:
                L = watcher.load().get("lib", {}).get(pid, [])
            rel = str(body.get("rel") or "")
            vid = next((c.get("yt") for c in L if Path(c["file"]).resolve().is_relative_to(root)
                        and Path(c["file"]).resolve().relative_to(root).as_posix() == rel), None)
            if not vid:
                raise ValueError("Этот клип не загружен на YouTube из программы")
            key = (p["id"], vid, days)
            hit = STATS.get(key)
            if hit and time.time() - hit[0] < 300 and not body.get("fresh"):
                return self.send_json(hit[1])
            try:
                res = publish.yt_clip_stats(p["id"], vid, days)
            except (PermissionError, LookupError) as e:
                raise ValueError(str(e))
            except Exception as e:
                raise ValueError(safe.redact(str(e))[:300])
            STATS[key] = (time.time(), res)
            return self.send_json(res)
        if self.path == "/api/yt/disconnect":
            publish.find_profile(load_settings(), body["profile"]) if body.get("profile") else None
            publish.yt_disconnect(body.get("profile", ""))
            YT.update(profile="", state="idle", channel="", err="")
            return self.send_json({"ok": True})
        if self.path == "/api/google/client":
            f = Path(str(body.get("path", "")).strip().strip('"'))
            try:
                d = json.loads(f.read_text("utf8"))
                c = d.get("installed") or d.get("web") or {}
                if not (c.get("client_id") and c.get("client_secret")):
                    raise ValueError
            except (OSError, ValueError):
                raise ValueError("Это не файл доступа Google. Нужен client_secret.json типа «Приложение для ПК»")
            safe.write_json(Path(publish.USER_CLIENT), d)
            return self.send_json({"ok": True})
        if self.path == "/api/publish":
            f = Path(body["file"]).resolve()
            known = {str(Path(c["file"]).resolve()) for c in job["clips"] if c.get("file")}
            if f.suffix.lower() != ".mp4" or str(f) not in known or not f.is_relative_to(OUT_DIR().resolve()):
                raise ValueError("Можно отправлять только клипы из текущей нарезки")
            vid = publish.publish_one(load_settings(), {"target": body["target"], "file": body["file"],
                                                         "caption": body.get("caption", ""), "profile": body.get("profile", "")})
            if vid and body.get("profile"):
                with watcher.PLAN_LOCK:
                    st = watcher.load()
                    watcher.lib_set_vid(st, body["profile"], str(f), vid) or watcher.lib_set_vid(st, body["profile"], body["file"], vid)
                    watcher.save(st)
            return self.send_json({"ok": True})
        if self.path == "/api/library":
            root = OUT_DIR().resolve()
            made = {str(Path(c["file"]).resolve()): c for c in watcher.load().get("made", []) if c.get("file")}
            # только готовые клипы: у временных файлов и звука стрима в имени есть точка, у недоделанных нет ни json, ни обложки
            files = [p for p in root.rglob("*.mp4") if p.is_file() and not any(x.startswith("_") for x in p.relative_to(root).parts)
                     and "." not in p.stem
                     and (str(p) in made or p.with_suffix(".klipper.json").is_file() or p.with_suffix(".jpg").is_file())]
            files.sort(key=lambda p: -p.stat().st_mtime)
            out = []
            for p in files[:200]:
                c, jpg = made.get(str(p), {}), p.with_suffix(".jpg")
                parts = p.relative_to(root).parts
                who = parts[0] if len(parts) > 1 else ""  # папка стримера
                if not who:
                    try:
                        who = json.loads(p.with_suffix(".klipper.json").read_text("utf8")).get("streamer") or ""
                    except (OSError, ValueError):
                        pass
                out.append({**clip_order(p, c), "who": who or "Без стримера", "edit": p.with_suffix(".klipper.json").is_file(), "file": str(p), "rel": p.relative_to(root).as_posix(), "title": c.get("title") or p.stem,
                            "scores": c.get("scores") or {},
                            "thumb": jpg.relative_to(root).as_posix() if jpg.is_file() else ""})
            return self.send_json({"clips": out})
        if self.path == "/api/linkclips":
            with watcher.PLAN_LOCK:
                L = watcher.load().get("lib", {}).get(str(body.get("profile") or ""), [])
            root = OUT_DIR().resolve()
            ok = [dict(c, rel=Path(c["file"]).resolve().relative_to(root).as_posix()) for c in L
                  if Path(c["file"]).is_file() and Path(c["file"]).resolve().is_relative_to(root)]
            return self.send_json({"clips": ok[::-1]})
        if self.path == "/api/records":
            p = publish.find_profile(load_settings(), str(body.get("profile") or ""))
            if not p.get("sources"):
                raise ValueError("У связки нет канала стримера")
            return self.send_json({"records": watcher.records(p["sources"][0])})
        if self.path == "/api/open":
            d = Path(load_settings().get("out_dir") or OUT)
            if body.get("profile"):  # папка конкретного стримера
                d = d / publish.with_ad(load_settings(), pid=str(body["profile"])).get("out_sub", "")
            if not d.is_dir():
                raise ValueError("Папка с клипами не найдена: клипов ещё не было")
            open_folder(d)
            return self.send_json({"ok": True})
        self.send_error(404)


def publish_tick():
    """Выкладывает то, чему пришло время, и удаляет давно вышедшее. Работает и без автопилота."""
    cfg = load_settings()
    watcher.Watcher(load_settings, run_blocking, log_line).publish_due(cfg)
    if not job["running"]:
        for f in watcher.cleanup(cfg, {OUT_DIR(), OUT}):
            log_line("Удалён клип по сроку: " + Path(f).name)


def scheduler(every=60):
    try:
        watcher.interrupted()
    except Exception as e:
        log_line("Расписание: " + safe.redact(e))
    while True:
        try:
            publish_tick()
        except Exception as e:
            log_line("Расписание: " + safe.redact(e))
        time.sleep(every)


def serve(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    if load_settings().get("autopilot") and not watch["w"]:
        set_watch(True)  # после перезапуска или автозапуска продолжаем следить
    threading.Thread(target=bg_check, daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/"

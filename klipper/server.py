"""Локальный сервер: интерфейс в браузере/окне + JSON-API. Только stdlib."""
import json
import re, mimetypes, os, subprocess, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import core, filler, publish, watcher

UI = Path(__file__).parent / "ui"
OUT = Path.home() / "Videos" / "Klipper" if sys.platform == "win32" else Path.home() / "Movies" / "Klipper"
SETTINGS = Path.home() / ".klipper_settings.json"

PRESETS = Path.home() / ".klipper_presets.json"
OUT_DIR = lambda: Path(load_settings().get("out_dir") or OUT)
watch = {"w": None}
HISTORY = Path.home() / ".klipper_history.json"
LOG = Path.home() / ".klipper_log.txt"
PREVIEW_LOCK = threading.Lock()
queue = []  # [{"source","settings"}] очередь на нарезку, идёт по одному


def hist_add(rec):
    try:
        h = json.loads(HISTORY.read_text("utf8"))
    except Exception:
        h = []
    HISTORY.write_text(json.dumps(([rec] + h)[:100], ensure_ascii=False), "utf8")


def log_line(s):
    job["log"].append(s)
    with open(LOG, "a", encoding="utf8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + s + "\n")

job = {"running": False, "log": [], "progress": 0.0, "clips": [], "error": None}
cancel = threading.Event()
lock = threading.Lock()


def load_settings():
    try:
        return {**core.DEFAULTS, **json.loads(SETTINGS.read_text("utf8"))}
    except Exception:
        return dict(core.DEFAULTS)


def start_job(body):
    with lock:
        if job["running"]:
            return {"error": "Уже идёт нарезка"}
        cfg = {**load_settings(), **body.get("settings", {})}
        SETTINGS.write_text(json.dumps(cfg, ensure_ascii=False), "utf8")
        job.update(running=True, log=[], progress=0.0, clips=[], error=None)
        cancel.clear()

    def work():
        try:
            out = Path(cfg.get("out_dir") or OUT)
            job["clips"] = core.run(body["source"].strip().strip('"'), str(out), cfg,
                                    log_line, lambda f: job.update(progress=f), cancel)
            job["progress"] = 1.0
            hist_add({"when": time.strftime("%Y-%m-%d %H:%M"), "source": body["source"], "clips": len(job["clips"]),
                      "error": None})
        except InterruptedError:
            log_line("Остановлено")
        except Exception as e:
            job["error"] = str(e)
            log_line("Ошибка: " + str(e))
            hist_add({"when": time.strftime("%Y-%m-%d %H:%M"), "source": body["source"], "clips": 0, "error": str(e)})
        finally:
            job["running"] = False
            if queue and not cancel.is_set():  # следующая в очереди
                nxt = queue.pop(0)
                start_job(nxt)

    threading.Thread(target=work, daemon=True).start()
    return {"ok": True}


def run_blocking(url, cfg):
    """Для автонарезки: ждёт, пока освободится обработка, и режет запись."""
    while True:
        with lock:
            if not job["running"]:
                job.update(running=True, log=[], progress=0.0, clips=[], error=None)
                break
        time.sleep(5)
    cancel.clear()
    try:
        job["clips"] = core.run(url, str(OUT_DIR()), cfg, log_line,
                                lambda f: job.update(progress=f), cancel)
        return job["clips"]
    except Exception as e:
        job["error"] = str(e)
        return []
    finally:
        job["running"] = False


def set_watch(on):
    w = watch["w"]
    if w:
        w.stop.set()
        watch["w"] = None
    if on:
        watch["w"] = watcher.Watcher(load_settings, run_blocking, log_line)
        watch["w"].start()


def presets():
    try:
        return json.loads(PRESETS.read_text("utf8"))
    except Exception:
        return {}


# ключи, которые входят в пресет оформления (не токены и не каналы)
LOOK = ["layout", "facecam", "subtitles", "sub_font", "sub_size", "top_text", "mask_profanity", "filler_video",
        "font_dir", "crf", "whisper_model"]


def set_autostart(on):
    """Запуск вместе с системой. Windows — ключ Run в реестре, macOS — LaunchAgent."""
    main = str(Path(__file__).resolve().parent.parent / "main.py")
    if sys.platform == "win32":
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
        if on:
            py = Path(sys.executable).with_name("pythonw.exe")
            winreg.SetValueEx(k, "Klipper", 0, winreg.REG_SZ, f'"{py if py.exists() else sys.executable}" "{main}"')
        else:
            try:
                winreg.DeleteValue(k, "Klipper")
            except FileNotFoundError:
                pass
    elif sys.platform == "darwin":
        pl = Path.home() / "Library/LaunchAgents/local.klipper.plist"
        if on:
            pl.write_text(f'<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>Label</key><string>local.klipper</string>'
                          f'<key>ProgramArguments</key><array><string>{sys.executable}</string><string>{main}</string></array>'
                          f'<key>RunAtLoad</key><true/></dict></plist>')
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
    r = requests.get(f"{api}/repos/{repo}/releases/latest", timeout=15, headers={"Accept": "application/vnd.github+json"})
    if r.status_code == 404:
        raise ValueError("У репозитория нет релизов (или он закрыт)")
    r.raise_for_status()
    j = r.json()
    key = lambda v: [int(x) for x in re.findall(r"\d+", v)]
    return {"current": VERSION, "latest": j["tag_name"], "new": key(j["tag_name"]) > key(VERSION), "url": j["html_url"],
            "assets": [(a["name"], a["browser_download_url"]) for a in j.get("assets", [])]}


UPD = {"info": None, "state": "idle", "pct": 0, "err": ""}  # состояние обновления для интерфейса


def bg_check():
    try:
        UPD["info"] = check_update(load_settings().get("update_repo", ""))
    except Exception:
        pass  # нет интернета или репозитория: молчим, это не ошибка программы


def install_update():
    """Скачивает установщик последней версии и запускает его. Windows — Klipper-Setup.exe, Mac — Klipper.dmg."""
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
    path = os.path.join(tempfile.mkdtemp(), want)
    UPD.update(state="download", pct=0, err="")
    try:
        with requests.get(url, stream=True, timeout=30) as r:
            r.raise_for_status()
            total, got = int(r.headers.get("Content-Length", 0)) or 1, 0
            with open(path, "wb") as f:
                for ch in r.iter_content(1 << 20):
                    f.write(ch)
                    got += len(ch)
                    UPD["pct"] = int(got * 100 / total)
        UPD["state"] = "ready"
        if sys.platform == "win32":
            os.startfile(path)  # установщик сам заменит файлы; программе нужно закрыться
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
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        if LOG.exists():
            z.write(LOG, "log.txt")
        if HISTORY.exists():
            z.write(HISTORY, "history.json")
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
        size = p.stat().st_size
        a, b = 0, size - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            s, _, e = rng[6:].partition("-")
            a = int(s or 0)
            b = int(e) if e else size - 1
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

    def bad_host(self):
        # защита от чужих сайтов (DNS rebinding): принимаем только свой адрес
        if self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
            self.send_error(403)
            return True

    def do_GET(self):
        if self.bad_host():
            return
        path = self.path.split("?")[0]
        if path == "/":
            return self.send_file(UI / "index.html")
        if path == "/api/state":
            return self.send_json({**job, "settings": load_settings(), "out_dir": str(OUT),
                                   "watching": bool(watch["w"]), "presets": presets(),
                                   "plan": watcher.load().get("plan", []), "styles": filler.STYLES,
                                   "queue": len(queue), "update": UPD, "history": json.loads(HISTORY.read_text("utf8"))
                                   if HISTORY.exists() else []})
        if path == "/api/frame":
            q = dict(x.split("=", 1) for x in self.path.split("?", 1)[1].split("&"))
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
            return self.send_file(Path.home() / ".klipper_preview.jpg")
        if path.startswith("/test/"):
            return self.send_file(Path.home() / ".klipper_test.mp4")
        if path.startswith("/clip/"):
            name = os.path.basename(path[6:])
            p = Path(load_settings().get("out_dir") or OUT) / name
            if p.is_file():
                return self.send_file(p)
        self.send_error(404)

    def do_POST(self):
        if self.bad_host() or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.send_error(403)  # чужая страница не может отправить JSON-запрос без разрешения (CORS)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/start":
            return self.send_json(start_job(body))
        if self.path == "/api/cancel":
            cancel.set()
            return self.send_json({"ok": True})
        try:
            return self.post_api(body)
        except Exception as e:
            return self.send_json({"error": str(e)})

    def post_api(self, body):
        if self.path == "/api/watch":
            cfg = {**load_settings(), **body.get("settings", {})}
            SETTINGS.write_text(json.dumps(cfg, ensure_ascii=False), "utf8")
            set_watch(bool(body.get("on")))
            return self.send_json({"ok": True})
        if self.path == "/api/queue":
            queue.append({"source": body["source"], "settings": body.get("settings", {})})
            return self.send_json({"ok": True, "queued": len(queue)})
        if self.path == "/api/queue/clear":
            queue.clear()
            return self.send_json({"ok": True})
        if self.path == "/api/history/clear":
            HISTORY.write_text("[]")
            return self.send_json({"ok": True})
        if self.path == "/api/update/install":
            threading.Thread(target=install_update, daemon=True).start()
            return self.send_json({"ok": True})
        if self.path == "/api/update":
            UPD["info"] = check_update(body.get("repo", ""))
            return self.send_json(UPD["info"])
        if self.path == "/api/report":
            return self.send_json({"file": make_report()})
        if self.path == "/api/autostart":
            set_autostart(bool(body["on"]))
            return self.send_json({"ok": True})
        if self.path == "/api/preview":
            with PREVIEW_LOCK:  # один кадр за раз, чтобы не грузить компьютер
                core.preview(body.get("source", "").strip().strip('"'), {**load_settings(), **body.get("settings", {})},
                             str(Path.home() / ".klipper_preview.jpg"))
            return self.send_json({"file": "/preview/" + str(time.time())})
        if self.path == "/api/test_render":
            src = body["source"].strip().strip('"')
            if not os.path.isfile(src):
                raise ValueError("Для тест-рендера нужен видеофайл на диске")
            out = Path.home() / ".klipper_test.mp4"
            core.test_render(src, {**load_settings(), **body.get("settings", {})}, body.get("t", 5), str(out))
            return self.send_json({"file": "/test/" + str(int(time.time()))})
        if self.path.startswith("/api/plan/"):
            st = watcher.load()
            plan, i = st.get("plan", []), int(body.get("i", -1))
            op = self.path.rsplit("/", 1)[1]
            if op == "clear_done":
                st["plan"] = [p for p in plan if not p["done"]]
            elif 0 <= i < len(plan):
                if op == "remove":
                    plan.pop(i)
                elif op == "now":
                    plan[i].update(when=time.strftime("%Y-%m-%dT%H:%M:%S"), done=False, error=None)
                    watcher.Watcher(load_settings, run_blocking, log_line).publish_due(load_settings(), st)
                elif op in ("up", "down"):  # меняем местами времена соседних
                    j = i - 1 if op == "up" else i + 1
                    if 0 <= j < len(plan):
                        plan[i]["when"], plan[j]["when"] = plan[j]["when"], plan[i]["when"]
                        plan[i], plan[j] = plan[j], plan[i]
            watcher.save(st)
            return self.send_json({"ok": True})
        if self.path == "/api/preset":
            p = presets()
            p[body["name"]] = {k: body["settings"][k] for k in LOOK if k in body["settings"]}
            PRESETS.write_text(json.dumps(p, ensure_ascii=False), "utf8")
            return self.send_json({"ok": True})
        if self.path == "/api/preset/delete":
            p = presets()
            p.pop(body["name"], None)
            PRESETS.write_text(json.dumps(p, ensure_ascii=False), "utf8")
            return self.send_json({"ok": True})
        if self.path == "/api/filler":
            out = Path.home() / ".klipper_fillers"
            out.mkdir(exist_ok=True)
            f = filler.generate(body["style"], str(out / f"{body['style']}_{int(time.time())}.mp4"),
                                int(body.get("seconds", 45)))
            return self.send_json({"file": f})
        if self.path == "/api/tg/connect":
            return self.send_json({"chat": publish.tg_connect(body["token"])})
        if self.path == "/api/publish":
            if not Path(body["file"]).resolve().is_relative_to(OUT_DIR().resolve()):
                raise ValueError("Можно отправлять только клипы из папки с клипами")
            publish.publish_one(load_settings(), {"target": body["target"], "file": body["file"],
                                                   "caption": body.get("caption", "")})
            return self.send_json({"ok": True})
        if self.path == "/api/open":
            open_folder(Path(load_settings().get("out_dir") or OUT))
            return self.send_json({"ok": True})
        self.send_error(404)


def serve(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=bg_check, daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/"

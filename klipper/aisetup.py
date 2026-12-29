"""Установка локальной Ollama и модели. Только стандартная библиотека: этим пользуются и установщик, и программа."""
import json, os, shutil, subprocess, sys, tempfile, threading, urllib.request, zipfile
from functools import lru_cache
from urllib.parse import urlparse

BASE = "http://127.0.0.1:11434"
MODEL = "qwen2.5:3b"
STRONG = "qwen2.5:7b"  # для видеокарт NVIDIA от 8 ГБ
VISION = "qwen2.5vl:3b"  # видит картинку; тоже только для таких карт, на слабых это минуты на кадр
SRC = {"win32": ("https://github.com/ollama/ollama/releases/latest/download/OllamaSetup.exe", "OllamaSetup.exe"),
       "darwin": ("https://github.com/ollama/ollama/releases/latest/download/Ollama-darwin.zip", "Ollama-darwin.zip")}
HOSTS = ("github.com", "githubusercontent.com")


@lru_cache(maxsize=1)
def best_model():
    """Модель по железу этого компьютера. Не NVIDIA или не узнали объём памяти: обычная."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return STRONG if max(int(x) for x in out.split()) >= 7500 else MODEL
    except Exception:
        return MODEL


_pulling = threading.Lock()


def pull_later(model):
    """Качает модель в фоне, не больше одной загрузки сразу."""
    def work():
        if _pulling.acquire(blocking=False):
            try:
                pull(model, lambda f, t: None)
            except Exception:
                pass
            finally:
                _pulling.release()
    threading.Thread(target=work, daemon=True).start()


def _host_ok(h):
    return any(h == d or h.endswith("." + d) for d in HOSTS)


_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # локальный адрес мимо системного прокси


def _get(path, timeout=3):
    with _LOCAL.open(BASE + path, timeout=timeout) as r:
        return json.load(r)


def ready():
    try:
        _get("/api/tags")
        return True
    except Exception:
        return False


def has_model(model=MODEL):
    try:
        want = model if ":" in model else model + ":latest"
        return any(m.get("name") in (model, want) for m in _get("/api/tags").get("models", []))
    except Exception:
        return False


def find_exe():
    home = os.path.expanduser("~")
    for p in (shutil.which("ollama"), os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"),
              "/Applications/Ollama.app/Contents/Resources/ollama", home + "/Applications/Ollama.app/Contents/Resources/ollama"):
        if p and os.path.isfile(p):
            return p
    return None


def status(model=MODEL):
    """installed: программа Ollama есть; running: отвечает; model: модель скачана."""
    r = ready()
    return {"installed": bool(find_exe()) or r, "running": r, "model": r and has_model(model)}


def _download(url, dest, cb):
    u = urlparse(url)
    if u.scheme != "https" or not _host_ok(u.hostname or ""):
        raise RuntimeError("Скачивание только с github.com")
    from . import fastget

    def prog(got, total):
        cb(got / total if total else 0, f"Скачиваю Ollama: {got >> 20} из {total >> 20} МБ" if total else f"Скачиваю Ollama: {got >> 20} МБ")
    fastget.download(url, dest, prog, check=lambda x: urlparse(x).scheme == "https" and _host_ok(urlparse(x).hostname or ""))


def _verify_win(path):
    """Подпись Windows должна быть действительной и от Ollama; иначе файл не запускаем."""
    ps = f"$s=Get-AuthenticodeSignature -LiteralPath '{str(path).replace(chr(39), chr(39) * 2)}'; if($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match 'Ollama'){{'OK'}}"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=120,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    if "OK" not in out:
        raise RuntimeError("У скачанного установщика Ollama нет действительной подписи Ollama, установка отменена")


def install_ollama(cb):
    if find_exe():
        return
    if sys.platform not in SRC:
        raise RuntimeError("Автоустановка Ollama есть только для Windows и Mac: поставь её с ollama.com")
    url, name = SRC[sys.platform]
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, name)
        _download(url, path, lambda f, t: cb(f * 0.8, t))
        cb(0.82, "Устанавливаю Ollama…")
        if sys.platform == "win32":
            _verify_win(path)
            subprocess.run([path, "/SILENT", "/NORESTART"], timeout=1800, check=True)
        else:
            dst = os.path.expanduser("~/Applications")
            os.makedirs(dst, exist_ok=True)
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():  # без выхода за папку
                    if os.path.isabs(n) or ".." in n.split("/"):
                        raise RuntimeError("Архив Ollama повреждён")
            subprocess.run(["ditto", "-xk", path, dst], check=True)  # сохраняет ссылки и права, как Finder
            for exe in ("Ollama.app/Contents/Resources/ollama",):
                p = os.path.join(dst, exe)
                if os.path.exists(p):
                    os.chmod(p, 0o755)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not find_exe():
        raise RuntimeError("Ollama не нашлась после установки")


def start_server():
    if ready():
        return
    exe = find_exe()
    if not exe:
        raise RuntimeError("Ollama не установлена")
    kw = {"creationflags": 0x08000000 | 0x00000008} if sys.platform == "win32" else {"start_new_session": True}
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, **kw)
    import time
    for _ in range(60):
        if ready():
            return
        time.sleep(1)
    raise RuntimeError("Ollama не запустилась")


def pull(model, cb):
    req = urllib.request.Request(BASE + "/api/pull", data=json.dumps({"name": model}).encode(),
                                 headers={"Content-Type": "application/json"})
    layers, best = {}, 0.0  # модель качается слоями: считаем все вместе, а не каждый с нуля
    with _LOCAL.open(req, timeout=600) as r:
        for line in r:
            d = json.loads(line)
            if d.get("error"):
                raise RuntimeError("Модель не скачалась: " + str(d["error"]))
            if d.get("total"):
                layers[d.get("digest", "")] = (d.get("completed") or 0, d["total"])
            c, t = (sum(x) for x in zip(*layers.values())) if layers else (0, 0)
            best = max(best, c / t if t else 0)
            cb(best, f"Скачиваю ИИ-модель: {c >> 20} из {t >> 20} МБ" if d.get("total") else str(d.get("status", "")))


def install_all(cb, model=MODEL):
    """cb(доля 0..1, текст). Ошибка: RuntimeError с русским текстом."""
    install_ollama(lambda f, t: cb(f * 0.5, t))
    cb(0.5, "Запускаю Ollama…")
    start_server()
    if not has_model(model):
        pull(model, lambda f, t: cb(0.5 + f * 0.5, t))
    cb(1.0, "ИИ готов")

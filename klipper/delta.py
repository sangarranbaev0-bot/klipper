"""Обновление по файлам (Windows): качаем из архива релиза только то, что изменилось, а не весь установщик.
manifest.json: {путь: [sha256, размер]} для каждого файла программы."""
import hashlib
import io
import json
import os
import shutil
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import fastget


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def write_manifest(root, dest):
    """Вызывается при сборке релиза."""
    root = Path(root)
    man = {p.relative_to(root).as_posix(): [sha256(p), p.stat().st_size] for p in sorted(root.rglob("*")) if p.is_file()}
    Path(dest).write_text(json.dumps(man), "utf8")


def reuse_library(path, prev_zip_url):
    """При сборке релиза. base_library.zip держит открытым запущенная программа, заменить его нельзя.
    PyInstaller каждый раз кладёт в него то же самое в другом порядке: тогда берём файл из прошлого релиза."""
    name = "_internal/base_library.zip"
    entries = lambda z: {i.filename: i.CRC for i in z.infolist()}
    with zipfile.ZipFile(io.BufferedReader(Remote(prev_zip_url), 4 << 20)) as z:
        prev = z.read(name)
    with zipfile.ZipFile(io.BytesIO(prev)) as old, zipfile.ZipFile(path) as new:
        same = entries(old) == entries(new)
    if same:
        Path(path).write_bytes(prev)
    return same


class Remote(io.RawIOBase):
    """Файл на сервере, который читается кусками (Range), чтобы zipfile брал из архива только нужное."""

    def __init__(self, url, check=None):
        self.url, self.check, self.pos = url, check, 0
        self._resolve()

    def _resolve(self):
        with fastget._open(self.url, {"Range": "bytes=0-0"}, self.check) as r:
            if r.status != 206:
                raise RuntimeError("Сервер не отдаёт файл по частям")
            self.final, self.size = r.geturl(), int(r.headers["Content-Range"].split("/")[-1])

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off + (0, self.pos, self.size)[whence]
        return self.pos

    def read_range(self, a, b):
        """Байты [a, b) файла."""
        for attempt in range(5):
            try:
                with fastget._open(self.final, {"Range": f"bytes={a}-{b - 1}"}, self.check) as r:
                    data = r.read()
                if r.status != 206 or len(data) != b - a:
                    raise RuntimeError("Загрузка оборвалась")
                return data
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(1)
                try:
                    self._resolve()  # временная ссылка GitHub могла истечь
                except Exception:
                    pass

    def readinto(self, b):
        n = min(len(b), self.size - self.pos)
        if n <= 0:
            return 0
        b[:n] = self.read_range(self.pos, self.pos + n)
        self.pos += n
        return n


def entry(remote, info, got, step=2 << 20):
    """Один файл из архива: берём ровно его байты, большие — в несколько потоков."""
    a = info.header_offset  # локальный заголовок: 30 байт + имя + доп. поле, потом сжатые данные
    b = min(remote.size, a + 30 + len(info.filename.encode()) + 1024 + info.compress_size)
    parts = []
    with ThreadPoolExecutor(6) as pool:
        for ch in pool.map(lambda p: remote.read_range(p, min(b, p + step)), range(a, b, step)):
            parts.append(ch)
            got(len(ch))
    raw = b"".join(parts)  # shortcut: файл целиком в памяти, при файлах в гигабайты писать на диск
    start = 30 + int.from_bytes(raw[26:28], "little") + int.from_bytes(raw[28:30], "little")
    data = raw[start:start + info.compress_size]
    return zlib.decompress(data, -15) if info.compress_type == zipfile.ZIP_DEFLATED else data


def move(a, b):
    """Переименование с ожиданием: антивирус или сама программа могут ненадолго занять файл."""
    for attempt in range(20):
        try:
            return os.replace(a, b)
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.5)


def apply(manifest, zip_url, app, cb, check=None, ready=lambda: True, checked=lambda i, n: None, log=lambda s: None):
    """Приводит папку программы к манифесту. Либо меняются все файлы, либо ни один.
    ready() спрашивается перед заменой: пока качали, могла начаться нарезка."""
    app = Path(app).resolve()
    for name in manifest:
        if app not in (app / name).resolve().parents:
            raise ValueError("Неверный путь в списке файлов")
    t0 = time.time()
    try:  # что проверено в прошлый раз: [сумма, размер, время изменения]; такие файлы не перечитываем
        seen = json.loads((app / ".manifest.json").read_text("utf8"))
    except (OSError, ValueError):
        seen = {}

    def differs(n):
        h, size = manifest[n]
        try:
            st = (app / n).stat()
            if st.st_size != size:
                return True
            if seen.get(n) == [h, size, st.st_mtime_ns]:
                return False
            return sha256(app / n) != h
        except OSError:
            return True
    changed = []
    with ThreadPoolExecutor(4) as pool:
        for i, (n, diff) in enumerate(zip(manifest, pool.map(differs, manifest)), 1):
            checked(i, len(manifest))
            if diff:
                changed.append(n)
    t1 = time.time()
    changed.sort(key=lambda n: n == "Klipper.exe")  # exe последним: это признак законченного обновления
    stage = app / ".upd"
    shutil.rmtree(stage, ignore_errors=True)
    if changed:
        remote = Remote(zip_url, check)
        with zipfile.ZipFile(io.BufferedReader(remote, 1 << 16)) as z:
            infos = [z.getinfo(n) for n in changed]
        total = sum(i.compress_size for i in infos) or 1
        done = [0]

        def got(k):
            done[0] += k
            cb(min(done[0], total), total)
        for n, info in zip(changed, infos):
            body = entry(remote, info, got)
            if hashlib.sha256(body).hexdigest() != manifest[n][0]:
                raise ValueError("Контрольная сумма не совпала: " + n)
            (stage / n).parent.mkdir(parents=True, exist_ok=True)
            (stage / n).write_bytes(body)
        log(f"обновление по файлам: проверка {t1 - t0:.0f} с, загрузка {time.time() - t1:.0f} с, {total >> 20} МБ")
    if not ready():
        raise RuntimeError("Идёт нарезка: дождись конца и повтори")
    # библиотеки, которых в новой версии нет; вне _internal ничего чужого не трогаем
    keep = {n.lower() for n in manifest}
    stale = [p.relative_to(app).as_posix() for p in (app / "_internal").rglob("*")
             if p.is_file() and not p.name.endswith(".old") and p.relative_to(app).as_posix().lower() not in keep]
    undo = []
    try:
        for n in stale + changed:
            dst = app / n
            if dst.exists():
                old = dst.with_name(dst.name + ".old")  # Windows даёт переименовать и запущенный exe, и загруженную DLL
                move(dst, old)
                undo.append((old, dst))
            if n in changed:
                dst.parent.mkdir(parents=True, exist_ok=True)
                move(stage / n, dst)
                undo.append((dst, stage / n))
    except OSError:
        for now, was in reversed(undo):
            move(now, was)
        raise
    (app / ".manifest.json").write_text(json.dumps(
        {n: [h, size, (app / n).stat().st_mtime_ns] for n, (h, size) in manifest.items()}), "utf8")
    return len(changed)


def cleanup(app):
    """После перезапуска убираем старые файлы."""
    app = Path(app)
    shutil.rmtree(app / ".upd", ignore_errors=True)
    for p in [*app.glob("*.old"), *(app / "_internal").rglob("*.old")]:
        try:
            p.unlink()
        except OSError:
            pass  # ещё занят: уберём в следующий раз

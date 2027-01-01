"""Обновление по файлам (Windows): качаем из архива релиза только то, что изменилось, а не весь установщик.
manifest.json: {путь: [sha256, размер]} для каждого файла программы."""
import hashlib
import io
import json
import os
import shutil
import time
import zipfile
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

    def readinto(self, b):
        n = min(len(b), self.size - self.pos)
        if n <= 0:
            return 0
        for attempt in range(5):
            try:
                with fastget._open(self.final, {"Range": f"bytes={self.pos}-{self.pos + n - 1}"}, self.check) as r:
                    data = r.read()
                if r.status != 206 or len(data) != n:
                    raise RuntimeError("Загрузка оборвалась")
                b[:n] = data
                self.pos += n
                return n
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(1)
                try:
                    self._resolve()  # временная ссылка GitHub могла истечь
                except Exception:
                    pass


def move(a, b):
    """Переименование с ожиданием: антивирус или сама программа могут ненадолго занять файл."""
    for attempt in range(20):
        try:
            return os.replace(a, b)
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.5)


def apply(manifest, zip_url, app, cb, check=None, ready=lambda: True):
    """Приводит папку программы к манифесту. Либо меняются все файлы, либо ни один.
    ready() спрашивается перед заменой: пока качали, могла начаться нарезка."""
    app = Path(app).resolve()
    for name in manifest:
        if app not in (app / name).resolve().parents:
            raise ValueError("Неверный путь в списке файлов")
    changed = [n for n, (h, size) in manifest.items()
               if not ((app / n).is_file() and (app / n).stat().st_size == size and sha256(app / n) == h)]
    changed.sort(key=lambda n: n == "Klipper.exe")  # exe последним: это признак законченного обновления
    stage = app / ".upd"
    shutil.rmtree(stage, ignore_errors=True)
    if changed:
        with zipfile.ZipFile(io.BufferedReader(Remote(zip_url, check), 4 << 20)) as z:
            total = sum(z.getinfo(n).compress_size for n in changed) or 1
            got = 0
            for n in changed:
                info, h = z.getinfo(n), hashlib.sha256()
                part = info.compress_size / (info.file_size or 1)
                (stage / n).parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(stage / n, "wb") as out:
                    for ch in iter(lambda: src.read(1 << 20), b""):
                        out.write(ch)
                        h.update(ch)
                        got += len(ch) * part
                        cb(int(got), total)
                if h.hexdigest() != manifest[n][0]:
                    raise ValueError("Контрольная сумма не совпала: " + n)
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

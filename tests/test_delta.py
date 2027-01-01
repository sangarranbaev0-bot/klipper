import functools, http.server, threading, zipfile

import pytest

from klipper import delta


class Ranged(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        data = open(self.translate_path(self.path), "rb").read()
        a, b = self.headers["Range"].split("=")[1].split("-")
        part = data[int(a):int(b) + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {a}-{int(a) + len(part) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(part)))
        self.end_headers()
        self.wfile.write(part)

    def log_message(self, *a):
        pass


def tree(root, files):
    for n, body in files.items():
        (root / n).parent.mkdir(parents=True, exist_ok=True)
        (root / n).write_bytes(body)


def test_only_changed_files_and_rollback(tmp_path, monkeypatch):
    new = {"Klipper.exe": b"new exe", "_internal/same.dll": b"same" * 1000, "_internal/ui.html": b"new ui"}
    tree(tmp_path / "new", new)
    (tmp_path / "srv").mkdir()
    with zipfile.ZipFile(tmp_path / "srv" / "f.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for n in new:
            z.write(tmp_path / "new" / n, n)
    delta.write_manifest(tmp_path / "new", tmp_path / "m.json")
    man = __import__("json").loads((tmp_path / "m.json").read_text())
    old = {"Klipper.exe": b"old exe", "_internal/same.dll": b"same" * 1000, "_internal/gone.pyd": b"x", "uninstall.ps1": b"u"}
    app = tmp_path / "app"
    tree(app, old)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Ranged, directory=str(tmp_path / "srv")))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/f.zip"
    read = lambda: {p.relative_to(app).as_posix(): p.read_bytes() for p in app.rglob("*")
                    if p.is_file() and ".upd" not in p.parts and p.name != ".manifest.json"}

    real = delta.os.replace

    def broken(a, b):
        if str(b).endswith("Klipper.exe"):
            monkeypatch.setattr(delta.os, "replace", real)
            raise OSError("занят")
        real(a, b)
    monkeypatch.setattr(delta.os, "replace", broken)
    with pytest.raises(OSError):
        delta.apply(man, url, app, lambda g, t: None)
    assert read() == old  # замена сорвалась: старая версия осталась целой

    busy = [1]

    def once(a, b):
        if busy and busy.pop():
            raise PermissionError(13, "занят")  # антивирус отпустил файл со второй попытки
        real(a, b)
    monkeypatch.setattr(delta.os, "replace", once)
    assert delta.apply(man, url, app, lambda g, t: None) == 2  # same.dll не качался
    assert not busy
    delta.cleanup(app)
    assert read() == {**new, "uninstall.ps1": b"u"}
    hashed = []
    real_sha = delta.sha256
    monkeypatch.setattr(delta, "sha256", lambda p: hashed.append(p) or real_sha(p))
    assert delta.apply(man, url, app, lambda g, t: None) == 0 and not hashed  # проверенное не перечитываем
    (app / "Klipper.exe").write_bytes(b"bad exe")  # тот же размер, другое содержимое
    import os
    os.utime(app / "Klipper.exe", ns=(1, 1))
    assert delta.apply(man, url, app, lambda g, t: None) == 1
    assert (app / "Klipper.exe").read_bytes() == b"new exe"
    import zipfile as zf
    big = bytes(range(256)) * 4096
    with zf.ZipFile(tmp_path / "srv" / "big.zip", "w", zf.ZIP_STORED) as z:
        z.writestr("a", b"x")
        z.writestr("big", big)
    remote = delta.Remote(url.replace("f.zip", "big.zip"))
    with zf.ZipFile(tmp_path / "srv" / "big.zip") as z:
        seen = []
        assert delta.entry(remote, z.getinfo("big"), seen.append, step=100_000) == big and len(seen) > 5
    lib = lambda order: {n: b"pyc " + n.encode() for n in order}
    for name, order in (("prev", "ab"), ("next", "ba")):
        (tmp_path / name).mkdir()
        with zipfile.ZipFile(tmp_path / name / "base_library.zip", "w") as z:
            for n, body in lib(order).items():
                z.writestr(zipfile.ZipInfo(n), body)
    with zipfile.ZipFile(tmp_path / "srv" / "prev.zip", "w") as z:
        z.write(tmp_path / "prev" / "base_library.zip", "_internal/base_library.zip")
    nxt = tmp_path / "next" / "base_library.zip"
    assert nxt.read_bytes() != (tmp_path / "prev" / "base_library.zip").read_bytes()
    assert delta.reuse_library(nxt, url.replace("f.zip", "prev.zip"))
    assert nxt.read_bytes() == (tmp_path / "prev" / "base_library.zip").read_bytes()
    with pytest.raises(ValueError):
        delta.apply({"../evil": ["0", 1]}, url, app, lambda g, t: None)
    srv.shutdown()

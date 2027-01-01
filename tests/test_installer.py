import importlib.util, zipfile, pathlib, pytest

spec = importlib.util.spec_from_file_location("setup_app", pathlib.Path(__file__).parent.parent / "installer" / "setup_app.py")
setup_app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup_app)


def test_safe_extract_progress_and_traversal(tmp_path):
    z = tmp_path / "p.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("Klipper.exe", "x" * 100)
        f.writestr("_internal/a.txt", "y" * 300)
    seen = []
    setup_app.safe_extract(z, tmp_path / "out", seen.append)
    assert (tmp_path / "out/_internal/a.txt").read_text() == "y" * 300 and seen[-1] == 1.0
    bad = tmp_path / "b.zip"
    with zipfile.ZipFile(bad, "w") as f:
        f.writestr("../evil.txt", "z")
    with pytest.raises(RuntimeError):
        setup_app.safe_extract(bad, tmp_path / "out2", lambda f: None)
    assert not (tmp_path / "evil.txt").exists()


def test_act_idle_and_label():
    import sys, time
    sys.path.insert(0, "installer")
    import setup_app as sa
    a = sa.Act()
    a.set("Записываю: a.dll", 5 << 20, 10 << 20)
    d = a.snap()
    assert d["mb"] == 5 and d["tot"] == 10 and d["idle"] == 0 and "a.dll" in d["label"]
    a.t -= 20  # движения не было 20 с
    assert a.snap()["idle"] >= 20


def test_api_exposes_only_methods():
    # pywebview обходит все публичные атрибуты Api, в том числе окно: из-за этого мост зависал и установка не стартовала
    import sys
    sys.path.insert(0, "installer")
    import setup_app as sa
    a = sa.Api()
    bad = [n for n in dir(a) if not n.startswith("_") and not callable(getattr(a, n))]
    assert bad == [], bad


def test_ai_percent_never_overflows():
    import sys
    sys.path.insert(0, "installer")
    import setup_app as sa
    assert sa.ai_pct(0, 0.22) == 22 and sa.ai_pct(1, 0.22) == 99 and sa.ai_pct(0.5, 0.22) == 60


def test_pull_percent_over_layers_only_grows(monkeypatch):
    import io, json
    from klipper import aisetup
    lines = [{"digest": "a", "total": 2000 << 20, "completed": 1000 << 20}, {"digest": "a", "total": 2000 << 20, "completed": 2000 << 20},
             {"digest": "b", "total": 1 << 20, "completed": 0}, {"status": "verifying sha256 digest"}]
    monkeypatch.setattr(aisetup._LOCAL, "open", lambda *a, **k: io.BytesIO(b"".join(json.dumps(x).encode() + b"\n" for x in lines)))
    seen = []
    aisetup.pull("m", lambda f, t: seen.append(f))
    assert seen == sorted(seen) and seen[0] == 0.5 and seen[-1] == 1.0


def test_exe_is_extracted_last(tmp_path):
    z = tmp_path / "p.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("Klipper.exe", "x")
        f.writestr("_internal/a.dll", "y")
    out, order = tmp_path / "out", []
    setup_app.safe_extract(z, out, lambda f: order.append((out / "Klipper.exe").exists()))
    assert order == [False, True]


def test_update_stops_everything_from_app_folder():
    c = setup_app.stop_cmd(pathlib.PureWindowsPath(r"C:\Users\O'Neil\Klipper"))
    assert r"StartsWith('C:\Users\O''Neil\Klipper\'" in c and "Stop-Process" in c


def test_failed_update_still_counts_as_update(tmp_path):
    assert not setup_app.installed(tmp_path)
    (tmp_path / "uninstall.ps1").write_text("x")  # Klipper.exe уже удалён сорвавшимся обновлением
    assert setup_app.installed(tmp_path)


def test_move_guards_and_script(tmp_path):
    from klipper import move
    old = tmp_path / "Programs" / "Klipper"
    old.mkdir(parents=True)
    with pytest.raises(ValueError):  # не наша установка: удалять такую папку нельзя
        move.destination(old, tmp_path)
    (old / "uninstall.ps1").write_text("x")
    disk = tmp_path / "D"
    disk.mkdir()
    assert move.destination(old, disk) == (disk / "Klipper").resolve()
    for bad in (old.parent, old, "", str(tmp_path / "нет")):
        with pytest.raises(ValueError):
            move.destination(old, bad)
    (disk / "Klipper").mkdir()
    (disk / "Klipper" / "чужое.txt").write_text("x")
    with pytest.raises(ValueError):
        move.destination(old, disk)
    ps = move.script("C:\\O'Neil\\Klipper", "D:\\Klipper", 7)
    assert "$old='C:\\O''Neil\\Klipper'" in ps and "-ge 8" in ps and ps.index("-ge 8") < ps.index("Remove-Item -LiteralPath $old")


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="разбор скрипта есть только в PowerShell")
def test_move_script_parses(tmp_path):
    import subprocess
    from klipper import move
    ps = tmp_path / "m.ps1"
    ps.write_text(move.script("C:\\O'Neil\\Klipper", "D:\\Klipper", 7), encoding="utf-8-sig")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", f"[void][scriptblock]::Create((Get-Content -Raw '{ps}'))"], capture_output=True)
    assert r.returncode == 0 and not r.stderr, r.stderr

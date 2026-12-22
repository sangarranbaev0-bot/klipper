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

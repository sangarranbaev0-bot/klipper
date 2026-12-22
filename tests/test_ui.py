import os, time, pytest
import numpy as np
from conftest import make_video
from test_core import burst_env
pw = pytest.importorskip("playwright.sync_api")
from klipper import server


def test_ui_modes_and_simple_run(tmp_path):
    src = make_video(tmp_path / "v.mp4", burst_env())
    srv, url = server.serve(0)
    errs = []
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(url)
        pg.wait_for_selector("#f_clips", state="attached")
        assert pg.evaluate("document.body.classList.contains('simple')")  # по умолчанию просто
        assert not pg.is_visible("#tabs") and pg.is_visible("#s_clips")
        pg.wait_for_selector("#quit", state="visible", timeout=5000)  # браузерный режим
        pg.click("#modes b[data-m=full]")
        assert pg.is_visible("#tabs") and not pg.is_visible("#s_clips")
        pg.reload(); pg.wait_for_selector("#f_clips", state="attached")
        assert pg.is_visible("#tabs")  # режим запомнился
        pg.click("#modes b[data-m=simple]")
        pg.fill("#source", src)
        pg.fill("#s_clips", "2")
        pg.uncheck("#s_subs")  # без сети модель Whisper не скачать
        pg.click("#go")
        pg.wait_for_selector("#clips video", state="attached", timeout=90000)
        assert pg.locator("#clips video").count() >= 1
        b.close()
    srv.shutdown()
    assert not errs, errs


def test_ui_profiles(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "SETTINGS", tmp_path / "settings.json")
    store = {}
    monkeypatch.setattr(server.safe, "secret_set", lambda k, v: store.__setitem__(k, v) or True)
    monkeypatch.setattr(server.safe, "secret_get", lambda k: store.get(k, ""))
    srv, url = server.serve(0)
    errs = []
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(url)
        pg.wait_for_selector("#f_clips", state="attached")
        assert not pg.is_visible("#prof")  # профилей нет: выбора канала у клипов нет
        pg.click("#modes b[data-m=full]")
        pg.click("#tabs b[data-k=Публикация]")
        pg.click("#pradd")
        pg.fill("#pf_name", "Стример А")
        pg.fill("#pf_sources", "twitch.tv/alpha\nkick.com/alpha")
        pg.fill("#pf_tg_token", "123:SECRETTOKEN")
        pg.fill("#pf_publish_times", "12:00, 18:00")
        pg.click("#pradd")
        pg.fill("#pf_name", "Стример Б")
        assert pg.locator("#prsel option").count() == 2
        assert pg.is_visible("#prof") or pg.evaluate("document.getElementById('profw').style.display") == "block"
        pg.evaluate("fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json','X-Klipper-Token':TOKEN},body:JSON.stringify({settings:read()})})")
        time.sleep(0.5)
        b.close()
    srv.shutdown()
    cfg = server.load_settings()
    a, bb = cfg["profiles"]
    assert a["name"] == "Стример А" and a["sources"] == ["twitch.tv/alpha", "kick.com/alpha"]
    assert a["publish_times"] == ["12:00", "18:00"] and a["tg_token"] == "123:SECRETTOKEN"
    assert "SECRETTOKEN" not in server.SETTINGS.read_text("utf8") and bb["name"] == "Стример Б"
    assert not errs, errs

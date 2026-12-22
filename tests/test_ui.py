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

"""Интерфейс на реальном сервере: структура (3 вкладки + настройки), ручная нарезка тестового видео, поля настроек."""
import os, time, pytest
from conftest import make_video
from test_core import burst_env
pw = pytest.importorskip("playwright.sync_api")
from klipper import server


def start(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "SETTINGS", tmp_path / "settings.json")
    store = {}
    monkeypatch.setattr(server.safe, "secret_set", lambda k, v: store.__setitem__(k, v) or True)
    monkeypatch.setattr(server.safe, "secret_get", lambda k: store.get(k, ""))
    return server.serve(0)


def test_structure_and_manual_run(tmp_path, monkeypatch):
    src = make_video(tmp_path / "v.mp4", burst_env())
    srv, url = start(tmp_path, monkeypatch)
    errs = []
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(url)
        pg.wait_for_selector("#f_clips", state="attached")
        # верхняя панель: 3 вкладки, шестерёнка; старых переключателей нет
        assert pg.locator("#nav b").all_inner_texts() == ["Нарезка", "Клипы", "Редактор", "Расписание", "Автопилот", "Помощь"]
        assert pg.is_visible("#gear") and pg.locator("#modes, #tabs, #onb").count() == 0
        assert pg.evaluate("document.querySelector('#nav b.on').dataset.v") == "auto"
        assert pg.is_visible("#wiz") and pg.is_visible("#wz_src") and not pg.is_visible("#source")
        assert pg.is_visible("#wz_yt") and pg.is_visible("#wz_go")
        # ручная нарезка
        pg.click("#nav b[data-v=manual]")
        assert pg.is_visible("#source") and pg.is_visible("[data-k=clips].q") and pg.is_visible("#go")
        pg.fill("#source", src)
        pg.fill("#lp [data-k=clips]", "2")
        pg.uncheck("#lp [data-k=subtitles]")  # без сети модель Whisper не скачать
        pg.click("#go")
        pg.click("#adok")  # окно «когда показать рекламу»
        pg.wait_for_selector("#clips video", state="attached", timeout=90000)
        assert pg.locator("#clips video").count() >= 1
        pg.wait_for_selector("#moms button", timeout=8000)  # моменты остаются на столе вместе с дорожкой
        assert pg.locator("#tlm button").count() >= 1 and pg.is_visible("#stv")
        assert "Готово" in pg.inner_text("#status") or pg.locator(".clip").count() >= 1
        b.close()
    srv.shutdown()
    assert not errs, errs


def test_settings_dialog_keeps_all_fields(tmp_path, monkeypatch):
    srv, url = start(tmp_path, monkeypatch)
    errs = []
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(url)
        pg.wait_for_selector("#f_clips", state="attached")
        ids = pg.evaluate("Object.keys(TABS).flatMap(k=>TABS[k]).filter(f=>f!='+').map(f=>f[0])")
        assert len(ids) > 70
        for f in ids:  # закрытое окно: все поля в DOM
            assert pg.locator("#f_" + f).count() == 1, f
        assert not pg.is_visible("#f_clips")
        sent = pg.evaluate("Object.keys(read())")
        assert all(f in sent for f in ids)
        pg.click("#gear")
        assert pg.is_visible("#set") and pg.is_visible("#f_clips")
        assert pg.locator("#snav b").all_inner_texts() == ["Поиск и нарезка", "Оформление", "Уникализация", "Звук", "Публикация (общие)", "Общее"]
        assert not pg.is_visible("#f_min_gap")  # второстепенное спрятано в «Дополнительно»
        pg.click(".tab.on summary")
        assert pg.is_visible("#f_min_gap")
        pg.fill("#f_clips", "7")
        pg.click("#snav b[data-k=Сервис]")
        assert not pg.is_visible("#mdl")  # «Скачать модель» лежит в «Дополнительно»
        pg.click(".tab.on summary")
        assert pg.is_visible("#mdl")
        pg.click("#setx")
        pg.wait_for_function("!document.getElementById('set').open")
        time.sleep(0.6)
        assert server.load_settings()["clips"] == 7  # закрытие окна сохраняет
        b.close()
    srv.shutdown()
    assert not errs, errs


def test_token_only_in_meta(tmp_path, monkeypatch):
    srv, url = start(tmp_path, monkeypatch)
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.goto(url)
        pg.wait_for_selector("#f_clips", state="attached")
        html = pg.request.get(url).text()
        assert "__TOKEN__" not in html and server.TOKEN in html
        assert html.count(server.TOKEN) == 1  # только в мете
        assert pg.evaluate("TOKEN") == server.TOKEN
        b.close()
    srv.shutdown()


def test_ui_ids_are_unique():
    import collections
    import re
    html = open(os.path.join(os.path.dirname(__file__), "..", "klipper", "ui", "index.html"), encoding="utf8").read()
    ids = collections.Counter(re.findall(r'\sid="([A-Za-z_][\w-]*)"', html))
    assert [k for k, v in ids.items() if v > 1] == []

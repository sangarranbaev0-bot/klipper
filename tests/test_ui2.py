"""Интерфейс: дизайн, палитра, подсказки, карточки клипов, редактор. Серверные эндпоинты нарезки подменены page.route."""
import json, time, pytest
pw = pytest.importorskip("playwright.sync_api")
from klipper import server

CLIPS = [
    {"file": "/out/a.mp4", "start": 10, "end": 40, "rating": 6, "label": "Смешно", "title": "Средний <b>момент</b>", "description": "d", "tags": ["a", "b"], "thumb": ""},
    {"file": "/out/b.mp4", "start": 100, "end": 130, "rating": 9, "label": "Огонь", "title": "Лучший", "description": "", "tags": [], "thumb": "/out/b.jpg"},
    {"file": "/out/c.mp4", "start": 5, "end": 25, "rating": 3, "label": "", "title": "", "description": "", "tags": [], "thumb": ""},
]


@pytest.fixture
def ui(monkeypatch):
    """Реальный сервер + страница; первый запуск пропущен (флаг в localStorage), если не сказано иное."""
    monkeypatch.setattr(server, "SETTINGS", server.SETTINGS.parent / "ui2_settings.json")
    srv, url = server.serve(0)
    errs = []
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.add_init_script("if(!sessionStorage.getItem('t')){sessionStorage.setItem('t','1');localStorage.setItem('klipper-onb','1')}")
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))
        yield pg, url, errs
        b.close()
    srv.shutdown()
    assert not errs, errs


def open_page(pg, url):
    pg.goto(url)
    pg.wait_for_selector("#f_clips", state="attached")


def test_style_cards_and_toast(ui):
    pg, url, errs = ui
    open_page(pg, url)
    pg.click("#modes b[data-m=full]")
    pg.click("#tabs b[data-k=Оформление]")
    assert pg.locator(".scard").count() == 6
    assert pg.locator("#f_sub_style option").count() == 6
    pg.click(".scard[data-s=neon]")
    assert pg.input_value("#f_sub_style") == "neon" and pg.input_value("#s_style") == "neon"
    assert "on" in pg.get_attribute(".scard[data-s=neon]", "class")
    pg.evaluate("toast('Готово','ok');toast('Плохо','err')")
    assert pg.locator(".toast.err[role=status]").is_visible()
    pg.wait_for_selector(".toast", state="detached", timeout=4500)
    # простой режим: переключатель «Умный монтаж» ставит поля
    pg.click("#modes b[data-m=simple]")
    pg.check("#s_smart")
    assert pg.evaluate("$('f_fx_autozoom').checked && $('f_cut_pauses').checked && $('f_hook_text').value") == "auto"
    pg.select_option("#s_style", "box")
    assert pg.input_value("#f_sub_style") == "box"
    # новые настройки лежат по нужным вкладкам
    for f in ["sub_emoji", "sub_highlight", "sub_highlight_color", "hook_text", "hook_secs", "fx_autozoom", "autozoom_pct", "norm_audio",
              "music_file", "music_vol", "sfx", "intro_file", "outro_file", "cut_pauses", "pause_min", "extend_start", "hook_score", "export_srt", "ai_text"]:
        assert pg.locator("#f_" + f).count() == 1, f


def test_palette_hotkeys_cheatsheet(ui):
    pg, url, errs = ui
    open_page(pg, url)
    pg.keyboard.press("Control+k")
    assert pg.is_visible("#cmd")
    pg.fill("#cmdq", "подробно")
    assert pg.locator("#cmdl li").count() == 1
    pg.keyboard.press("Enter")
    assert not pg.is_visible("#cmd") and not pg.evaluate("document.body.classList.contains('simple')")
    pg.keyboard.press("2")  # вкладка «Оформление»
    assert pg.evaluate("document.querySelector('#tabs b.on').dataset.k") == "Оформление"
    pg.keyboard.press("?")
    assert pg.is_visible("#cheat")
    pg.keyboard.press("Escape")
    assert not pg.is_visible("#cheat")
    pg.keyboard.press("Control+k")
    pg.fill("#cmdq", "включить звук")
    pg.keyboard.press("Enter")
    assert pg.evaluate("localStorage.getItem('klipper-snd')") == "1" and pg.is_checked("#snd")
    pg.click("#tabs b[data-k=Нарезка]")  # цифры в поле ввода не переключают вкладки
    pg.focus("#f_words")
    pg.keyboard.press("3")
    assert pg.evaluate("document.querySelector('#tabs b.on').dataset.k") == "Нарезка"
    # Enter в поле источника запускает (запрос перехвачен)
    reqs = []
    pg.route("**/api/start", lambda r: (reqs.append(r.request.post_data), r.fulfill(json={"ok": True})))
    pg.fill("#source", "/nope.mp4")
    pg.press("#source", "Enter")
    pg.wait_for_timeout(500)
    assert reqs and json.loads(reqs[0])["source"] == "/nope.mp4"


def test_onboarding_first_run(tmp_path):
    srv, url = server.serve(0)
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(url)
        pg.wait_for_selector("#onb.on")
        assert "1." in pg.inner_text("#onbt")
        pg.click("#onbn"); pg.click("#onbn")
        assert pg.inner_text("#onbn") == "Готово"
        pg.click("#onbs")
        assert not pg.is_visible("#onb")
        pg.reload()
        pg.wait_for_selector("#f_clips", state="attached")
        assert not pg.is_visible("#onb")
        b.close()
    srv.shutdown()
    assert not errs, errs


def test_stages_and_completion(ui, monkeypatch):
    pg, url, errs = ui
    monkeypatch.setitem(server.job, "running", True)
    monkeypatch.setitem(server.job, "log", ["Скачиваю…", "Whisper: распознаю"])
    monkeypatch.setitem(server.job, "progress", 0.3)
    open_page(pg, url)
    pg.evaluate("localStorage.setItem('klipper-snd','1')")  # тон и уведомление не должны ронять страницу
    pg.wait_for_selector("#stages li.active")
    cls = pg.evaluate("[...document.querySelectorAll('#stages li')].map(l=>l.className)")
    assert cls == ["done", "active", "", ""], cls
    assert "Распознаю" in pg.inner_text("#status")
    monkeypatch.setitem(server.job, "running", False)
    monkeypatch.setitem(server.job, "clips", CLIPS[:1])
    pg.wait_for_selector(".toast", timeout=5000)  # тост об окончании
    assert pg.evaluate("[...document.querySelectorAll('#stages li')].every(l=>l.classList.contains('done'))")


def mock_clips(pg, url, monkeypatch, clips=CLIPS):
    monkeypatch.setitem(server.job, "clips", [dict(c) for c in clips])
    open_page(pg, url)
    pg.wait_for_selector(".clip")


def test_clip_cards_sort_discard(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    titles = lambda: pg.evaluate("[...document.querySelectorAll('.clip .ti')].map(x=>x.textContent)")
    assert titles() == ["Лучший", "Средний <b>момент</b>", "c.mp4"]  # по оценке; HTML заголовка не исполняется
    assert pg.locator(".clip b").count() == 0
    assert pg.get_attribute(".clip video", "poster").endswith("/clip/b.jpg")
    pg.select_option("#sort", "time")
    assert titles() == ["c.mp4", "Средний <b>момент</b>", "Лучший"]
    pg.hover(".clip .th")
    pg.click("#best")  # лучшие 3 по умолчанию
    assert pg.locator(".clip .kp:checked").count() == 3
    pg.fill("#bestn", "1"); pg.click("#best")
    assert pg.locator(".clip .kp:checked").count() == 1
    seen = []
    def disc(r):
        seen.append((r.request.post_data, r.request.headers.get("x-klipper-token")))
        r.fulfill(json={"ok": True})
    pg.route("**/api/clip/discard", disc)
    pg.click(".clip:has-text('Лучший') button[data-a=discard]")
    pg.wait_for_function("document.querySelectorAll('.clip').length==2")
    assert json.loads(seen[0][0]) == {"file": "/out/b.mp4"} and seen[0][1]
    # сервер ответил ошибкой: карточка остаётся, тост ошибки
    pg.route("**/api/clip/discard", lambda r: r.fulfill(json={"error": "нет файла"}))
    pg.click(".clip:first-child button[data-a=discard]")
    pg.wait_for_selector(".toast.err")
    assert pg.locator(".clip").count() == 2


def test_bulk_send_sequential(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    sent = []
    pg.route("**/api/publish", lambda r: (sent.append(json.loads(r.request.post_data)["file"]), r.fulfill(json={"ok": True})))
    pg.fill("#bestn", "2"); pg.click("#best"); pg.click("#sendsel")
    pg.wait_for_function("document.querySelector('#sendsel').disabled===false")
    pg.wait_for_timeout(300)
    assert sent == ["/out/b.mp4", "/out/a.mp4"]


def test_editor_rerender(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    pg.route("**/api/clipmeta*", lambda r: r.fulfill(json={"source": "/s.mp4", "start": 100, "end": 130, "dur": 600,
                                                          "words": [{"w": "привет", "s": 100, "e": 100.5}, {"w": "мир", "s": 101, "e": 101.4}]}))
    got = []
    pg.route("**/api/rerender", lambda r: (got.append(json.loads(r.request.post_data)),
                                           r.fulfill(json={"clip": {**CLIPS[1], "title": "Новый <i>заголовок</i>", "end": 125}})))
    pg.click(".clip:has-text('Лучший') button[data-a=edit]")
    pg.wait_for_selector("#ed_w input")
    assert pg.is_visible("#ed") and pg.locator("#ed_w input").count() == 2
    pg.fill("#ed_en", "125")
    pg.fill("#ed_w input[data-i='1']", "")  # пусто = удалить слово
    pg.click("#ed_go")
    pg.wait_for_function("!document.getElementById('ed').open")
    assert got[0]["file"] == "/out/b.mp4" and got[0]["start"] == 100 and got[0]["end"] == 125
    assert got[0]["edits"] == {"words": {"1": ""}}
    assert "Новый <i>заголовок</i>" in pg.inner_text(".clip .ti") and pg.locator(".clip").count() == 3
    # ошибка пересборки: тост, окно открыто, кнопка снова доступна
    pg.route("**/api/rerender", lambda r: r.fulfill(json={"error": "ffmpeg упал"}))
    pg.click(".clip:first-child button[data-a=edit]")
    pg.wait_for_selector("#ed_w input")
    pg.click("#ed_go")
    pg.wait_for_selector(".toast.err")
    assert pg.is_visible("#ed") and pg.is_enabled("#ed_go")


def test_editor_without_words_and_bad_range(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    pg.route("**/api/clipmeta*", lambda r: r.fulfill(json={"source": "/s.mp4", "start": 10, "end": 40, "words": [], "dur": 0}))
    pg.click(".clip:first-child button[data-a=edit]")
    pg.wait_for_selector("#ed_w .hint")
    pg.fill("#ed_en", "5")
    pg.click("#ed_go")
    pg.wait_for_selector(".toast.err")


def test_signals_and_search(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    pg.fill("#source", "/s.mp4")
    pg.route("**/api/signals", lambda r: r.fulfill(json={"dur": 200, "step": 1, "t": [], "audio": [0, 1, 3, 2], "chat": [], "score": [],
                                                         "moments": [{"start": 95, "end": 135, "rating": 9}, {"start": 150, "end": 160, "rating": 5}]}))
    pg.click("#sig")
    pg.wait_for_selector("#sigw.on")
    box = pg.locator("#sigcv").bounding_box()
    pg.mouse.click(box["x"] + box["width"] * 115 / 200, box["y"] + 50)
    assert "hl" in pg.get_attribute(".clip:has-text('Лучший')", "class")
    # полностью пустые массивы не ломают рисование
    pg.route("**/api/signals", lambda r: r.fulfill(json={"dur": 0, "step": 1, "t": [], "audio": [], "chat": [], "score": [], "moments": []}))
    pg.click("#sig")
    pg.wait_for_timeout(300)
    # поиск фразы
    pg.route("**/api/search", lambda r: r.fulfill(json={"matches": [{"start": 12, "end": 15, "text": "вот <b>она</b> фраза"}]}))
    starts = []
    pg.route("**/api/start", lambda r: (starts.append(json.loads(r.request.post_data)), r.fulfill(json={"ok": True})))
    pg.fill("#simple .fq", "фраза")
    pg.click("#simple .fqb")
    pg.wait_for_selector("#cutq")
    assert pg.locator("#sres b >> nth=1").inner_text() == "вот <b>она</b> фраза"
    pg.click("#cutq")
    pg.wait_for_timeout(300)
    assert starts and starts[0]["settings"]["words"] == "фраза" and starts[0]["settings"]["phrase_only"] is True


def test_style_thumbs_request_each_style(ui):
    pg, url, errs = ui
    styles = []
    def prev(r):
        styles.append(json.loads(r.request.post_data)["settings"].get("sub_style"))
        r.fulfill(json={"file": "/preview/x"})
    pg.route("**/api/preview", prev)
    open_page(pg, url)
    pg.fill("#source", "/some/video.mp4")
    pg.click("#modes b[data-m=full]")
    pg.click("#tabs b[data-k=Оформление]")
    deadline = time.time() + 8
    while time.time() < deadline and not {"classic", "yellow", "karaoke", "box", "neon", "minimal"} <= set(styles):
        pg.wait_for_timeout(200)
    assert {"classic", "yellow", "karaoke", "box", "neon", "minimal"} <= set(styles)

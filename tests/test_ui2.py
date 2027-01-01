"""Интерфейс: мастер автопилота, связки, настройки, палитра, карточки клипов, редактор. Недостающее на сервере подменено page.route."""
import json, time, pytest
pw = pytest.importorskip("playwright.sync_api")
from klipper import server

CLIPS = [
    {"file": "/out/a.mp4", "start": 10, "end": 40, "rating": 6, "label": "Смешно", "title": "Средний <b>момент</b>", "description": "d", "tags": ["a", "b"], "thumb": ""},
    {"file": "/out/b.mp4", "start": 100, "end": 130, "rating": 9, "label": "Огонь", "title": "Лучший", "description": "", "tags": [], "thumb": "/out/b.jpg"},
    {"file": "/out/c.mp4", "start": 5, "end": 25, "rating": 3, "label": "", "title": "", "description": "", "tags": [], "thumb": ""},
]
PROF = {"id": "p1", "name": "Alpha", "sources": ["twitch.tv/alpha"], "yt_auto": True, "yt_privacy": "private", "publish_times": [], "tg_auto": False}


@pytest.fixture
def ui(monkeypatch, tmp_path):
    """Реальный сервер (настройки во временной папке) + страница. over — подмена полей /api/state."""
    monkeypatch.setattr(server, "SETTINGS", tmp_path / "ui2_settings.json")
    for k, v in ((("clips", []), ("running", False), ("log", []), ("error", None), ("progress", 0.0))):
        monkeypatch.setitem(server.job, k, v)  # чистое состояние нарезки
    store = {}
    monkeypatch.setattr(server.safe, "secret_set", lambda k, v: store.__setitem__(k, v) or True)
    monkeypatch.setattr(server.safe, "secret_get", lambda k: store.get(k, ""))
    srv, url = server.serve(0)
    errs, over = [], {}
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))

        def st(route):
            r = route.fetch()
            d = r.json()
            for k, v in over.items():
                d[k] = v(d) if callable(v) else v
            route.fulfill(response=r, json=d)
        pg.route("**/api/state", st)
        pg.over = over
        yield pg, url, errs
        b.close()
    srv.shutdown()
    assert not errs, errs


def open_page(pg, url):
    pg.goto(url)
    pg.wait_for_selector("#f_clips", state="attached")
    pg.wait_for_timeout(300)


def add_profile(p=PROF):
    cfg = server.load_settings()
    cfg["profiles"] = [dict(p)]
    server.save_settings(cfg)


def test_wizard_creates_link_and_kick_hint(ui):
    pg, url, errs = ui
    open_page(pg, url)
    # Kick: понятная подсказка, связка не создаётся
    pg.fill("#wz_src", "https://kick.com/someone")
    assert "Kick в автопилоте пока не поддерживается" in pg.inner_text("#wz_h1") and "Нарезка" in pg.inner_text("#wz_h1")
    assert pg.locator("#wz_plat .chip").count() == 2
    pg.click("#wz_yt")
    pg.wait_for_timeout(300)
    assert server.load_settings()["profiles"] == []
    # ник без ссылки + значок площадки
    pg.fill("#wz_src", "alpha")
    pg.click("#wz_plat .chip[data-p=youtube]")
    assert "youtube.com/@alpha" in pg.inner_text("#wz_h1")
    pg.click("#wz_plat .chip[data-p=twitch]")
    assert "twitch.tv/alpha" in pg.inner_text("#wz_h1")
    # ссылка сама выбирает площадку
    pg.fill("#wz_src", "https://www.youtube.com/@Beta")
    assert pg.evaluate("document.querySelector('#wz_plat .chip.on').dataset.p") == "youtube"
    pg.fill("#wz_src", "twitch.tv/alpha")
    # без YouTube автопилот не включается
    watch = []
    pg.route("**/api/watch", lambda r: (watch.append(json.loads(r.request.post_data)), r.fulfill(json={"ok": True})))
    pg.route("**/api/yt/connect", lambda r: r.fulfill(json={"ok": True}))
    pg.click("#wz_go")
    pg.wait_for_selector(".toast.err")
    assert not watch
    # подключение: связка сохраняется на сервере, state.yt проходит waiting -> ok
    pg.click("#wz_yt")
    pg.wait_for_function("document.getElementById('wz_yt').textContent.length>0")
    pg.wait_for_timeout(300)
    prof = server.load_settings()["profiles"]
    assert len(prof) == 1 and prof[0]["sources"] == ["twitch.tv/alpha"] and prof[0]["name"] == "alpha" and prof[0]["yt_auto"] is True and prof[0]["yt_privacy"] == "private"
    pid = prof[0]["id"]
    pg.over["yt"] = {"profile": pid, "state": "waiting", "channel": "", "err": ""}
    pg.wait_for_function("document.getElementById('wz_ytst').textContent.includes('браузер')", timeout=5000)
    pg.over["yt"] = {"profile": pid, "state": "ok", "channel": "Мой <i>Канал</i>", "err": ""}
    pg.wait_for_selector("#wz_ytst .pill", timeout=5000)
    assert pg.inner_text("#wz_ytst .pill") == "Подключён: Мой <i>Канал</i>" and pg.locator("#wz_ytst i").count() == 0
    # включаем автопилот
    pg.click("#wz_go")
    pg.wait_for_function("document.querySelectorAll('#links .link-c').length==1", timeout=5000)
    assert watch and watch[0]["on"] is True and watch[0]["settings"]["profiles"][0]["sources"] == ["twitch.tv/alpha"]
    assert not pg.is_visible("#wiz") and pg.is_visible("#addlink")


def test_wizard_google_file_step(ui):
    pg, url, errs = ui
    pg.over["google"] = {"ready": False, "bundled": False}
    open_page(pg, url)
    connects, client = [], []
    pg.route("**/api/yt/connect", lambda r: (connects.append(json.loads(r.request.post_data)), r.fulfill(json={"ok": True})))
    pg.route("**/api/google/client", lambda r: (client.append(json.loads(r.request.post_data)),
                                                 r.fulfill(json={"error": "Это не client_secret"} if len(client) == 1 else {"ok": True})))
    pg.fill("#wz_src", "twitch.tv/alpha")
    pg.click("#wz_yt")
    pg.wait_for_selector("#wz_g", state="visible")
    assert "Нужен файл доступа Google" in pg.inner_text("#wz_g") and not connects
    assert pg.is_visible("#wz_gpick")
    pg.click("#wz_gpick")  # в браузере окна выбора нет: поле для пути
    pg.fill("#wz_gpath", "/tmp/client_secret.json")
    pg.click("#wz_gok")
    pg.wait_for_function("document.getElementById('wz_gh').textContent.includes('client_secret')")
    assert client[0] == {"path": "/tmp/client_secret.json"} and not connects
    pg.click("#wz_gok")  # второй раз принят, подключение повторяется само
    pg.wait_for_function("document.getElementById('wz_g').style.display=='none'")
    pg.wait_for_timeout(400)
    assert len(connects) == 1 and connects[0]["profile"]


def test_autopilot_switch_and_status(ui):
    pg, url, errs = ui
    add_profile()
    open_page(pg, url)
    assert pg.get_attribute("#apsw", "aria-checked") == "false" and not pg.is_visible("#wiz")
    seen = []
    pg.route("**/api/watch", lambda r: (seen.append(json.loads(r.request.post_data)), r.fulfill(json={"ok": True})))
    pg.click("#apsw")
    pg.wait_for_timeout(200)
    assert seen[0]["on"] is True and seen[0]["settings"]["profiles"][0]["id"] == "p1"
    assert "Слежу за 1 каналом" in pg.inner_text("#apstat") and "~5 минут" in pg.inner_text("#apstat")
    pg.over["watching"] = True
    pg.over["channels"] = None
    pg.wait_for_function("document.getElementById('apsw').getAttribute('aria-checked')=='true'", timeout=5000)
    assert pg.inner_text("#apt") == "Автопилот включён"
    pg.click("#apsw")
    assert seen[1]["on"] is False
    # идёт нарезка: статус показывает этап
    pg.over["running"] = True
    pg.over["log"] = ["Whisper: распознаю"]
    pg.wait_for_function("document.getElementById('apstat').textContent.includes('Слушаю голос')", timeout=5000)


def test_link_card_privacy_menu_results(ui):
    pg, url, errs = ui
    add_profile()
    pg.over["yt"] = {"profile": "p1", "state": "ok", "channel": "Мой <b>канал</b>", "err": ""}
    pg.over["plan"] = [
        {"id": "1", "profile": "p1", "target": "youtube", "file": "/o/a.mp4", "done": True, "error": "", "when": "2026-12-20T12:00:00"},
        {"id": "2", "profile": "p1", "target": "youtube", "file": "/o/b.mp4", "done": False, "error": "квота <script>", "when": "2026-12-21T12:00:00"},
        {"id": "3", "profile": "other", "target": "youtube", "file": "/o/c.mp4", "done": True, "error": "", "when": "2026-12-21T13:00:00"}]
    open_page(pg, url)
    t = pg.inner_text(".link-c .lt")
    assert t == "Alpha → Мой <b>канал</b>" and pg.locator(".link-c .lt b").count() == 0
    res = pg.inner_text(".link-c .res")
    assert "Опубликовано" in res and "a.mp4" in res and "Ошибка: квота <script>" in res and "c.mp4" not in res
    # «Публиковать для всех»: по умолчанию выключено, меняет yt_privacy на сервере
    assert not pg.is_checked(".pubsw")
    pg.check(".pubsw")
    pg.wait_for_timeout(500)
    assert server.load_settings()["profiles"][0]["yt_privacy"] == "public"
    pg.uncheck(".pubsw")
    pg.wait_for_timeout(500)
    assert server.load_settings()["profiles"][0]["yt_privacy"] == "private"
    # меню: переименовать
    pg.click(".link-c .mn summary")
    pg.click("button[data-m=rename]")
    pg.fill("#mn_name", "Бета")
    pg.click("#mini_ok")
    pg.wait_for_timeout(500)
    assert server.load_settings()["profiles"][0]["name"] == "Бета" and pg.inner_text(".link-c .lt").startswith("Бета →")
    # отключить YouTube
    dis = []
    pg.route("**/api/yt/disconnect", lambda r: (dis.append(json.loads(r.request.post_data)), r.fulfill(json={"ok": True})))
    pg.click(".link-c .mn summary")
    pg.click("button[data-m=ytoff]")
    pg.wait_for_timeout(300)
    assert dis == [{"profile": "p1"}]
    # Telegram спрятан в меню
    pg.over["yt"] = {}
    pg.wait_for_timeout(1800)
    pg.click(".link-c .mn summary")
    pg.click("button[data-m=tg]")
    pg.fill("#mn_tok", "123:SECRETTOKEN")
    pg.fill("#mn_chat", "-100")
    pg.click("#mini_ok")
    pg.wait_for_timeout(500)
    p = server.load_settings()["profiles"][0]
    assert p["tg_token"] == "123:SECRETTOKEN" and p["tg_chat"] == "-100" and p["tg_auto"] is True
    assert "SECRETTOKEN" not in server.SETTINGS.read_text("utf8")
    # удалить
    pg.click(".link-c .mn summary")
    pg.click("button[data-m=del]")
    pg.click("#mini_ok")
    pg.wait_for_selector("#wiz", state="visible")
    assert server.load_settings()["profiles"] == []


def test_manual_and_clips_tabs(ui):
    pg, url, errs = ui
    open_page(pg, url)
    pg.click("#nav b[data-v=manual]")
    for s in ("#drop", "#source", "#lp", "#q_layout", "#q_all", "#go"):
        assert pg.is_visible(s), s
    assert pg.locator("#q_find input[type=range]").count() == 7
    box = pg.locator(".stage .frame").bounding_box()
    assert box["width"] <= 241 and abs(box["width"] / box["height"] - 9 / 16) < 0.02, box
    assert not pg.is_visible("#prog") and not pg.is_visible("#wiz")
    pg.click("#q_layout [data-v=blur]")
    assert pg.input_value("#f_layout") == "blur" and "on" in pg.get_attribute("#q_layout [data-v=blur]", "class")
    pg.fill("#lp [data-k=clips]", "4")
    assert pg.input_value("#f_clips") == "4"
    pg.fill("#lp [data-k=len_max]", "50")
    assert pg.evaluate("+$('f_pre').value + +$('f_post').value") == 50
    pg.fill("#q_find [data-k=find_shots]", "9")  # «Что искать» открыт сразу
    assert pg.input_value("#f_find_shots") == "9"
    assert pg.inner_text("#q_find label:first-child output") == "9"
    pg.select_option("#q_top", "auto")
    assert pg.input_value("#f_hook_text") == "auto"
    pg.select_option("#q_top", "own"); pg.fill("#q_top_own", "Привет")
    assert pg.input_value("#f_top_text") == "Привет" and pg.input_value("#f_hook_text") == ""
    pg.click("#q_all")
    assert pg.is_visible("#set")
    pg.fill("#sq", "частицы")
    assert pg.evaluate("document.querySelector('#snav b.on').dataset.k") == "Оформление"
    pg.click("#setx")
    pg.click("#nav b[data-v=clips]")
    assert "Пока нет клипов" in pg.inner_text("#clips")
    # палитра
    pg.keyboard.press("Control+k")
    assert pg.is_visible("#cmd")
    pg.fill("#cmdq", "настройки: звук")
    pg.keyboard.press("Enter")
    assert pg.is_visible("#set") and pg.evaluate("document.querySelector('#snav b.on').dataset.k") == "Звук"
    pg.keyboard.press("Escape")
    assert not pg.is_visible("#set")
    pg.keyboard.press("2")
    assert pg.is_visible("#v_manual")
    pg.keyboard.press("1")
    assert pg.is_visible("#v_auto")
    pg.keyboard.press("?")
    assert pg.is_visible("#cheat")
    pg.keyboard.press("Escape")
    pg.keyboard.press("Control+k")
    pg.fill("#cmdq", "включить звук")
    pg.keyboard.press("Enter")
    assert pg.evaluate("localStorage.getItem('klipper-snd')") == "1" and pg.evaluate("$('snd').checked")
    # Enter в поле источника запускает (запрос перехвачен)
    reqs = []
    pg.route("**/api/start", lambda r: (reqs.append(r.request.post_data), r.fulfill(json={"ok": True})))
    pg.click("#nav b[data-v=manual]")
    pg.fill("#source", "/nope.mp4")
    pg.press("#source", "Enter")
    pg.click("#adok")
    pg.wait_for_timeout(500)
    assert reqs and json.loads(reqs[0])["source"] == "/nope.mp4"


def test_style_cards_in_settings(ui):
    pg, url, errs = ui
    open_page(pg, url)
    pg.click("#gear")
    pg.click("#snav b[data-k=Оформление]")
    assert pg.locator(".scard").count() == 6 and pg.locator("#f_sub_style option").count() == 6
    pg.click(".scard[data-s=neon]")
    assert pg.input_value("#f_sub_style") == "neon"
    assert "on" in pg.get_attribute(".scard[data-s=neon]", "class")
    pg.evaluate("toast('Готово','ok');toast('Плохо','err')")
    assert pg.locator(".toast.err[role=status]").is_visible()
    pg.wait_for_selector(".toast", state="detached", timeout=4500)


def test_stages_and_completion(ui, monkeypatch):
    pg, url, errs = ui
    monkeypatch.setitem(server.job, "running", True)
    monkeypatch.setitem(server.job, "log", ["Скачиваю…", "Whisper: распознаю"])
    monkeypatch.setitem(server.job, "progress", 0.3)
    open_page(pg, url)
    pg.click("#nav b[data-v=manual]")
    pg.evaluate("localStorage.setItem('klipper-snd','1')")  # тон и уведомление не должны ронять страницу
    pg.wait_for_selector("#stages li.active")
    cls = pg.evaluate("[...document.querySelectorAll('#stages li')].map(l=>l.className)")
    assert cls == ["done", "active", "", ""], cls
    assert "Слушаю голос" in pg.inner_text("#status") and not pg.is_visible("#log")
    pg.click("#prog summary")
    assert "Whisper" in pg.inner_text("#log")
    monkeypatch.setitem(server.job, "running", False)
    monkeypatch.setitem(server.job, "clips", CLIPS[:1])
    pg.wait_for_selector(".toast", timeout=5000)
    assert pg.evaluate("[...document.querySelectorAll('#stages li')].every(l=>l.classList.contains('done'))")


def mock_clips(pg, url, monkeypatch, clips=CLIPS):
    monkeypatch.setitem(server.job, "clips", [dict(c) for c in clips])
    open_page(pg, url)
    pg.click("#nav b[data-v=clips]")
    pg.wait_for_selector("#clips .clip")
    assert pg.input_value("#sort") == "time"  # по умолчанию по порядку стрима
    pg.select_option("#sort", "rating")


def test_clip_cards_sort_discard(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    titles = lambda: pg.evaluate("[...document.querySelectorAll('#clips .clip .ti')].map(x=>x.textContent)")
    assert titles() == ["Лучший", "Средний <b>момент</b>", "c.mp4"]  # по оценке; HTML заголовка не исполняется
    assert pg.locator("#clips .clip b").count() == 0
    assert pg.get_attribute("#clips .clip video", "poster").endswith("/clip/b.jpg")
    pg.select_option("#sort", "time")
    assert titles() == ["c.mp4", "Средний <b>момент</b>", "Лучший"]
    pg.click("#best")
    assert pg.locator("#clips .clip .kp:checked").count() == 3
    pg.fill("#bestn", "1"); pg.click("#best")
    assert pg.locator("#clips .clip .kp:checked").count() == 1
    seen = []
    def disc(r):
        seen.append((r.request.post_data, r.request.headers.get("x-klipper-token")))
        r.fulfill(json={"ok": True})
    pg.route("**/api/clip/discard", disc)
    pg.click("#clips .clip:has-text('Лучший') .mn summary")
    pg.click("#clips .clip:has-text('Лучший') button[data-a=discard]")
    pg.wait_for_function("document.querySelectorAll('#clips .clip').length==2")
    assert json.loads(seen[0][0]) == {"file": "/out/b.mp4"} and seen[0][1]
    pg.route("**/api/clip/discard", lambda r: r.fulfill(json={"error": "нет файла"}))
    pg.click("#clips .clip:first-child .mn summary")
    pg.click("#clips .clip:first-child button[data-a=discard]")
    pg.wait_for_selector(".toast.err")
    assert pg.locator("#clips .clip").count() == 2


def test_send_single_and_bulk(ui, monkeypatch):
    pg, url, errs = ui
    add_profile()
    mock_clips(pg, url, monkeypatch)
    sent = []
    pg.route("**/api/plan/add", lambda r: (sent.append(json.loads(r.request.post_data)), r.fulfill(json={"ok": True, "added": 1})))
    pg.click("#clips .clip:has-text('Лучший') button[data-a=youtube]")
    assert "#shorts" in pg.input_value("#pl_desc")
    pg.fill("#pl_when", "2030-01-02T12:30"); pg.select_option("#pl_pv", "public"); pg.click("#mini_ok")
    pg.wait_for_timeout(300)
    it = sent[0]["items"][0]
    assert (it["file"], it["when"], it["privacy"]) == ("/out/b.mp4", "2030-01-02T12:30", "public")
    assert sent[0]["target"] == "youtube" and sent[0]["profile"] == "p1"
    pg.select_option("#dest", "telegram")
    assert pg.locator("#clips .clip button[data-a=telegram]").count() == 3
    pg.fill("#bestn", "2"); pg.click("#best"); pg.click("#sendsel")
    pg.fill("#pl_when", "2030-01-02T12:00"); pg.fill("#pl_step", "2"); pg.click("#mini_ok")
    pg.wait_for_timeout(300)
    assert [(i["file"], i["when"]) for i in sent[1]["items"]] == [("/out/b.mp4", "2030-01-02T12:00"), ("/out/a.mp4", "2030-01-02T14:00")]


def test_editor_rerender(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    pg.route("**/api/clipmeta*", lambda r: r.fulfill(json={"source": "/s.mp4", "start": 100, "end": 130, "dur": 600,
                                                          "words": [{"w": "привет", "s": 100, "e": 100.5}, {"w": "мир", "s": 101, "e": 101.4}]}))
    got = []
    pg.route("**/api/rerender", lambda r: (got.append(json.loads(r.request.post_data)),
                                           r.fulfill(json={"clip": {**CLIPS[1], "title": "Новый <i>заголовок</i>", "end": 125}})))
    pg.click("#clips .clip:has-text('Лучший') button[data-a=edit]")
    pg.wait_for_selector("#ed_w input", state="attached")
    assert pg.is_visible("#ed") and pg.locator("#ed_w input").count() == 2
    pg.click(".edrail [data-tab=frame]")
    pg.fill("#ed_en", "125")
    pg.click(".edrail [data-tab=subs]")
    pg.fill("#ed_w input[data-i='1']", "")
    pg.dispatch_event("#ed_w input[data-i='1']", "change")
    pg.click("#ed_undo")
    assert pg.input_value("#ed_w input[data-i='1']") == "мир" and pg.input_value("#ed_en") == "125"
    pg.click("#ed_redo")
    assert pg.input_value("#ed_w input[data-i='1']") == ""
    pg.click("#ed_go")
    pg.wait_for_function("!document.getElementById('ed').open")
    assert got[0]["file"] == "/out/b.mp4" and got[0]["start"] == 100 and got[0]["end"] == 125
    assert got[0]["edits"] == {"words": {"1": ""}}
    assert "Новый <i>заголовок</i>" in pg.inner_text("#clips .clip .ti") and pg.locator("#clips .clip").count() == 3
    pg.route("**/api/rerender", lambda r: r.fulfill(json={"error": "ffmpeg упал"}))
    pg.click("#clips .clip:first-child button[data-a=edit]")
    pg.wait_for_selector("#ed_w input", state="attached")
    pg.click("#ed_go")
    pg.wait_for_selector(".toast.err")
    assert pg.is_visible("#ed") and pg.is_enabled("#ed_go")


def test_editor_without_words_and_bad_range(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    pg.route("**/api/clipmeta*", lambda r: r.fulfill(json={"source": "/s.mp4", "start": 10, "end": 40, "words": [], "dur": 0}))
    pg.click("#clips .clip:first-child button[data-a=edit]")
    pg.wait_for_selector("#ed_w .hint", state="attached")
    pg.click(".edrail [data-tab=frame]")
    pg.fill("#ed_en", "5")
    pg.click("#ed_go")
    pg.wait_for_selector(".toast.err")


def test_signals_and_search(ui, monkeypatch):
    pg, url, errs = ui
    mock_clips(pg, url, monkeypatch)
    pg.evaluate("$('source').value='/s.mp4'")
    pg.route("**/api/signals", lambda r: r.fulfill(json={"dur": 200, "step": 1, "t": [], "audio": [0, 1, 3, 2], "chat": [], "score": [],
                                                         "moments": [{"start": 95, "end": 135, "rating": 9}, {"start": 150, "end": 160, "rating": 5}]}))
    pg.click("#sig")
    pg.wait_for_selector("#sigw.on")
    box = pg.locator("#sigcv").bounding_box()
    pg.mouse.click(box["x"] + box["width"] * 115 / 200, box["y"] + 50)
    assert "hl" in pg.get_attribute("#clips .clip:has-text('Лучший')", "class")
    pg.route("**/api/signals", lambda r: r.fulfill(json={"dur": 0, "step": 1, "t": [], "audio": [], "chat": [], "score": [], "moments": []}))
    pg.click("#sig")
    pg.wait_for_timeout(300)
    pg.click("#nav b[data-v=manual]")
    pg.route("**/api/search", lambda r: r.fulfill(json={"matches": [{"start": 12, "end": 15, "text": "вот <b>она</b> фраза"}]}))
    starts = []
    pg.route("**/api/start", lambda r: (starts.append(json.loads(r.request.post_data)), r.fulfill(json={"ok": True})))
    pg.click("#v_manual summary")
    pg.fill("#v_manual .fq", "фраза")
    pg.click("#v_manual .fqb")
    pg.wait_for_selector("#cutq")
    assert pg.locator("#sres b >> nth=1").inner_text() == "вот <b>она</b> фраза"
    pg.click("#cutq")
    pg.click("#adok")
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
    pg.click("#nav b[data-v=manual]")
    pg.fill("#source", "/some/video.mp4")
    pg.click("#gear")
    pg.click("#snav b[data-k=Оформление]")
    deadline = time.time() + 8
    while time.time() < deadline and not {"classic", "yellow", "karaoke", "box", "neon", "minimal"} <= set(styles):
        pg.wait_for_timeout(200)
    assert {"classic", "yellow", "karaoke", "box", "neon", "minimal"} <= set(styles)


def test_playhead_drag_and_app_view(ui):
    pg, url, errs = ui
    open_page(pg, url)
    # вид в TikTok и Shorts включён сразу, бегунок ловит мышь
    assert pg.evaluate("!zones.hidden && !edz.hidden && eo_zones.checked")
    assert pg.evaluate("getComputedStyle(ed_ph).pointerEvents") == "auto"

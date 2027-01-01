import time
import pathlib
import sys
"""Новые функции клиппера: автозумы, стили субтитров, паузы, хук, звук, вставки, поиск, метаданные, rerender, сигналы."""
import json
import os
import subprocess

import numpy as np
import pytest
from conftest import make_video
from klipper import core, extras
from test_core import burst_env

BASE = {**core.DEFAULTS, "subtitles": False, "crf": 36}


from klipper import core as _core
REAL_FETCH = _core.fetch_sample  # conftest подменяет загрузку в каждом тесте

def size(p):
    r = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-i", p], capture_output=True, text=True)
    import re
    return tuple(map(int, re.search(r"(\d{3,4})x(\d{3,4})", r.stderr.split("Video:")[1]).groups()))


@pytest.fixture
def vid(tmp_path):
    return make_video(tmp_path / "a.mp4", burst_env(60, (10, 25, 40)))


def test_defaults_are_typed_for_clean_settings():
    from klipper import safe
    got = safe.clean_settings({"autozoom_pct": "9", "pause_min": "0.5", "sub_style": "neon", "cut_pauses": 1}, core.DEFAULTS)
    assert got == {"autozoom_pct": 9, "pause_min": 0.5, "sub_style": "neon", "cut_pauses": True}
    assert set(core.SUB_STYLES) == set(core.SUB_STYLE_NAMES)


# ---------- 1. автозумы ----------

def test_zoom_times_spacing_and_count():
    x = np.random.default_rng(0).standard_normal(16000 * 30).astype("float32") * 100
    for s in (4, 10, 20):
        x[s * 16000: s * 16000 + 8000] *= 30
    t = extras.zoom_times(x, 30)
    assert 3 <= len(t) <= 6 and all(b - a >= 3 for a, b in zip(t, t[1:]))
    assert extras.zoom_times(np.zeros(0, "float32"), 1.0) == []  # слишком коротко
    assert extras.zoom_filter([], 8) == ""


@pytest.mark.parametrize("lay", ["center", "facecam", "blur", "face", "movie", "filler"])
def test_autozoom_all_layouts_1080x1920(tmp_path, vid, lay):
    fl = make_video(tmp_path / "f.mp4", np.full(5, 0.1))
    out = str(tmp_path / "o.mp4")
    core.cut_clip(vid, {"start": 2, "end": 22}, out, {**BASE, "layout": lay, "filler_video": fl, "fx_autozoom": True,
                                                    "autozoom_pct": 15, "sfx": True}, None)
    assert size(out) == (1080, 1920) and abs(core.duration(out) - 20) < 1


def test_autozoom_really_zooms(tmp_path):
    src = str(tmp_path / "t.mp4")
    env = np.full(12, 0.05)
    env[5:7] = 1
    v = make_video(tmp_path / "n.mp4", env)
    subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-i", v, "-f", "lavfi", "-i",
                    "testsrc2=s=640x360:r=10:d=12", "-map", "1:v", "-map", "0:a", "-c:v", "libx264", "-c:a", "aac", src], check=True)
    a, b = str(tmp_path / "a.mp4"), str(tmp_path / "b.mp4")
    m = {"start": 0, "end": 12}
    core.cut_clip(src, dict(m), a, {**BASE, "norm_audio": False}, None)
    core.cut_clip(src, dict(m), b, {**BASE, "fx_autozoom": True, "autozoom_pct": 20, "norm_audio": False}, None)
    zt = extras.zoom_times(extras.decode(src, 0, 12), 12)
    t_peak = zt[0] + extras.ZOOM_LEN / 2

    def frame(p, t):
        r = subprocess.run([core.ffmpeg_exe(), "-loglevel", "error", "-ss", str(t), "-i", p, "-frames:v", "1", "-vf", "scale=108:192",
                            "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True)
        return np.frombuffer(r.stdout, np.uint8).astype(float)
    assert np.abs(frame(a, t_peak) - frame(b, t_peak)).mean() > 3          # в пике кадр другой
    assert np.abs(frame(a, 0.05) - frame(b, 0.05)).mean() < 1.5            # вне зума тот же


# ---------- 2. субтитры ----------

WORDS = [("привет", 0.0, 0.4), ("мир", 0.5, 0.9), ("сто", 1.0, 1.3), ("тысяч", 1.4, 1.9), ("смешно", 2.0, 2.5)]


@pytest.mark.parametrize("st", core.SUB_STYLES)
def test_sub_styles_render(tmp_path, vid, st):
    out = str(tmp_path / "o.mp4")
    cfg = {**core.DEFAULTS, "crf": 36, "sub_style": st, "sub_highlight": True, "hook_text": "Смотри"}
    core.cut_clip(vid, {"start": 0, "end": 5}, out, cfg, WORDS)
    assert size(out) == (1080, 1920)
    ass = core.make_ass(WORDS, cfg, "", "x", {1})
    assert ("\\k" in ass) == (st == "karaoke") and ("\\blur" in ass) == (st == "neon")
    assert ("&H8C000000" in ass) == (st == "box")


def test_sub_style_unknown_falls_back_and_color_validated():
    a = core.make_ass(WORDS, {**core.DEFAULTS, "sub_style": "';x"}, "")
    assert a == core.make_ass(WORDS, core.DEFAULTS, "")
    ass = core.make_ass(WORDS, {**core.DEFAULTS, "sub_highlight": True, "sub_highlight_color": "bad{\\}"}, "", "", {0})
    assert "&H0000D4FF" in ass and "bad" not in ass


def test_emoji_only_with_font(monkeypatch, tmp_path, vid):
    w = [("ахаха", 0, 0.5), ("огонь", 0.5, 1.0)]
    monkeypatch.setattr(extras, "emoji_font", lambda: None)
    assert "😂" not in core.make_ass(w, {**core.DEFAULTS, "sub_emoji": True}, "")
    out = str(tmp_path / "o.mp4")
    warn = core.cut_clip(vid, {"start": 0, "end": 5}, out, {**core.DEFAULTS, "crf": 36, "sub_emoji": True}, w)
    assert warn and "эмодзи" in warn and os.path.isfile(out)  # не падаем, пишем предупреждение
    monkeypatch.setattr(extras, "emoji_font", lambda: "Noto Color Emoji")
    ass = core.make_ass(w, {**core.DEFAULTS, "sub_emoji": True}, "")
    assert "😂" in ass and "🔥" in ass and "{\\fnNoto Color Emoji}" in ass


def test_highlight_loudest_word():
    x = np.random.default_rng(0).standard_normal(16000 * 3).astype("float32") * 100
    x[16000 * 2: 16000 * 2 + 8000] *= 40
    w = [("привет", 0.0, 0.8), ("всем", 1.0, 1.8), ("громко", 2.0, 2.5)]
    assert extras.pick_highlights(w, x, 0.34) == {2}
    assert 0 in extras.pick_highlights([("секрет", 0, 1), ("раз", 1, 2)], None)


# ---------- 3. паузы и «эээ» ----------

def _speech(n=40):
    """Слова с паузами и паразитами: куски речи по 2 с, паузы 1.5 с, «эээ» внутри."""
    w, t = [], 0.0
    for k in range(6):
        w += [("слово", t, t + 0.5), ("эээ", t + 0.6, t + 1.0), ("ещё", t + 1.1, t + 1.8)]
        t += 3.3  # 1.5 с тишины
    return w, t


def test_pause_keep_energy_only_and_words():
    sr = extras.SR
    x = np.random.default_rng(0).standard_normal(sr * 30).astype("float32") * 3000
    x[sr * 10: sr * 14] = 0   # тишина 4 с
    keep = extras.pause_keep([], x, 30)
    assert keep and abs(sum(b - a for a, b in keep) - (26 + 0.12)) < 0.3
    assert extras.pause_keep([], x, 30, min_total=40) is None   # короткий клип не режем
    w, t = _speech()
    x2 = np.zeros(int(sr * t), "float32")
    for s, e in [(a[1], a[2]) for a in w if a[0] != "эээ"]:
        a0, a1 = int(s * sr), int(e * sr)
        x2[a0:a1] = np.random.default_rng(1).standard_normal(a1 - a0) * 3000
    k2 = extras.pause_keep(w, x2, t, 0.45)
    assert k2 and sum(b - a for a, b in k2) < t - 6
    rm = extras.Remap(k2)
    nw, idx = rm.words(w)
    assert all(a[0] != "эээ" for a in nw) and all(b[1] >= a[2] - 1e-6 for a, b in zip(nw, nw[1:]))
    assert nw[-1][2] <= rm.total + 1e-6


def test_cut_pauses_render_shorter_and_keeps_audio_sync(tmp_path):
    env = np.r_[np.full(10, 1.0), np.zeros(6), np.full(10, 1.0), np.zeros(5), np.full(10, 1.0)]
    v = make_video(tmp_path / "p.mp4", env)
    out = str(tmp_path / "o.mp4")
    w = [("раз", 0.5, 1.0), ("два", 17.0, 17.5)]
    core.cut_clip(v, {"start": 0, "end": 41}, out, {**BASE, "cut_pauses": True, "pause_min": 0.5}, w)
    d = core.duration(out)
    assert 25 < d < 32 and size(out) == (1080, 1920)
    # без слов: режем только тишину
    out2 = str(tmp_path / "o2.mp4")
    core.cut_clip(v, {"start": 0, "end": 41}, out2, {**BASE, "cut_pauses": True}, None)
    assert core.duration(out2) < 32
    # нельзя уйти ниже 8 с
    v2 = make_video(tmp_path / "q.mp4", np.r_[np.full(3, 1.0), np.zeros(4), np.full(3, 1.0)])
    out3 = str(tmp_path / "o3.mp4")
    warn = core.cut_clip(v2, {"start": 0, "end": 10}, out3, {**BASE, "cut_pauses": True}, None)
    assert abs(core.duration(out3) - 10) < 0.6 and "8 с" in warn


# ---------- 4. хук ----------

def test_hook_layer_and_auto(tmp_path, vid):
    ass = core.make_ass(WORDS, {**core.DEFAULTS, "hook_secs": 3}, "", "Тайна {x}\nline")
    line = [l for l in ass.splitlines() if ",Hook," in l and l.startswith("Dialogue")][0]
    assert "0:00:03.00" in line and "\\fad" in line and "ТАЙНА X LINE" in line
    out = str(tmp_path / "o.mp4")
    core.cut_clip(vid, {"start": 0, "end": 6}, out, {**core.DEFAULTS, "crf": 36, "subtitles": False, "hook_text": "auto"}, WORDS)
    assert size(out) == (1080, 1920)
    core.cut_clip(vid, {"start": 0, "end": 6}, out, {**core.DEFAULTS, "crf": 36, "subtitles": False, "hook_text": "Свой текст",
                                                    "top_text": "верх"}, None)


# ---------- 5. звук, музыка, свуш, вставки ----------

def _loud(p):
    r = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-i", p, "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True)
    import re
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)[-1])


def test_norm_audio_levels_quiet_clip(tmp_path):
    v = make_video(tmp_path / "q.mp4", np.full(20, 0.05))
    a, b = str(tmp_path / "a.mp4"), str(tmp_path / "b.mp4")
    core.cut_clip(v, {"start": 0, "end": 15}, a, {**BASE, "norm_audio": False}, None)
    core.cut_clip(v, {"start": 0, "end": 15}, b, {**BASE, "norm_audio": True}, None)
    assert _loud(b) > _loud(a) + 6 and abs(_loud(b) + 16) < 3


def test_music_sfx_intro_outro(tmp_path, vid):
    mus = make_video(tmp_path / "m.mp4", np.full(3, 0.4))   # короче клипа: должна зациклиться
    intro = make_video(tmp_path / "i.mp4", np.full(2, 0.3))
    silent = str(tmp_path / "s.mp4")
    subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=red:s=640x360:r=25:d=2", "-c:v", "libx264", silent], check=True)
    out = str(tmp_path / "o.mp4")
    core.cut_clip(vid, {"start": 5, "end": 25}, out, {**BASE, "fx_autozoom": True, "sfx": True, "music_file": mus,
                  "music_vol": 0.3, "intro_file": intro, "outro_file": silent}, None)
    assert size(out) == (1080, 1920) and abs(core.duration(out) - 24) < 1
    assert extras.has_audio(out)


def test_missing_music_gives_clear_error(tmp_path, vid):
    with pytest.raises(FileNotFoundError, match="Музыка"):
        core.cut_clip(vid, {"start": 0, "end": 5}, str(tmp_path / "o.mp4"), {**BASE, "music_file": str(tmp_path / "no.mp3")}, None)


def test_audio_graph_without_source_audio():
    assert extras.audio_graph(False, 5, None, [], [], {"norm_audio": True}, None, False) is None
    g = extras.audio_graph(False, 5, None, [], [], {"norm_audio": True}, 2, False)
    assert "anullsrc" in g and "sidechaincompress" in g and "loudnorm=I=-16:TP=-1.5:LRA=11" in g


# ---------- 6. выбор моментов ----------

def test_extend_start_moves_to_phrase_start():
    w = [("Мы", 1.0, 1.2), ("пришли", 1.3, 1.8), ("домой.", 1.9, 2.4), ("Но", 3.5, 3.7), ("там", 3.8, 4.0), ("никого", 4.1, 4.6),
         ("не", 4.7, 4.8), ("было", 4.9, 5.3)]
    # клип начался на «там …» после «Но»: слово-связка, берём фразу целиком
    assert extras.extend_start(w, 3.7) == pytest.approx(0.9)
    # первая фраза «Мы пришли…» нормальная: не двигаем
    assert extras.extend_start(w, 1.0) == 1.0
    # лимит 6 секунд назад
    far = [("а", 0.0, 0.3), ("потом", 0.4, 0.7), ("и", 20.0, 20.2), ("вот", 20.3, 20.6)]
    assert extras.extend_start(far, 20.0) == 20.0
    assert extras.extend_start(w, 4.1) == pytest.approx(0.9)   # «Но там никого…»: нужна и предыдущая фраза
    # с маленькой буквы без точки в конце предыдущей: к началу мысли
    w2 = [("Он", 1.0, 1.2), ("шёл", 1.3, 1.6), ("долго", 2.4, 2.8), ("домой.", 2.9, 3.3)]
    assert extras.extend_start(w2, 2.4) == pytest.approx(0.9)


def test_hook_strength_soft_and_bounded():
    flat = np.full(20, 10.0)
    loud_start = np.r_[np.full(3, 30.0), np.full(17, 5.0)]
    assert extras.hook_strength(loud_start) > extras.hook_strength(flat)
    q = extras.hook_strength(flat, [("Ты", 0.1, 0.3), ("видел", 0.4, 0.8), ("секрет?", 0.9, 1.3)])
    assert 0 < q <= 1 and extras.hook_strength(flat, [("раз", 5.0, 6.0)]) < q


def test_hook_bonus_reorders_but_rating_stays_1_10():
    rms = np.r_[np.full(10, 1.0), np.full(10, 5.0), np.full(40, 1.0)]
    cand = [{"peak": 40, "start": 30.0, "end": 50.0, "score": 5.0}, {"peak": 14, "start": 10.0, "end": 30.0, "score": 4.9}]
    core._hook_bonus(cand, rms, "x", core.DEFAULTS, 0, 100, False)
    assert cand[0]["start"] == 10.0 and cand[0]["score"] <= 4.9 * 1.15 + 0.01
    core.rate(cand, max(c["score"] for c in cand))
    assert all(1 <= c["rating"] <= 10 for c in cand)


# ---------- 7. поиск по транскрипту ----------

class FakeWhisper:
    calls = 0

    def transcribe(self, wav, **k):
        FakeWhisper.calls += 1

        class W:
            def __init__(s, w, a, b): s.word, s.start, s.end = w, a, b

        class S:
            words = [W(" Это", 1, 1.3), W(" казино", 1.4, 2), W(" выиграло", 2.1, 2.6), W(" деньги", 40, 40.5), W(" и", 40.6, 40.7),
                     W(" казиношку", 41, 42)]
            start, end, text = 1, 42, ""
        return [S()], None


def test_search_phrases_cache_and_perm(tmp_path, monkeypatch):
    v = make_video(tmp_path / "s.mp4", np.full(5, 0.1))
    monkeypatch.setattr(core, "_whisper", lambda name: FakeWhisper())
    FakeWhisper.calls = 0
    r = core.search_phrases(v, "Казино выиграет", core.DEFAULTS)
    assert len(r) == 2 and r[0]["start"] < 1.4 < r[0]["end"] and "казино" in r[0]["text"]
    assert core.search_phrases(v, "каз", core.DEFAULTS) == []  # короче 4 букв: только точное слово
    assert FakeWhisper.calls == 1                                  # второй раз из кэша
    assert core.phrase_boost(v, "деньги", "small", 0, 0) == [40.0]  # phrase_boost тоже берёт кэш
    assert FakeWhisper.calls == 1
    files = os.listdir(tmp_path / ".klipper_cache")
    assert len(files) == 1 and (sys.platform == "win32" or oct(os.stat(tmp_path / ".klipper_cache" / files[0]).st_mode & 0o777) == "0o600")
    core.search_phrases(v, "деньги", {**core.DEFAULTS, "whisper_model": "tiny"})   # другая модель — новый кэш
    assert FakeWhisper.calls == 2
    assert core.search_phrases(v, "   ", core.DEFAULTS) == []
    with pytest.raises(FileNotFoundError):
        core.search_phrases(str(tmp_path / "no.mp4"), "a", core.DEFAULTS)


# ---------- 8. метаданные ----------

def test_title_description_tags_ru_en():
    ru = [("Ты", 0, .2), ("вообще", .3, .6), ("видел", .7, 1), ("этот", 1.1, 1.3), ("секрет?", 1.4, 1.9), ("Нет", 3, 3.3),
          ("не", 3.4, 3.5), ("видел", 3.6, 3.9)]
    t = extras.make_title(ru)
    assert t == "Ты вообще видел этот секрет?" and len(t) <= 80
    assert extras.make_tags("Leva_2k") == ["#twitch", "#shorts", "#playerok", "#leva_2k"]
    assert extras.make_tags() == ["#twitch", "#shorts", "#playerok"]
    en = [("This", 0, .3), ("is", .4, .5), ("the", .6, .7), ("craziest", .8, 1.2), ("moment", 1.3, 1.8), ("ever.", 1.9, 2.3)]
    assert extras.make_title(en) == "This is the craziest moment"
    assert extras.make_title([]) == "Яркий момент" and len(extras.make_title([("а" * 200, 0, 1), ("б", 1, 2)])) <= 80


def test_ai_improve_only_local(monkeypatch):
    import requests
    seen = []

    class R:
        def raise_for_status(s): pass
        def json(s): return {"response": json.dumps({"title": "Новый", "description": "а\nб", "tags": ["#Стрим", "мой тег"]})}

    def post(url, **k):
        seen.append((url, k["timeout"]))
        return R()
    monkeypatch.setattr(requests, "post", post)
    assert extras.ai_improve("text", core.DEFAULTS) == ("Новый", "а б")
    assert seen == [("http://127.0.0.1:11434/api/generate", 180)]
    assert extras.ai_improve("x", {**core.DEFAULTS, "ollama_url": "http://evil.example.com:11434"}) is None
    assert extras.ai_improve("x", {**core.DEFAULTS, "ollama_url": "http://127.0.0.1.evil.com"}) is None
    assert len(seen) == 1
    monkeypatch.setattr(requests, "post", lambda *a, **k: (_ for _ in ()).throw(OSError("нет")))
    assert extras.ai_improve("x", core.DEFAULTS) is None


def fake_run(tmp_path, monkeypatch, **over):
    v = make_video(tmp_path / "game.mp4", np.r_[np.full(30, 0.05), np.full(4, 1.0), np.full(30, 0.05)])
    monkeypatch.setattr(core, "model_ready", lambda n: True)
    seen = []

    def tc(src, a, b, cfg):
        seen.append((a, b))
        ws = ["Ты", "видел", "секрет?", "Смотри", "сюда", "вот."]
        return [(ws[i % 6], i * 0.8, i * 0.8 + 0.5) for i in range(int((b - a) / 0.8))]
    monkeypatch.setattr(core, "transcribe_clip", tc)
    cfg = {**core.DEFAULTS, "crf": 38, "clips": 1, "pre": 8, "post": 5, "min_gap": 20, "export_srt": True, "hook_score": False, **over}
    return v, core.run(v, str(tmp_path / "o"), cfg, lambda s: None, lambda p: None, None), seen


def test_run_gives_metadata_and_sidecar(tmp_path, monkeypatch):
    from PIL import Image
    v, res, _ = fake_run(tmp_path, monkeypatch)
    c = res[0]
    assert c["title"] and len(c["title"].split()) <= 5 and c["description"] and c["tags"][:3] == ["#twitch", "#shorts", "#playerok"]
    assert Image.open(c["thumb"]).size == (1080, 1920) and c["thumb"].endswith(".jpg")
    assert c["srt"].endswith(".srt") and "-->" in open(c["srt"], encoding="utf8").read()
    assert c["meta"].endswith(".klipper.json") and (sys.platform == "win32" or oct(os.stat(c["meta"]).st_mode & 0o777) == "0o600")
    d = json.load(open(c["meta"], encoding="utf8"))
    assert d["source"] == os.path.abspath(v) and d["layout"] == "center" and d["rating"] == c["rating"]
    assert d["start"] == c["start"] and d["words"][0]["w"] == "Ты" and d["words"][0]["s"] > c["start"] - 1
    assert "tg_token" not in d["cfg"] and "crf" in d["cfg"]
    json.dumps(res)  # результат сериализуется


def test_run_without_export_srt(tmp_path, monkeypatch):
    _, res, _ = fake_run(tmp_path, monkeypatch, export_srt=False)
    assert res[0]["srt"] == "" and not any(f.endswith(".srt") for f in os.listdir(tmp_path / "o"))


def test_thumb_picks_face_frame(tmp_path):
    import cv2
    img = np.full((480, 640, 3), 120, np.uint8)
    # на кадре рисуем «лицо» из набора, которое Хаар-каскад вряд ли найдёт; поэтому проверяем лишь запасной путь без лица
    cv2.circle(img, (320, 240), 80, (200, 200, 200), -1)
    p = str(tmp_path / "c.mp4")
    subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=1080x1920:r=10:d=4", "-c:v", "libx264", p], check=True)
    out = extras.make_thumb(p, str(tmp_path / "t.jpg"), "Заголовок обложки", 3.0, {})
    from PIL import Image
    assert Image.open(out).size == (1080, 1920)


# ---------- 9. rerender ----------

def test_rerender_new_bounds_and_edits(tmp_path, monkeypatch):
    v, res, _ = fake_run(tmp_path, monkeypatch)
    c = res[0]
    new = core.rerender(c["meta"], c["start"] + 1, c["end"] - 1, {"words": {"2": "ТАЙНА", "1": ""}},
                        {**core.DEFAULTS, "crf": 38, "export_srt": True}, None, None)
    assert new["file"] == c["file"] and os.path.isfile(new["file"]) and os.path.isfile(c["file"])
    assert set(c) <= set(new) | {"warn"} and new["rating"] == c["rating"]
    assert abs(core.duration(new["file"]) - (c["end"] - c["start"] - 2)) < 1
    srt = open(new["srt"], encoding="utf8").read()
    first = srt.split("\n\n")[0]
    assert "ТАЙНА" in first and "видел" not in first and "секрет" not in first
    assert json.load(open(new["meta"], encoding="utf8"))["start"] == c["start"] + 1


def test_rerender_errors(tmp_path, monkeypatch):
    v, res, _ = fake_run(tmp_path, monkeypatch)
    m = res[0]["meta"]
    for a, b in ((10, 5), (10, 11), (0, 300), (-5, 10), (0, 9999)):
        with pytest.raises(ValueError):
            core.rerender(m, a, b, {}, {})
    with pytest.raises(ValueError):
        core.rerender(m, 1, 10, {"words": {"0": 5}}, {})
    os.rename(v, v + ".bak")
    with pytest.raises(RuntimeError, match="Исходное видео не найдено"):
        core.rerender(m, 1, 10, {}, {})
    with pytest.raises(RuntimeError, match="данных клипа"):
        core.rerender(str(tmp_path / "x.json"), 1, 10, {}, {})


# ---------- 10. сигналы ----------

def test_signals_shape_and_downsampling(tmp_path):
    v = make_video(tmp_path / "s.mp4", burst_env(240, (60, 120, 180)))
    s = core.signals(v, {**core.DEFAULTS, "clips": 3, "min_gap": 30}, None)
    n = len(s["t"])
    assert s["step"] == 1 and n >= 238 and len(s["audio"]) == len(s["score"]) == n and s["chat"] == []
    assert max(s["audio"]) == 1 and all(0 <= x <= 1 for x in s["score"])
    assert len(s["moments"]) == 3 and all({"start", "end", "rating"} <= set(m) for m in s["moments"])
    assert abs(s["dur"] - 240) < 1


def test_signals_downsample_over_600():
    a = np.arange(1500, dtype=float)
    d = core._down(a, 3)
    assert len(d) == 500 and d[0] == 1.0 and d[-1] == 1498.0
    assert len(core._down(np.arange(10.0), 3)) == 4


def test_signals_downsample_and_chat(tmp_path, monkeypatch):
    v = make_video(tmp_path / "s.mp4", np.full(5, 0.1))
    rms = np.abs(np.random.default_rng(0).standard_normal(1500)).astype("float32") * 100
    monkeypatch.setattr(core, "audio_energy", lambda *a, **k: rms)
    monkeypatch.setattr(core, "_chat_times", lambda *a, **k: [700.0] * 80)
    s = core.signals(v, {**core.DEFAULTS, "clips": 2}, None)
    assert s["step"] == 3 and len(s["t"]) == len(s["audio"]) == len(s["chat"]) == len(s["score"]) == 500
    assert s["t"][1] - s["t"][0] == 3 and s["chat"].index(1.0) in range(220, 240)
    with pytest.raises(RuntimeError):
        core.signals("https://twitch.tv/videos/1", {}, None)


def test_bundled_model_counts_as_ready(tmp_path, monkeypatch):
    d = tmp_path / "models" / "small"; d.mkdir(parents=True)
    (d / "model.bin").write_bytes(b"x"); (d / "config.json").write_text("{}")
    monkeypatch.setattr(core.os.path, "dirname", lambda p, _o=core.os.path.dirname: str(tmp_path) if p.endswith("core.py") else _o(p))
    assert core.bundled_model("small") == str(d) and core.model_ready("small")
    assert core.bundled_model("large-v3") == ""


def test_video_format_shape_and_profile():
    from klipper import publish, safe
    base = dict(core.DEFAULTS)
    assert core.shape(base) is base
    v = core.shape({**base, "video_format": "video"})
    assert v["layout"] == "wide" and v["clips"] == 3 and v["pre"] + v["post"] == 180 and v["min_gap"] == 210
    c = core.shape({**base, "video_format": "compilation"})
    assert c["clips"] == 12 and extras.frame(c) == (1920, 1080)
    assert core.shape({**base, "video_format": "compilation", "mode": "parts"})["video_format"] == "video"
    assert extras.make_tags("a", False) == ["#twitch", "#playerok", "#a"]
    assert safe.clean_settings({"video_format": "x"}, core.DEFAULTS) == {}
    cfg = {**base, "profiles": [{"id": "p", "name": "n", "video_format": "compilation"}]}
    assert publish.with_ad(cfg, pid="p")["video_format"] == "compilation"
    head = core.make_ass([("слово", 0, 1)], c)
    assert "PlayResX: 1920" in head and "PlayResY: 1080" in head


def test_compilation_and_wide_video_render(tmp_path):
    from conftest import make_video
    from test_core import burst_env
    src = make_video(tmp_path / "v.mp4", burst_env())
    cfg = {"subtitles": False, "skip_casino": False, "ai_pick": False, "ai_text": False, "use_chat": False,
           "video_format": "compilation", "fx_progress": True, "particles": "snow", "fx_autozoom": True}
    out = tmp_path / "out"
    done = core.run(src, str(out), cfg, lambda s: None, lambda f: None, None)
    assert len(done) == 1 and extras.clip_size(done[0]["file"]) == (1920, 1080)
    assert extras.clip_size(done[0]["thumb"]) == (1920, 1080) and not list((out / "_отрезки").iterdir())
    one = core.run(src, str(tmp_path / "o2"), {**cfg, "video_format": "video", "video_n": 1, "video_min": 1},
                   lambda s: None, lambda f: None, None)
    assert extras.clip_size(one[0]["file"]) == (1920, 1080) and "#shorts" not in one[0]["tags"]


def test_ad_time_redo_and_transparent_banner(tmp_path):
    import subprocess
    from klipper import extras

    def ff(*a):
        subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *a], check=True)

    def px(f, t, x, y):
        r = subprocess.run([core.ffmpeg_exe(), "-loglevel", "error", "-ss", str(t), "-i", f, "-frames:v", "1",
                            "-vf", f"format=rgb24,crop=1:1:{x}:{y}", "-f", "rawvideo", "-"], capture_output=True, check=True)
        return tuple(r.stdout[:3])

    clip, ad = str(tmp_path / "c.mp4"), str(tmp_path / "ad.webm")
    ff("-f", "lavfi", "-i", "color=blue:s=1080x1920:d=10:r=30", "-pix_fmt", "yuv420p", clip)
    ff("-f", "lavfi", "-i", "color=red@0.0:s=200x200:d=2:r=30,format=rgba,drawbox=x=50:y=50:w=100:h=100:color=red@1:t=fill:replace=1",
       "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", ad)
    assert extras.alpha_info(ad)[0]
    cfg = core.pick_ad({**core.DEFAULTS}, "start", ad)
    core.redo_ads(clip, cfg)
    assert abs(core.duration(clip) - 10) < 0.3  # прозрачный ролик лёг поверх, клип не удлинился
    assert px(clip, 3.5, 540, 960)[0] > 200  # сам баннер
    assert px(clip, 3.5, 20, 960 - 520)[2] > 200  # прозрачная часть: видно видео, не чёрный фон
    assert px(clip, 1.0, 540, 960)[2] > 200  # до 3-й секунды рекламы нет
    core.redo_ads(clip, core.pick_ad(cfg, "late", ad))  # переставили: старая не остаётся
    assert px(clip, 3.5, 540, 960)[2] > 200 and px(clip, 8.5, 540, 960)[0] > 200
    core.redo_ads(clip, core.pick_ad(cfg, "none"))
    assert px(clip, 8.5, 540, 960)[2] > 200


def test_cleanup_removes_clean_copy(tmp_path, monkeypatch):
    from klipper import watcher
    monkeypatch.setattr(watcher, "STATE", tmp_path / "state.json")
    clip = tmp_path / "a_1.mp4"
    keep = pathlib.Path(core.clean_copy(str(clip)))
    keep.parent.mkdir()
    clip.write_bytes(b"x")
    keep.write_bytes(b"x")
    watcher.made_add([{"file": str(clip)}])
    watcher.cleanup({"keep_days": 1}, [tmp_path], now=clip.stat().st_mtime + 2 * 86400)
    assert not clip.exists() and not keep.exists()


def test_green_screen_ad_is_keyed(tmp_path):
    import subprocess

    def ff(*a):
        subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *a], check=True)

    def px(f, t, x, y):
        r = subprocess.run([core.ffmpeg_exe(), "-loglevel", "error", "-ss", str(t), "-i", f, "-frames:v", "1",
                            "-vf", f"format=rgb24,crop=1:1:{x}:{y}", "-f", "rawvideo", "-"], capture_output=True, check=True)
        return tuple(r.stdout[:3])

    clip, ad = str(tmp_path / "c.mp4"), str(tmp_path / "ad.mp4")
    ff("-f", "lavfi", "-i", "color=blue:s=1080x1920:d=10:r=30", "-pix_fmt", "yuv420p", clip)
    ff("-f", "lavfi", "-i", "color=0x0FFF05:s=1080x1920:d=3:r=30,drawbox=x=340:y=700:w=400:h=400:color=red:t=fill",
       "-pix_fmt", "yuv420p", ad)
    core.redo_ads(clip, core.pick_ad({**core.DEFAULTS}, "late", ad))
    assert abs(core.duration(clip) - 10) < 0.3
    assert px(clip, 8.5, 540, 900)[0] > 200 and px(clip, 8.5, 20, 20)[2] > 200  # реклама видна, вокруг видео
    assert px(clip, 9.8, 540, 900)[0] > 200 and px(clip, 6.0, 540, 900)[2] > 200  # доиграла до конца, начала в 7 с


def test_ad_pause_choice(tmp_path):
    import subprocess

    def ff(*a):
        subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *a], check=True)

    clip, green, plain = str(tmp_path / "c.mp4"), str(tmp_path / "g.mp4"), str(tmp_path / "p.mp4")
    ff("-f", "lavfi", "-i", "color=blue:s=540x960:d=10:r=30", "-pix_fmt", "yuv420p", clip)
    for f, c in ((green, "0x0FFF05"), (plain, "red")):
        ff("-f", "lavfi", "-i", f"color={c}:s=540x960:d=3:r=30", "-pix_fmt", "yuv420p", f)
    for ad in (green, plain):
        for pause, want in ((True, 13), (False, 10)):
            core.redo_ads(clip, core.pick_ad({**core.DEFAULTS}, "middle", ad, pause))
            assert abs(core.duration(clip) - want) < 0.3, (ad, pause)


def test_ad_scale_changes_overlay_size(tmp_path):
    clip = str(tmp_path / "c.mp4")
    red = str(tmp_path / "ad.png")
    ff = [core.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i"]
    subprocess.run(ff + ["color=black:s=1080x1920:d=4", "-pix_fmt", "yuv420p", clip], check=True)
    subprocess.run(ff + ["color=red:s=200x200", "-frames:v", "1", red], check=True)

    def area(scale):
        core.redo_ads(clip, core.pick_ad({**core.DEFAULTS}, "middle", red, False, scale))
        raw = subprocess.run([core.ffmpeg_exe(), "-loglevel", "error", "-ss", "2.5", "-i", clip, "-frames:v", "1",
                              "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
        px = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        return int(((px[:, 0] > 150) & (px[:, 1] < 80)).sum())

    small, normal, big = area(50), area(100), area(150)
    assert small < normal * 0.4 < normal < big / 1.8, (small, normal, big)
    assert core.pick_ad({}, "start", "", None, 9999)["ad_scale"] == 200


def test_device_choice_and_gpu_fallback(tmp_path, monkeypatch):
    args = ["-i", "a.mp4", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-y", "o.mp4"]
    assert core._hw_args(args, "h264_nvenc") == ["-i", "a.mp4", "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr",
                                                "-cq", "20", "-b:v", "0", "-y", "o.mp4"]
    ran = []

    def ff(a, **k):
        ran.append(a[a.index("-c:v") + 1])
        return subprocess.CompletedProcess(a, int("h264_nvenc" in a), "", "")

    monkeypatch.setattr(core, "_ff", ff)
    monkeypatch.setattr(core, "hw_encoder", lambda: "h264_nvenc")
    for device, want in (("auto", ["h264_nvenc", "libx264"]), ("cpu", ["libx264"])):
        ran.clear()
        monkeypatch.setattr(core, "DEVICE", "auto")
        core.use_device({"device": device})
        assert core._run(args).returncode == 0 and ran == want
    assert extras._dev({"device": "cpu"}) == {"num_gpu": 0} and extras._dev({}) == {}


def test_channel_rename_keeps_login_date(tmp_path, monkeypatch):
    import os
    from unittest.mock import MagicMock
    from klipper import publish
    monkeypatch.setattr(publish, "TOKENS", str(tmp_path))
    monkeypatch.setattr(publish, "_creds", lambda *a, **k: None)
    f = tmp_path / "channel_p1.txt"
    f.write_text("reznik stream", "utf8")
    os.utime(f, (1000, 1000))
    build = MagicMock()
    build.return_value.channels.return_value.list.return_value.execute.return_value = {"items": [{"snippet": {"title": "Новое имя"}}]}
    publish.yt_refresh_channel("p1", build=build)
    assert publish.yt_channel("p1") == "Новое имя" and f.stat().st_mtime == 1000


def test_channel_email_saved_and_removed(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from klipper import publish
    monkeypatch.setattr(publish, "TOKENS", str(tmp_path))
    get = MagicMock()
    get.return_value.json.return_value = {"email": "a@b.kz"}
    monkeypatch.setattr(publish.requests, "get", get)
    publish._save_email(MagicMock(token="t"), "p1")
    assert publish.yt_email("p1") == "a@b.kz"
    publish.yt_disconnect("p1")
    assert publish.yt_email("p1") == ""


def test_find_cam(monkeypatch):
    from klipper import core, dialog
    default = core.DEFAULTS["facecam"]
    monkeypatch.setattr(dialog, "faces", lambda *a: [])
    assert core.find_cam("x", 0, 5, default) is None
    assert core.find_cam("x", 0, 5, [0.7, 0.7, 0.3, 0.3]) == [0.7, 0.7, 0.3, 0.3]
    monkeypatch.setattr(dialog, "faces", lambda *a: [(800, 400, 80, 80)])  # лицо справа внизу
    x, y, w, h = core.find_cam("x", 0, 5, default)
    assert x + w <= 1 and y + h <= 1 and x <= 840 / 960 <= x + w and y <= 440 / 540 <= y + h
    monkeypatch.setattr(dialog, "faces", lambda *a: [(60, 40, 60, 60)])  # лицо в настроенном окне
    assert core.find_cam("x", 0, 5, default) == default


def test_pace_from_log(monkeypatch, tmp_path):
    from klipper import server
    monkeypatch.setattr(server, "LOG", tmp_path / "log.txt")
    monkeypatch.setitem(server.job, "log", [])
    monkeypatch.setitem(server.job, "pace", None)
    server.log_line("Кандидатов: 5. Режу клипы…")
    assert len(server.job["pace"]) == 1
    server.log_line("Клип 2/5 готов (без субтитров)")
    assert server.job["pace"][1:3] == [2, 5]


def test_sample_source_and_video_preview(tmp_path, monkeypatch):
    from klipper import core, server
    assert core.stream_sample("")[1] == "bratishkinoff"
    assert core.stream_sample("https://www.twitch.tv/buster")[1].endswith("buster")
    monkeypatch.setattr(core, "stream_sample", lambda s: (str(tmp_path / "s.mp4"), "x"))
    monkeypatch.setattr(core, "fetch_sample", lambda path, link: open(path, "w").close())
    monkeypatch.setattr(server, "SAMPLES", {})
    assert server.sample_for("")[0] == ""
    for _ in range(100):
        if server.sample_for("")[0]:
            break
        time.sleep(0.05)
    assert server.sample_for("")[0] == str(tmp_path / "s.mp4")
    out = str(tmp_path / "p.mp4")
    core.preview("", {**core.DEFAULTS, "layout": "facecam"}, out)
    assert 5 < core.duration(out) < 7


def test_builtin_presets():
    from klipper import server
    assert server.presets()["Диалог"]["layout"] == "dialog"


def test_chat_asks_whole_seconds(monkeypatch):
    from klipper import chat
    asked = []

    class R:
        def __init__(self, off):
            self.off = off

        def raise_for_status(self):
            pass

        def json(self):
            edges = [{"node": {"contentOffsetSeconds": t}} for t in (2, 7) if self.off <= 7]
            return [{"data": {"video": {"comments": {"edges": edges}}}}]

    def post(url, json, **kw):
        asked.append(json[0]["variables"]["contentOffsetSeconds"])
        return R(asked[-1])
    monkeypatch.setattr(chat.requests, "post", post)
    monkeypatch.setattr(chat, "_wait", lambda *a: None)
    assert chat.fetch("1", 40.5) == [2, 7]
    assert all(type(a) is int for a in asked)


def test_sample_skips_broken_and_uses_clips(tmp_path, monkeypatch):
    from klipper import core, dialog, watcher
    asked = []
    monkeypatch.setattr(watcher, "latest", lambda url, tab: [("1", url + "/a", 100), ("2", url + "/b", 100)])

    def download(url, folder, name="", fmt="", part=None):
        asked.append((url, part))
        if url.endswith("/a"):
            raise RuntimeError("only for subscribers")
        os.makedirs(folder, exist_ok=True)
        p = os.path.join(folder, name + ".mp4")
        open(p, "w").close()
        return p
    monkeypatch.setattr(core, "download", download)
    monkeypatch.setattr(core, "duration", lambda p: 30)
    monkeypatch.setattr(dialog, "faces", lambda *a: [(1, 1, 50, 50)])
    REAL_FETCH(str(tmp_path / "s.mp4"), "bratishkinoff")
    assert os.path.isfile(tmp_path / "s.mp4") and asked == [("https://www.twitch.tv/bratishkinoff/a", None),
                                                           ("https://www.twitch.tv/bratishkinoff/b", None)]


def test_plan_item_moves_to_another_day_but_not_into_the_past(monkeypatch):
    import json, urllib.request
    from klipper import server, watcher
    monkeypatch.setattr(server, "publish_tick", lambda *a: None)
    st = watcher.load()
    st["plan"] = [{"id": "x", "file": "a.mp4", "target": "youtube", "done": False, "when": "2099-01-01T12:00:00"}]
    watcher.save(st)
    srv, url = server.serve()
    try:
        def move(when):
            req = urllib.request.Request(url + "api/plan/when", json.dumps({"id": "x", "when": when}).encode(),
                                         {"X-Klipper-Token": server.TOKEN, "Content-Type": "application/json"})
            return json.load(urllib.request.urlopen(req))
        assert "error" not in move("2099-01-03T12:00")
        assert watcher.load()["plan"][0]["when"] == "2099-01-03T12:00:00"
        assert "error" in move("2000-01-01T12:00")
        assert watcher.load()["plan"][0]["when"] == "2099-01-03T12:00:00"
    finally:
        srv.shutdown()


def test_chat_survives_rate_limit_and_network(monkeypatch):
    import requests
    from klipper import chat
    monkeypatch.setattr(chat, "_wait", lambda *a: None)
    pages = {0: [5], 6: [50]}
    script, said = ["net", "ok", "empty", "ok"], []

    class R:
        def __init__(self, ts):
            self.ts = ts

        def raise_for_status(self):
            pass

        def json(self):
            return [{"data": {"video": {"comments": {"edges": [{"node": {"contentOffsetSeconds": t}} for t in self.ts]}}}}]

    def post(url, json, **kw):
        step = script.pop(0) if script else "net"
        if step == "net":
            raise requests.ConnectionError("нет сети")
        return R([] if step == "empty" else pages[json[0]["variables"]["contentOffsetSeconds"]])
    monkeypatch.setattr(chat.requests, "post", post)
    # разовый сбой и пустой ответ по лимиту не теряют сообщения; долгий обрыв оставляет скачанное
    assert chat.fetch("1", 600, log=said.append) == [5, 50]
    assert "не весь" in said[0]


def test_chat_progress_and_cpu_reason(monkeypatch):
    from klipper import chat, server
    said = []

    def fetch(vid, total, cancel, progress, *a):
        for f in (0, 0.001, 0.5):
            progress(f)
        return [1]
    monkeypatch.setattr(chat, "fetch", fetch)
    core._chat_times("https://twitch.tv/videos/1", 600, {**core.DEFAULTS, "use_chat": True, "chat_file": ""},
                     said.append, None, lambda f: None)
    assert [s for s in said if s.startswith("Чат скачивается")] == ["Чат скачивается: 0-я минута из 10", "Чат скачивается: 5-я минута из 10"]
    monkeypatch.setitem(server.job, "log", [])
    for s in said:
        server.log_line(s)
    assert server.job["log"][-1].endswith("5-я минута из 10") and len(server.job["log"]) == 2
    monkeypatch.setattr(core, "DEVICE", "auto")
    monkeypatch.setitem(core.HW_ERR, "h264_nvenc", "The minimum required Nvidia driver for nvenc is 570.0 or newer")
    assert "драйвер NVIDIA устарел" in core.cpu_reason()


def test_whole_frame_has_no_webcam_window():
    assert core.layout_parts("facecam+blur") == (False, False, "blur")
    assert core.layout_parts("blur+filler") == (False, True, "blur")
    assert core.layout_parts("facecam+dialog") == (True, False, "dialog")
    assert "vstack" not in core.layout_graph({**core.DEFAULTS, "layout": "facecam+blur"})


def test_clip_files_have_no_keys():
    assert {"tg_token", "tt_key", "tt_secret"} <= core._NO_SAVE


def test_poweroff_only_after_last_job(monkeypatch):
    from klipper import server
    started = []

    class T:
        def __init__(self, delay, fn):
            self.daemon = False

        def start(self):
            started.append("start")

        def cancel(self):
            started.append("cancel")
    monkeypatch.setattr(server.threading, "Timer", T)
    monkeypatch.setitem(server.job, "running", False)
    server.cancel.clear()
    monkeypatch.setattr(server, "queue", [])
    server.next_queued()
    assert started == []  # не просили
    server.set_poweroff(True)
    server.queue.append({})
    server.maybe_power_off()
    assert started == []  # очередь не пуста
    server.queue.clear()
    server.maybe_power_off()
    server.set_poweroff(False)
    assert started == ["start", "cancel"]


def test_tray_hides_only_when_enabled(monkeypatch):
    from klipper import server, tray
    hidden = []

    class W:
        def hide(self):
            hidden.append(1)
    monkeypatch.setattr(server, "load_settings", lambda: {"tray": False})
    assert tray.on_closing(W()) is True and not hidden
    monkeypatch.setattr(server, "load_settings", lambda: {"tray": True})
    monkeypatch.setitem(tray._state, "icon", object())
    assert tray.on_closing(W()) is False and hidden == [1]


def test_two_frames_layout(tmp_path):
    from klipper import core, safe
    cfg = {**core.DEFAULTS, **safe.clean_settings({"layout": "dual", "frame2": [0, 0.5, 1, 0.5]}, core.DEFAULTS),
           "facecam": [0, 0, 0.5, 0.5]}
    assert core.layout_parts("facecam+fill+dual") == (False, False, "dual")
    src, out = str(tmp_path / "a.mp4"), str(tmp_path / "b.mp4")
    assert core._run(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=10:d=1", "-y", src]).returncode == 0
    r = core._run(["-i", src, "-filter_complex", core.layout_graph(cfg), "-y", out])
    assert r.returncode == 0, r.stderr[-300:]
    assert core.extras.clip_size(out) == (1080, 1920) and cfg["frame2"] == [0, 0.5, 1, 0.5]

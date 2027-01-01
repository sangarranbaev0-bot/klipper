"""Ядро клиппера: поиск ярких моментов, нарезка 9:16, субтитры, загрузка.

Всё работает через ffmpeg (его даёт imageio-ffmpeg, отдельная установка не нужна),
поэтому одинаково на Windows и macOS.
"""
from functools import lru_cache
import contextlib
import hashlib
from concurrent.futures import ThreadPoolExecutor
import gc, importlib.util, json, math, os, random, re, shutil, subprocess, sys, tempfile, threading, time, wave
import numpy as np
from . import chat, extras, safe
from . import fx as fx_marks

# без окна и с приоритетом «ниже среднего»: пока ПК свободен, ffmpeg берёт всё, иначе уступает другим программам
NO_WINDOW = {"creationflags": 0x08000000 | 0x00004000} if sys.platform == "win32" else {}
SR = 16000  # частота для анализа звука

DEFAULTS = {
    "clips": 10,            # сколько клипов
    "tray": False,          # Windows: крестик прячет окно в трей
    "len_min": 10,          # минимальная длина клипа, сек
    "pre": 20,              # секунд до пика
    "post": 12,             # секунд после пика
    "min_gap": 90,          # минимум между клипами
    "snap_phrases": True,   # границы клипа подгоняются под фразы (нужны субтитры/слова)
    "rating_ref": 4.0,      # «яркий» момент: ниже этого оценка 10 не выдаётся
    "skip_start": 0,        # не искать в первых N сек
    "skip_end": 0,          # и в последних N сек
    "layout": "center",     # center | facecam | blur | dialog
    "video_format": "shorts",  # shorts (9:16) | video (обычные ролики 16:9) | compilation (одна подборка 16:9)
    "video_n": 3,           # сколько обычных видео за раз
    "video_min": 3,         # длина обычного видео, мин
    "comp_min": 10,         # длина подборки, мин
    "facecam": [0.0, 0.0, 0.262, 0.262],  # x, y, w, h долями кадра
    "cam_size": 50,         # высота окна вебки в клипе, % кадра (25–65)
    "subtitles": True,
    "whisper_model": "small",
    "sub_font": "Arial Black",
    "sub_size": 78,
    "words": "",            # слова/фразы через запятую: такие места берутся в первую очередь
    "word_boost": 3.0,
    "start": 0,             # анализировать только отрезок (сек); end=0 — до конца
    "end": 0,
    "crf": 20,
    "use_chat": True,       # чат Twitch (для ссылок twitch.tv/videos/…)
    "chat_file": "",        # или файл чата JSON из TwitchDownloader
    "chat_weight": 0.7,
    "audio_weight": 0.3,
    "find_loud": 3, "find_shots": 8, "find_laugh": 7, "find_scream": 0, "find_hit": 0, "find_wow": 0,  # «Что искать»: важность 0–10
    "chat_delay": 5,        # через сколько секунд после события чат реагирует
    "mode": "best",         # best = лучшие моменты, parts = всё видео по частям
    "part_by": "len",       # len = по длине части, count = по числу частей
    "part_len": 60,
    "parts_n": 5,
    "skip_casino": True,    # выкинуть моменты с рулеткой, слотами, ставками
    "no_repeat": True,      # не брать моменты, из которых уже нарезали
    "mask_profanity": False,  # мат: звёздочки в субтитрах и тишина в звуке
    "top_text": "",         # надпись сверху на весь клип
    "filler_video": "",     # свой ролик для раскладки «залипалка» (внизу, по кругу)
    "font_dir": "",         # папка со своими шрифтами для субтитров
    "fx_zoom": 0,           # уникализация: макс. приближение, %
    "fx_tilt": 0,           # макс. наклон кадра, градусы
    "fx_hue": 0,            # макс. сдвиг оттенка, градусы
    "fx_grain": 0,          # зерно 0–30
    "fx_vignette": False, "fx_sharpen": False,
    "fx_border": 0, "fx_border_color": "#ffffff",   # рамка, пикселей
    "fx_progress": False, "fx_progress_color": "#ff3366",  # полоса прогресса снизу
    "fx_random": True,      # у каждого клипа своя случайная сила эффектов (до максимума)
    "blur_areas": [],       # области исходного кадра для размытия (реклама, ники): [x, y, w, h] долями
    "overlay_image": "", "overlay_pos": "bottom", "overlay_size": 60,  # картинка/логотип поверх (ширина, % кадра)
    "blur_auto": False,     # самому искать рекламу букмекеров по надписям и размывать
    "blur_on": True,        # размытие включено (области остаются в настройках, даже когда выключено)
    "particles": "",        # snow | sparks | "" — частицы поверх клипа
    "ad_file": "", "ad_when": "middle", "ad_time": "", "ad_pause": "", "ad_scale": 100, "ad_xy": [],
    "man_shots": [], "cam_manual": False,  # кадры и вебка, расставленные вручную в редакторе
    "ad_at": -1.0, "ad_dur": 0.0, "top_y": 0.0, "sub_y": 0.0,  # из редактора: секунда и длина рекламы, верх надписи и субтитров долей кадра  # выбор перед нарезкой: start | middle | late и yes | no
      # свой рекламный ролик: middle | end | секунда
    "part_text": "",        # подпись у частей, например «Часть {n} из {total}»
    "update_repo": "sangarranbaev0-bot/klipper",      # «владелец/репозиторий» на GitHub, где лежат релизы
    "twitch_client": "",    # свой Client-ID, если встроенный перестал работать
    "twitch_hash": "",      # свой хеш запроса чата (меняется у Twitch)
    "skip_ranges": [],      # [[с, по], …] секунды, где не искать моменты (ставит режим папки)
    "skip_intro": True,     # в режиме папки не брать заставки и «Ранее в сериале»
    "phrase_only": False,   # резать только места, где сказаны слова из поля «Слова»
    "frame2": [0.2, 0.25, 0.6, 0.75],  # нижний из «Двух кадров»: x, y, ширина, высота
    "audio_lang": "",       # озвучка фильма: "" — первая дорожка, ru | en | uk
    "cut_live": False,      # резать Twitch, пока идёт эфир
    "autopilot": False,     # автопилот включён: слежка за каналами из связок, запоминается между запусками
    "profiles": [],         # профили публикации: свой канал/чат для каждого источника
    "channels": [],         # автонарезка: каналы Twitch/Kick/YouTube
    "publish_times": ["12:00", "18:00"],
    "delete_days": 3,       # через сколько дней после публикации удалять клип (0 = не удалять)
    "keep_days": 7,         # через сколько дней после нарезки удалять неопубликованный клип (0 = не удалять)
    "caption": "",
    "tg_token": "", "tg_chat": "", "tg_auto": False, "tg_as_file": False,
    "tt_key": "", "tt_secret": "", "tt_auto": False,
    "watch_min": 1,          # как часто автопилот проверяет каналы, минут
    "yt_secrets": "", "yt_auto": False, "yt_privacy": "private", "yt_title": "", "yt_desc": "", "yt_tags": "",
    "fx_autozoom": False,   # плавные наезды кадра на пиках громкости
    "autozoom_pct": 8,      # сила наезда, % (1..20)
    "sub_style": "classic", # см. SUB_STYLES
    "sub_pos": "bottom",    # где субтитры: top | middle | bottom
    "sub_dy": 0,            # сдвиг субтитров по высоте, пикселей (плюс — выше)
    "sub_emoji": False,     # эмодзи к словам (нужен системный шрифт с эмодзи)
    "sub_highlight": False, "sub_highlight_color": "#FFD400",  # ключевые слова другим цветом
    "cut_pauses": False, "pause_min": 0.45,  # вырезать паузы длиннее pause_min с и слова-паразиты
    "hook_text": "", "hook_secs": 2.5,       # заголовок-крючок в начале: "" выкл., "auto" из речи, или свой текст
    "norm_audio": True,     # выровнять громкость (loudnorm)
    "ed_fx": [], "speed": 1.0, "nick": False,  # эффекты из редактора, скорость клипа, ник стримера в углу
    "music_at": 0.0, "fx_vol": 1.0,          # с какой секунды клипа вступает музыка, громкость звуков редактора
    "music_file": "", "music_vol": 0.15,     # фоновая музыка по кругу, приглушается под речь
    "sfx": False,           # «свуш» на автозумах
    "intro_file": "", "outro_file": "",      # ролики до и после клипа
    "extend_start": True,   # начало клипа сдвигается к началу фразы, если оно с середины мысли
    "hook_score": True,     # бонус моментам с сильным первым отрезком
    "export_srt": False,    # .srt рядом с клипом
    "device": "auto",       # где считать: auto | gpu | cpu
    "speech": "best",       # распознавание речи в клипах: best = модель точнее и тяжелее, fast
    "ai_text": True,  "ai_pick": True, "ollama_url": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:3b",  # улучшение заголовка локальной Ollama
}
SUB_STYLES = ["classic", "yellow", "karaoke", "box", "neon", "minimal"]
SUB_STYLE_NAMES = {"classic": "Классика", "yellow": "Жёлтый", "karaoke": "Караоке", "box": "Подложка",
                   "neon": "Неон", "minimal": "Минимализм"}


def ffmpeg_exe():
    exe = os.environ.get("KLIPPER_FFMPEG") or shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def js_runtimes():
    """YouTube отдаёт видео только если выполнить его JavaScript: маленький qjs лежит в сборке."""
    qjs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "qjs.exe" if os.name == "nt" else "qjs")
    extra = {"quickjs": {"path": qjs}} if os.path.isfile(qjs) else {}
    return {"deno": {}, **extra}  # deno, если уже стоит у человека, быстрее


DEVICE = "auto"  # где считать: auto | gpu | cpu (ставится из настроек перед нарезкой)
BEST_SPEECH = "large-v3-turbo"


def use_device(cfg):
    global DEVICE
    DEVICE = cfg.get("device") if cfg.get("device") in ("gpu", "cpu") else "auto"


# кодировщики видеокарт: NVIDIA, Intel, AMD. {q} — качество (то же число, что crf)
HW = {"h264_nvenc": "-preset p4 -rc vbr -cq {q} -b:v 0", "h264_qsv": "-global_quality {q}",
      "h264_amf": "-rc cqp -qp_i {q} -qp_p {q}",
      # кодировщик через Windows: работает на старых драйверах NVIDIA и AMD, где новые nvenc/amf уже не запускаются
      "h264_mf": "-hw_encoding 1 -rate_control quality -quality {best}",
      "h264_videotoolbox": "-q:v {best}"}  # Mac: аппаратный кодировщик чипов Apple


HW_ERR = {}  # кодировщик -> что ответил ffmpeg: иначе непонятно, почему считает процессор


def cpu_reason():
    """Почему видео кодирует процессор, а не видеокарта."""
    if DEVICE == "cpu":
        return ": так выбрано в разделе «Компьютер и распознавание»"
    err = HW_ERR.get("h264_nvenc", "")
    if "minimum required Nvidia driver" in err or "required nvenc API version" in err:
        return ": драйвер NVIDIA устарел, обновите его (нужна версия 570 или новее)"
    return ": видеокарта не запустилась, подробности в файле журнала"


@lru_cache(maxsize=1)
def hw_encoder():
    """Первый кодировщик видеокарты, который реально работает на этом компьютере, или None."""
    for enc, opts in HW.items():
        r = _ff(["-f", "lavfi", "-i", "color=s=320x240:d=0.1", "-c:v", enc, *opts.format(q=23, best=77).split(),
                 "-pix_fmt", "yuv420p", "-f", "null", "-"], timeout=60)
        if not r.returncode:
            return enc
        HW_ERR[enc] = " | ".join((r.stderr or "").strip().splitlines()[-4:])[:400]
    return None


def _hw_args(args, enc):
    """Та же команда ffmpeg, но видео кодирует видеокарта."""
    a = list(args)
    a[a.index("libx264")] = enc
    i = a.index("-preset")
    del a[i:i + 2]
    i = a.index("-crf")
    a[i:i + 2] = HW[enc].format(q=a[i + 1], best=100 - int(a[i + 1])).split()
    return a


def _ff(args, progress=None, total=0, **kw):
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *args]
    if not progress or not total:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf8", errors="replace", **NO_WINDOW, **kw)
    cmd[1:1] = ["-progress", "pipe:1", "-nostats"]
    with tempfile.TemporaryFile("w+", encoding="utf8", errors="replace") as err:  # в файл, чтобы труба не переполнилась
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, **NO_WINDOW, **kw) as p:
            for line in p.stdout:
                k, _, v = line.strip().partition("=")
                if k == "out_time_us" and v.isdigit():
                    progress(min(int(v) / 1e6 / total, 1.0))
        err.seek(0)
        return subprocess.CompletedProcess(cmd, p.returncode, "", err.read())


def _run(args, cpu=False, **kw):
    enc = hw_encoder() if not cpu and DEVICE != "cpu" and "libx264" in args and "-crf" in args else None
    if enc:
        r = _ff(_hw_args(args, enc), **kw)
        if not r.returncode:
            return r
    return _ff(args, **kw)  # на процессоре (или видеокарта не справилась)


LANGS = {"ru": ("rus", "ru"), "en": ("eng", "en"), "uk": ("ukr", "uk")}


def audio_track(path, lang):
    """Номер звуковой дорожки с нужным языком (0 — первая). Нет такой: 0."""
    err = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True, errors="replace", **NO_WINDOW).stderr
    tracks = re.findall(r"Stream #0:\d+(?:\[\w+\])?(?:\((\w+)\))?: Audio", err)
    return next((i for i, t in enumerate(tracks) if t.lower() in LANGS.get(lang, ())), 0)


def duration(path):
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True,
                       text=True, encoding="utf8", errors="replace", **NO_WINDOW)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", p.stderr)
    if not m:
        raise RuntimeError("Не удалось прочитать видео: " + path)
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


# ---------- поиск моментов ----------

FEATS = ("shot", "hit", "scream", "laugh")


def _feat_block(x):
    """Признаки звука по секундам из куска x [секунды, SR]: выстрел, удар, крик, смех (эвристики по спектру и резкости)."""
    n = x.shape[0]
    fr = x.reshape(n, 50, SR // 50)                       # кадры по 20 мс
    e = np.sqrt((fr ** 2).mean(axis=2)) + 1.0
    base = np.stack([e[:, max(0, k - 6):k].mean(axis=1) if k else e[:, 0] for k in range(50)], axis=1)
    onset = e / base
    k = onset.argmax(axis=1)
    on = onset.max(axis=1)
    pk = np.abs(x).max(axis=1) / 32768.0
    loud = fr[np.arange(n), e.argmax(axis=1)]             # самый громкий кадр секунды
    sp = np.abs(np.fft.rfft(loud, axis=1))
    fq = np.fft.rfftfreq(loud.shape[1], 1 / SR)
    cen = (sp * fq).sum(axis=1) / (sp.sum(axis=1) + 1e-6)
    after = np.stack([e[i, k[i] + 1:k[i] + 6].mean() if k[i] < 49 else e[i, k[i]] for i in range(n)])
    decay = after / e[np.arange(n), k]
    sharp = np.clip((on - 3) / 7, 0, 1) * np.clip(pk * 2, 0, 1)
    shot = sharp * (cen > 1500) * (decay < 0.5)
    hit = sharp * (cen <= 1500)
    full = np.abs(np.fft.rfft(x, axis=1)) ** 2
    ff = np.fft.rfftfreq(SR, 1 / SR)
    tot = full.sum(axis=1) + 1e-6
    hi = full[:, (ff >= 1000) & (ff < 4000)].sum(axis=1) / tot
    mid = full[:, (ff >= 300) & (ff < 3000)].sum(axis=1) / tot
    rms = np.sqrt((x ** 2).mean(axis=1)) + 1.0
    scream = np.clip((hi - 0.55) / 0.35, 0, 1) * np.clip(rms / (np.median(rms) * 2.5), 0, 2)
    med = np.median(e)  # фон всего куска
    mx = (e[:, 1:-1] > e[:, :-2]) & (e[:, 1:-1] >= e[:, 2:]) & (e[:, 1:-1] > med * 1.4)
    peaks = mx.sum(axis=1)                                # хохот: много коротких всплесков за секунду
    laugh = np.clip((peaks - 2) / 4, 0, 1) * np.clip((mid - 0.5) / 0.3, 0, 1) * np.clip(rms / (np.median(rms) * 1.5), 0, 1.5)
    return {"shot": shot, "hit": hit, "scream": scream, "laugh": laugh}


def audio_energy(path, start=0, end=0, cancel=None, progress=None, dur=None, feats=None):
    """Громкость по секундам (RMS), читаем поток ffmpeg, память почти не растёт.
    Если передан словарь feats, в него складываются признаки звука по секундам (выстрелы, удары, крики, смех)."""
    args = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error"]
    if start:
        args += ["-ss", str(start)]
    args += ["-i", path]
    if end:
        args += ["-t", str(end - start)]
    args += ["-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    total = (end or dur or duration(path)) - start
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **NO_WINDOW)
    out, chunk, tail = [], SR * 2 * 120, b""  # по 2 минуты за раз, секунды считает numpy
    try:
        while True:
            if cancel and cancel.is_set():
                p.kill()
                raise InterruptedError
            b = tail + p.stdout.read(chunk)
            if len(b) == len(tail):
                break
            n = len(b) // 2
            x = np.frombuffer(b[: n * 2], dtype=np.int16).astype(np.float32)
            full = n // SR * SR
            if full:
                out.extend(np.sqrt(np.mean(x[:full].reshape(-1, SR) ** 2, axis=1)).tolist())
                if feats is not None:
                    for k_, v_ in _feat_block(x[:full].reshape(-1, SR)).items():
                        feats.setdefault(k_, []).extend(v_.tolist())
            tail = b[full * 2:]
            if progress:
                progress(len(out) / max(total, 1))
        n = len(tail) // 2  # последняя неполная секунда
        if n:
            x = np.frombuffer(tail[: n * 2], dtype=np.int16).astype(np.float32)
            out.append(float(np.sqrt(np.mean(x * x))))
            for k_ in (feats or {}):
                feats[k_].append(0.0)
    finally:
        p.stdout.close()
        p.wait()
    return np.array(out, dtype=np.float32)


def sound_score(feats, n, cfg):
    """Добавка к оценке по ползункам «Что искать»: выстрелы, удары, крики, смех (каждый 0–10)."""
    tot = np.zeros(n, np.float32)
    for key, opt in (("shot", "find_shots"), ("hit", "find_hit"), ("scream", "find_scream"), ("laugh", "find_laugh")):
        w = float(cfg.get(opt, 0) or 0) / 10
        a = np.array(feats.get(key, []), np.float32)[:n]
        if w <= 0 or a.size == 0 or not a.any():
            continue
        med = float(np.median(a))
        sd = max(1.4826 * float(np.median(np.abs(a - med))), 0.5 * float(a.std()), 1e-3)
        z = np.clip((a - med) / sd, 0, 6) / 3
        tot[: z.size] += w * 2 * z
    return tot


WOW = ("ого", "вау", "жест", "офиге", "ахре", "охре", "капец", "пипец", "нифига", "невероят", "ничего себе", "ни фига", "ужас")


def wow_times(words):
    """Секунды, где сказаны восклицания и мат: «ого», «вау», «жесть», «ничего себе»…"""
    out, prev = [], ""
    for w, s_, _ in words:
        t = re.sub(r"[^\w ]", "", w.lower())
        if any(t.startswith(x) for x in WOW if " " not in x) or PROFANITY.search(t) or any((prev + " " + t).startswith(x) for x in WOW if " " in x):
            out.append(s_)
        prev = t
    return out


def common_ranges(a, b, win=20, thr=0.93, lo=10):
    """Места, где две серии звучат одинаково (заставка, «Ранее в сериале»).
    a, b — громкость по секундам. Возвращает диапазоны секунд серии a.
    shortcut: сравнивается только огибающая громкости, не сам звук; сдвиг ищется целыми секундами."""
    if a.size < win or b.size < win:
        return []
    da, db_ = (20 * np.log10(x + 1.0) for x in (a, b))
    wb = np.lib.stride_tricks.sliding_window_view(db_, win)
    wb = wb - wb.mean(1, keepdims=True)
    nb = np.linalg.norm(wb, axis=1)
    hit = np.zeros(a.size, bool)
    for i in range(a.size - win + 1):
        w = da[i:i + win] - da[i:i + win].mean()
        n = np.linalg.norm(w)
        if n < 3:  # тишина или ровный шум: совпадение ничего не значит
            continue
        c = (wb @ w) / (nb * n + 1e-9)
        j = int(c.argmax())
        if c[j] >= thr:  # одинаковый всплеск на ровном фоне не считается: совпасть должны минимум 3 из 4 частей окна
            q = win // 4
            pa, pb = da[i:i + win], db_[j:j + win]
            with np.errstate(all="ignore"):  # ровный кусок даёт nan, это «не совпало»
                ok = sum(np.corrcoef(pa[k:k + q], pb[k:k + q])[0, 1] >= 0.7 for k in range(0, win - q + 1, q))
            if ok >= 3:
                hit[i:i + win] = True
    out, i = [], 0
    while i < hit.size:
        if hit[i]:
            j = i
            while j < hit.size and hit[j]:
                j += 1
            # одиночный всплеск на ровном фоне тоже «совпадает» с таким же в другой серии: отсекаем
            # диапазоны, где громкость почти не отличается от обычной
            if j - i >= lo and (np.abs(da[i:j] - np.median(da)) > 3).mean() >= 0.5:
                out.append((i, j))
            i = j
        else:
            i += 1
    return out


def score_energy(rms):
    """Яркость момента: громко относительно соседей + резкий скачок громкости."""
    if rms.size < 10:
        return np.zeros_like(rms)
    db = 20 * np.log10(rms + 1.0)
    k = np.ones(5) / 5
    smooth = np.convolve(db, k, mode="same")
    w = min(61, db.size - 1 + db.size % 2)  # окно не длиннее ряда, иначе "same" вернёт массив длиннее
    base = np.convolve(db, np.ones(w) / w, mode="same")  # фон за минуту
    z = (smooth - base) / (db.std() + 1e-6)
    jump = np.maximum(0, smooth - np.roll(smooth, 3))
    sc = z + jump / (db.std() + 1e-6)
    e = min(30, sc.size // 6)  # у коротких видео края поменьше
    if e:
        sc[:e] = 0  # края: свёртка там врёт
    if e:
        sc[-e:] = 0
    return sc


def _cache_path(path, model, start, end):
    st = os.stat(path)
    key = json.dumps([os.path.abspath(path), st.st_size, int(st.st_mtime), model, int(start), int(end)])
    d = os.path.join(os.path.expanduser("~"), ".klipper_cache")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, hashlib.sha1(key.encode("utf8", "replace")).hexdigest() + ".json")


def transcript(path, model, start=0, end=0, cancel=None, progress=None):
    """Слова всего видео (или отрезка) [(слово, с, по)] в абсолютных секундах. Кэш в ~/.klipper_cache (json, 0600)."""
    cp = _cache_path(path, model, start, end)
    try:
        return [tuple(w) for w in json.load(open(cp, encoding="utf8"))]
    except (OSError, ValueError):
        pass
    out = []
    wav = _wav(path, start, end - start if end else 0)
    try:
        segs, _ = _whisper(model).transcribe(_samples(wav), vad_filter=True, word_timestamps=True, beam_size=1)  # только поиск: скорость важнее
        for s in segs:
            if cancel and cancel.is_set():
                raise InterruptedError
            out += [(w.word.strip(), start + w.start, start + w.end) for w in (s.words or []) if w.word.strip()]
            if progress:
                progress(s.end / max((end - start) or 1, 1))
    finally:
        os.unlink(wav)
    from .safe import write_json
    try:
        write_json(cp, out)
    except OSError:
        pass
    return out


def _norm(w):
    return re.sub(r"[^\w]", "", w.lower()).replace("ё", "е")


def _stems(phrase):
    """Слова фразы без окончаний."""
    return [t if len(t) < 4 else t[: max(4, len(t) - 2)] for t in map(_norm, phrase.split()) if t]


def _hit(word, stem):
    return word.startswith(stem) if len(stem) >= 4 else word == stem  # короткие слова только целиком


def phrase_boost(path, words, model, start, end, cancel=None, progress=None):
    """[время] там, где в речи встретились нужные слова или фразы (через запятую). Окончания не важны."""
    phrases = [p for p in map(_stems, re.split(r"[,\n]", words)) if p]
    if not phrases:
        return []
    ws = transcript(path, model, start, end, cancel, progress)
    toks = [_norm(w) for w, _, _ in ws]
    return sorted(ws[i][1] for p in phrases for i in range(len(toks) - len(p) + 1)
                  if all(_hit(toks[i + k], st) for k, st in enumerate(p)))


def search_phrases(source, query, cfg, cancel=None):
    """Поиск слов запроса в речи всего видео (или отрезка start/end из настроек): [{start, end, text}]."""
    cfg = {**DEFAULTS, **cfg}
    pre = _stems(query)
    if not pre:
        return []
    source = os.path.abspath(source)
    if not os.path.isfile(source):
        raise FileNotFoundError("Файл не найден: " + source)
    end = int(cfg["end"]) if cfg["end"] else 0
    ws = transcript(source, cfg["whisper_model"], max(0, int(cfg["start"])), end, cancel)
    hit = [i for i, (w, _, _) in enumerate(ws) if any(_hit(_norm(w), p) for p in pre)]
    res = []
    for i in hit:  # соседние совпадения ближе 8 секунд склеиваем
        if res and ws[i][1] - ws[res[-1][1]][2] < 8:
            res[-1][1] = i
        else:
            res.append([i, i])
    out = []
    for a, b in res[:200]:
        lo, hi = max(0, a - 4), min(len(ws), b + 5)
        out.append({"start": round(max(0.0, ws[a][1] - 1.5), 2), "end": round(ws[b][2] + 3.0, 2),
                    "text": " ".join(w for w, _, _ in ws[lo:hi])})
    return out


def pick_moments(score, cfg, extra_hits=(), avoid=()):
    """Лучшие пики с учётом отступов и минимальной дистанции."""
    s = score.copy()
    off = int(cfg["start"])
    for t in extra_hits:  # время слов абсолютное, а score отсчитывается от «Только отрезок: с»
        i = int(t) - off
        if 0 <= i < s.size:
            s[max(0, i - 3): i + 4] += cfg["word_boost"]
    n = s.size
    s[: max(0, cfg["skip_start"] - off)] = -1e9
    if cfg["skip_end"]:
        s[max(0, n - cfg["skip_end"]):] = -1e9
    for t in avoid:  # из этих мест уже нарезали
        i = int(t) - off
        s[max(0, i - cfg['min_gap'] // 2): max(0, i + cfg['min_gap'] // 2)] = -1e9
    picked = []
    for i in np.argsort(-s):
        if s[i] < 0.5 or len(picked) >= cfg["clips"]:
            break
        if all(abs(i - j) >= cfg["min_gap"] for j, _ in picked):
            picked.append((int(i), float(s[i])))
    total = off + n
    res = []
    for i, sc in sorted(picked, key=lambda p: -p[1]):
        t = off + i
        a = max(0.0, t - cfg["pre"])
        b = min(float(total), t + cfg["post"])
        lm = float(cfg.get("len_min") or 0)
        if b - a < lm:  # пик у края видео: добираем до минимальной длины с другой стороны
            a, b = (0.0, min(float(total), lm)) if a <= 0 else (max(0.0, b - lm), b)
        res.append({"peak": t, "start": a, "end": b, "score": round(sc, 2)})
    return res



# ---------- нарезка ----------

CASINO = re.compile(r"\b(рулетк|слот|казино|ставк|занос|фриспин|фри спин|джекпот|casino|jackpot|roulette)", re.I)
PROFANITY = re.compile(r"(хуй|хуё|хуя|хуе|пизд|бляд|блят|ёб|еб[аеиоуы]|сука|суки|мудак|мудил|залуп|пидор|пидр)", re.I)


def is_casino(words):
    return len(CASINO.findall(" ".join(w[0] for w in words))) >= 2


def mask_word(w):
    t = w.strip(" .,!?…-")
    return w.replace(t, t[0] + "*" * (len(t) - 1)) if t and PROFANITY.search(t) else w


def layout_parts(layout):
    """«facecam+fill+dialog» → (вебка сверху, залипалка снизу, основная картинка). Старое «filler» = вебка и залипалка."""
    t = set(str(layout).split("+"))
    pic = next((p for p in ("react", "dual", "dialog", "blur", "movie", "face", "wide") if p in t), "center")
    # на «всём кадре» вебка уже видна: отдельное окно давало картинку в картинке
    both = pic == "dual"  # два своих кадра занимают весь клип
    nofill = pic in ("dual", "react")
    return bool(t & {"facecam", "filler"}) and pic not in ("blur", "movie") and not both, bool(t & {"filler", "fill"}) and not nofill, pic


def cam_height(cfg):
    return int(extras.num(cfg, "cam_size", 25, 65, 50) * 19.2) // 2 * 2  # окно вебки, чётное число пикселей


def layout_graph(cfg, face=None, speaker=None):
    """Граф ffmpeg: вход [0:v] (и [1:v] у залипалки), выход без метки, к нему дописываются субтитры.
    speaker(высота) — фильтр «камера на говорящем»: занимает окно вебки, а без неё всю картинку."""
    cam, fill, lay = layout_parts(cfg["layout"])
    shots = cfg.get("man_clip") or []
    if lay == "dual":  # сверху первый выбранный кадр (вебка), всё остальное занимает второй
        ch = cam_height(cfg)
        def fill(r, height):
            x, y, w, hh = r
            return f"crop=iw*{w}:ih*{hh}:iw*{x}:ih*{y},scale=1080:{height}:force_original_aspect_ratio=increase,crop=1080:{height},setsar=1"
        return (f"[0:v]split[a][b];[a]{fill(cfg['facecam'], ch)}[top];[b]{fill(cfg['frame2'], 1920 - ch)}[bot];"
                f"[top][bot]vstack,setsar=1")
    if lay == "react":  # реакция: вебка сверху, экран стрима на всё остальное; чат и субтитры поверх экрана
        def cover(height):
            return f"scale=1080:{height}:force_original_aspect_ratio=increase,crop=1080:{height},setsar=1"
        if not cam:
            return f"[0:v]{cover(1920)}"
        x, y, w, hh = cfg["facecam"]
        ch = cam_height(cfg)
        return (f"[0:v]split[a][b];[a]crop=iw*{w}:ih*{hh}:iw*{x}:ih*{y},{cover(ch)}[top];"
                f"[b]{cover(1920 - ch)}[bot];[top][bot]vstack,setsar=1")
    if cam or fill or speaker or shots:
        ch = cam_height(cfg)
        fh = min(612, (1920 - ch) // 4 * 2) if cam else 612  # большая вебка: залипалка уступает, чтобы игре осталось место
        h = 1920 - ch * cam - fh * fill

        def cover(h):
            return f"scale=1080:{h}:force_original_aspect_ratio=increase,crop=1080:{h}"
        if speaker and not cam:
            main = speaker(h)
        elif lay in ("blur", "movie"):
            main = (f"split[c][d];[c]scale=270:{h // 4}:force_original_aspect_ratio=increase,crop=270:{h // 4},boxblur=6:2,"
                    f"scale=1080:{h}:flags=bilinear[bg];[d]scale=1080:{h}:force_original_aspect_ratio=decrease:"
                    f"force_divisible_by=2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
        else:
            main = cover(h)
        if shots:  # ручные кадры ложатся поверх автоматического с указанной секунды
            n = len(shots)
            auto = "split=%d%s;[mq0]%s[mo0];" % (n + 1, "".join(f"[mq{k}]" for k in range(n + 1)), main)
            for k, (t, x, y, w, hh) in enumerate(shots, 1):
                auto += (f"[mq{k}]crop=iw*{w}:ih*{hh}:iw*{x}:ih*{y},{cover(h)},setsar=1[ms{k}];"
                         f"[mo{k - 1}][ms{k}]overlay=enable='gte(t,{t:.2f})'" + (f"[mo{k}];" if k < n else ""))
            main = auto
        if not cam and not fill:
            return f"[0:v]{main},setsar=1"
        if cam:
            x, y, w, hh = cfg["facecam"]
            top = speaker(ch) if speaker and not cfg.get("cam_manual") else f"crop=iw*{w}:ih*{hh}:iw*{x}:ih*{y},{cover(ch)}"
            graph, stack = f"[0:v]split[a][b];[a]{top},setsar=1[cam];[b]{main},setsar=1[main];", "[cam][main]"
        else:
            graph, stack = f"[0:v]{main},setsar=1[main];", "[main]"
        if fill:
            graph, stack = graph + f"[1:v]{cover(fh)},setsar=1[fill];", stack + "[fill]"
        return graph + f"{stack}vstack=inputs={stack.count('[')},setsar=1"
    if lay in ("blur", "movie"):
        return ("[0:v]split[a][b];[a]scale=270:480:force_original_aspect_ratio=increase,"
                "crop=270:480,boxblur=6:2,scale=1080:1920:flags=bilinear[bg];[b]scale=1080:-2[fg];"
                "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    if lay == "face":  # крупно, окно 9:16 вокруг лица
        fx, fy = face or (0.5, 0.5)
        z = 1.6
        return (f"[0:v]crop='min(iw,ih*9/16)/{z}':'min(ih,iw*16/9)/{z}':"
                f"'min(max(iw*{fx}-out_w/2,0),iw-out_w)':'min(max(ih*{fy}-out_h/2,0),ih-out_h)',"
                f"scale=1080:1920,setsar=1")
    return "[0:v]crop='min(iw,ih*9/16)':'min(ih,iw*16/9)',scale=1080:1920,setsar=1"


@lru_cache(1)
def _yunet_bytes():  # читаем сами: OpenCV на Windows не открывает файл из папки с русскими буквами в пути
    return np.fromfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "face_detection_yunet_2023mar.onnx"), np.uint8)


def face_boxes(gray, min_size):
    """Лица на сером кадре (нейросеть YuNet): квадраты (x, y, w, h) не меньше min_size, целиком в кадре."""
    import cv2
    H, W = gray.shape
    det = cv2.FaceDetectorYN.create("onnx", _yunet_bytes(), np.empty(0, np.uint8), (W, H), 0.7)
    found = det.detect(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR))[1]
    out = []
    for x, y, w, h in ([] if found is None else found[:, :4]):
        side = int(min(h, W, H))  # остальной код настроен на квадратную рамку лица
        if side >= min_size:
            out.append((int(min(max(x + w / 2 - side / 2, 0), W - side)), int(min(max(y, 0), H - side)), side, side))
    return out


def find_cam(src, a, dur, cam):
    """Где вебка в этом клипе: [x, y, w, h] долями кадра. None: лица нет и окно вебки никто не настраивал."""
    from . import dialog
    boxes = [(x / dialog.W, y / dialog.H, w / dialog.W, h / dialog.H) for x, y, w, h in dialog.faces(src, a, dur)]
    x, y, w, h = cam
    if any(x <= bx + bw / 2 <= x + w and y <= by + bh / 2 <= y + h for bx, by, bw, bh in boxes):
        return cam  # лицо в настроенном окне
    if not boxes:
        return None if list(cam) == DEFAULTS["facecam"] else cam
    bx, by, bw, bh = max(boxes, key=lambda b: b[2] * b[3])
    side = min(1.0, bh * 2.4)  # доля высоты и ширины: на кадре 16:9 это окно вебки 16:9
    return [min(max(bx + bw / 2 - side / 2, 0.0), 1 - side), min(max(by + bh / 2 - side * .45, 0.0), 1 - side), side, side]


def face_center(src, a, b):
    """Где лицо в кадре (доли 0–1): медиана по 6 кадрам клипа. Окно не следит за лицом, а стоит на месте."""
    d = max(b - a, 1)
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", str(a), "-t", str(d), "-i", src,
                        "-vf", f"fps=6/{d},scale=640:360", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                       capture_output=True, **NO_WINDOW)
    pts = []
    for i in range(len(p.stdout) // (640 * 360)):
        img = np.frombuffer(p.stdout, np.uint8, 640 * 360, i * 640 * 360).reshape(360, 640)
        if f := face_boxes(img, 40):
            x, y, w, h = max(f, key=lambda r: r[2] * r[3])
            pts.append(((x + w / 2) / 640, (y + h / 2) / 360))
    return (float(np.median([q[0] for q in pts])), float(np.median([q[1] for q in pts]))) if pts else None


def _hex(c):
    return "0x" + c.lstrip("#")


def black_bars(src, a, dur):
    """Фильтр crop, срезающий чёрные полосы по краям кадра, или "". Кадры клипа объединяются, тёмные сцены не мешают."""
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-ss", str(a), "-t", str(dur), "-i", src, "-an",
                        "-vf", f"fps=12/{max(dur, 1)},cropdetect=limit=24:round=2:skip=0:reset=0", "-f", "null", "-"],
                       capture_output=True, text=True, errors="replace", **NO_WINDOW)
    size = re.search(r"Video:.*?, (\d{2,5})x(\d{2,5})", p.stderr)
    found = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", p.stderr)
    if not size or not found:
        return ""
    (W, H), (w, h, x, y) = map(int, size.groups()), map(int, found[-1])
    # режем только настоящие полосы: с двух сторон поровну, заметные и не больше половины кадра
    if abs(W - w - 2 * x) > W * .02:
        w, x = W, 0
    if abs(H - h - 2 * y) > H * .02:
        h, y = H, 0
    if w < W * .5 or h < H * .5 or (W - w < W * .04 and H - h < H * .04):
        return ""
    return f"crop={w}:{h}:{x}:{y}"


def blur_prefix(cfg):
    """Размываем выбранные области исходного кадра до раскладки. Возвращает (граф, имя метки входа)."""
    areas = (cfg.get("blur_areas") or []) if cfg.get("blur_on", True) else []
    if not areas:
        return "", "[0:v]"
    g, cur = "", "[0:v]"
    for i, (x, y, w, h) in enumerate(areas):
        g += (f"{cur}split[a{i}][b{i}];[b{i}]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},boxblur=lr=floor(min(25\\,min(w\\,h)/4)):lp=2:cr=floor(min(12\\,min(cw\\,ch)/3)):cp=2[z{i}];"
              f"[a{i}][z{i}]overlay=W*{x}:H*{y}[v{i}];")
        cur = f"[v{i}]"
    return g, cur


def fx_chain(cfg, rng, dur):
    """Фильтры уникализации после раскладки (1080×1920). Возвращает (цепочка фильтров, граф с полосой прогресса)."""
    k = (lambda mx: rng.uniform(0.4 * mx, mx)) if cfg["fx_random"] else (lambda mx: mx)
    f = []
    z, a = 1.0 + k(cfg["fx_zoom"]) / 100, k(cfg["fx_tilt"]) * rng.choice((-1, 1))
    if a:
        z = max(z, math.cos(math.radians(a)) + 1.78 * math.sin(math.radians(abs(a))) + 0.01)  # чтобы не было чёрных углов
    if z > 1.0001:
        f.append(f"scale=iw*{z:.4f}:ih*{z:.4f}")
    if a:
        f.append(f"rotate={math.radians(a):.5f}:ow=iw:oh=ih:fillcolor=black")
    W, H = extras.frame(cfg)
    if z > 1.0001:
        f.append(f"crop={W}:{H}")
    if cfg["fx_hue"]:
        f.append(f"hue=h={k(cfg['fx_hue']) * rng.choice((-1, 1)):.1f}")
    if cfg["fx_grain"]:
        f.append(f"noise=alls={int(k(cfg['fx_grain']))}:allf=t")
    if cfg["fx_vignette"]:
        f.append("vignette=PI/5")
    if cfg["fx_sharpen"]:
        f.append("unsharp=5:5:0.8")
    if cfg["fx_border"]:
        f.append(f"drawbox=0:0:iw:ih:color={_hex(cfg['fx_border_color'])}:t={int(cfg['fx_border'])}")
    prog = ""
    if cfg["fx_progress"]:
        prog = (f"[m];color=c={_hex(cfg['fx_progress_color'])}:s={W}x14:r=30:d={dur:.2f}[bar];"
                f"[m][bar]overlay=x='-w+w*t/{dur:.2f}':y=H-h:shortest=1")
    return ("," + ",".join(f)) if f else "", prog


_models = {}
_mlock = threading.Lock()


_failed = {}  # имя модели -> ошибка: после первого сбоя скачивания не пытаемся снова до конца запуска


def _repo(name):
    from faster_whisper.utils import _MODELS
    return _MODELS.get(name) or f"Systran/faster-whisper-{name}"


def bundled_model(name):
    """Модель, вшитая в установщик (папка models/<имя> рядом с программой). Ничего скачивать не нужно."""
    for base in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "models"),
                 os.path.join(getattr(sys, "_MEIPASS", ""), "klipper", "models")):
        d = os.path.join(base, str(name))
        if os.path.isfile(os.path.join(d, "model.bin")) and os.path.isfile(os.path.join(d, "config.json")):
            return d
    return ""


def model_ready(name):
    """Есть ли модель: вшитая, в кэше huggingface (без сети) или своя папка."""
    if os.path.isdir(name) or bundled_model(name):
        return True
    try:
        from huggingface_hub import snapshot_download
        # одной папки мало: при прерванной докачке в ней нет самих весов
        return os.path.isfile(os.path.join(snapshot_download(_repo(name), local_files_only=True), "model.bin"))
    except Exception:
        return False


def ensure_model(name, progress=None):
    """Скачивает модель распознавания речи, progress(доля 0..1). Без интернета: RuntimeError по-русски."""
    if name in _failed:
        raise _failed[name]
    if model_ready(name):
        return
    from huggingface_hub import snapshot_download
    from tqdm.auto import tqdm
    bars, last = {}, [0.0]

    class Bar(tqdm):  # общий процент по всем скачиваемым файлам (полоски в байтах)
        def update(self, n=1):
            r = super().update(n)
            if getattr(self, "unit", "") == "B" and progress:
                bars[id(self)] = (self.n, self.total or 0)
                tot = sum(t for _, t in bars.values())
                if tot:
                    last[0] = max(last[0], min(1.0, sum(d for d, _ in bars.values()) / tot))
                    progress(last[0])
            return r
    try:
        snapshot_download(_repo(name), tqdm_class=Bar)
    except Exception as e:
        _failed[name] = RuntimeError(f"Не удалось скачать модель распознавания речи «{name}»: проверь интернет и повтори. "
                                     f"Субтитры и поиск слов без неё недоступны ({type(e).__name__})")
        raise _failed[name] from e
    if progress:
        progress(1.0)


_fetching = {}


def fetch_later(name):
    """Качает модель в фоне, не больше одной загрузки сразу."""
    def work():
        try:
            ensure_model(name)
        except RuntimeError:
            pass
    t = _fetching.get(name)
    if not (t and t.is_alive()):
        _fetching[name] = threading.Thread(target=work, daemon=True)
        _fetching[name].start()


def cpu_threads():
    """Потоки распознавания: примерно по числу настоящих ядер (по умолчанию всегда 4, на больших процессорах это мало)."""
    n = os.cpu_count() or 4
    return max(min(4, n), n // 2)


def _cuda_dlls():
    """Библиотеки CUDA для распознавания берём из установленной Ollama: своих в программе нет (это сотни мегабайт)."""
    d = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "lib", "ollama", "cuda_v12")
    if os.path.isdir(d) and d not in os.environ.get("PATH", ""):
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


def _whisper(name):
    with _mlock:
        if name not in _models:
            ensure_model(name)  # нет в кэше и нет сети: один раз понятная ошибка, дальше быстро
            from faster_whisper import WhisperModel
            name_src = bundled_model(name) or name
            try:
                if DEVICE == "cpu":
                    raise RuntimeError("выбран процессор")
                _cuda_dlls()
                import numpy as _np
                for kind in ("int8_float16", "int8_float32"):  # старые карты (GTX 10xx и раньше) float16 не умеют
                    try:
                        m = WhisperModel(name_src, device="cuda", compute_type=kind)
                        # без нужных библиотек CUDA модель создаётся, но падает при первом распознавании
                        list(m.transcribe(_np.zeros(16000, dtype="float32"))[0])
                        break
                    except Exception:
                        if kind == "int8_float32":
                            raise
                _models[name] = m
            except Exception:
                _models[name] = WhisperModel(name_src, device="cpu", compute_type="int8", cpu_threads=cpu_threads())
        return _models[name]


def release(cfg):
    """После нарезки отдаём память: модель речи в программе и модель ИИ в Ollama."""
    with _mlock:
        _models.clear()
    gc.collect()
    base = extras._ollama(cfg)
    if base:
        try:
            import requests
            requests.post(base + "/api/generate", timeout=3,
                          json={"model": llm_model(cfg), "keep_alive": 0})
        except Exception:
            pass  # Ollama не запущена: выгружать нечего


def free_name(folder, name, k):
    """Следующее свободное имя клипа, чтобы повторная нарезка не затирала прошлую."""
    while True:
        p = os.path.join(folder, f"{name}_{k:02d}.mp4")
        if not os.path.exists(p):
            return p
        k += 1


def file_title(title):
    """Название клипа как имя файла: без знаков, которые не принимает Windows, и без точек (их библиотека считает временными файлами)."""
    n = re.sub(r'[\\/:*?"<>|.\x00-\x1f]+', " ", str(title or ""))
    n = " ".join(n.split()).lstrip("_ ")[:80].strip()
    return n + " клип" if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", n) else n


def title_names(clips, root, record):
    """Переименовывает готовые клипы (и их данные, обложку, субтитры) по названию. Имена не повторяются во всех папках:
    по одному имени клип ищут и плеер, и редактор. record запоминается, чтобы клипы одной записи оставались вместе."""
    taken = {os.path.splitext(f)[0].lower() for _, _, files in os.walk(root) for f in files if f.lower().endswith(".mp4")}
    for c in clips:
        _patch_meta(c.get("meta"), record=record)
        name = file_title(c.get("title"))
        if not name:
            continue
        new, k = name, 1
        while new.lower() in taken:
            k += 1
            new = f"{name} {k}"
        old = c["file"]
        base = os.path.join(os.path.dirname(old), new)
        try:
            os.rename(old, base + ".mp4")
        except OSError:  # файл занят (антивирус, плеер): клип остаётся под старым именем
            continue
        taken.add(new.lower())
        c["file"] = base + ".mp4"
        if os.path.isfile(clean_copy(old)):
            os.replace(clean_copy(old), clean_copy(c["file"]))
        for key, ext in (("meta", ".klipper.json"), ("thumb", ".jpg"), ("srt", ".srt")):
            if c.get(key) and os.path.isfile(c[key]):
                os.replace(c[key], base + ext)
                c[key] = base + ext


def part_label(cfg, n, total):
    return cfg["part_text"].replace("{n}", str(n)).replace("{total}", str(total)) if cfg["part_text"] else ""


def _wav(path, start, dur):
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    a = ["-ss", str(start)] if start else []
    d = ["-t", str(dur)] if dur else []
    _run([*a, "-i", path, *d, "-vn", "-ac", "1", "-ar", str(SR), "-y", tmp.name])
    return tmp.name


def _ts(t):
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _bgr(c, default="FFD400"):
    c = str(c or "").lstrip("#")
    c = c if re.fullmatch(r"[0-9a-fA-F]{6}", c) else default
    return "&H00" + c[4:6] + c[2:4] + c[0:2]


# цвета ASS (&HAABBGGRR) и параметры стилей: primary, secondary, outline, back, bold, borderstyle, outline px, shadow, margin v, размер, верхний регистр
_ST = {
    "classic": ("&H00FFFFFF", "&H000000FF", "&H00000000", "&H64000000", -1, 1, 6, 2, 420, 1.0, True),
    "yellow": ("&H0000D4FF", "&H000000FF", "&H00000000", "&H64000000", -1, 1, 7, 2, 420, 1.0, True),
    "karaoke": ("&H0000D4FF", "&H00FFFFFF", "&H00000000", "&H64000000", -1, 1, 6, 2, 420, 1.0, True),
    "box": ("&H00FFFFFF", "&H000000FF", "&H8C000000", "&H8C000000", -1, 3, 12, 0, 420, 0.9, True),
    "neon": ("&H00FFFFFF", "&H000000FF", "&H00FFF000", "&H00000000", -1, 1, 3, 0, 420, 1.0, True),
    "minimal": ("&H00FFFFFF", "&H000000FF", "&H00000000", "&H64000000", 0, 1, 2, 0, 170, 0.6, False),
}


def _fit_fs(text, size, width):
    """Тег ASS, уменьшающий шрифт, если самое длинное слово шире кадра (перенос внутри слова libass не делает)."""
    # shortcut: ширина буквы взята как 0.8 кегля (жирный прописной), без замера шрифта; узкий шрифт уменьшится чуть зря
    longest = max(map(len, str(text).split()), default=0)
    fs = int(width / (longest * 0.8)) if longest else size
    return f"{{\\fs{fs}}}" if fs < size else ""


def make_ass(words, cfg, label="", hook="", hi=None):
    """Субтитры по 3 слова + надпись сверху + заголовок-крючок. Стиль задаёт cfg["sub_style"].
    hi — номера слов для цветного выделения (если включено sub_highlight)."""
    st = ("Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
          "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,"
          "MarginR,MarginV,Encoding\n")
    from .safe import ass_text
    style = cfg.get("sub_style") if cfg.get("sub_style") in SUB_STYLES else "classic"
    pc, sc, oc, bc, bold, bs, ol, sh, mv, k, up = _ST[style]
    f, n = ass_text(cfg["sub_font"]).replace(",", " "), int(cfg["sub_size"])
    dy = max(-900, min(900, int(cfg.get("sub_dy") or 0)))
    pos = cfg.get("sub_pos")
    al, mv = (8, max(0, 200 + (-dy))) if pos == "top" else (2, max(0, 960 - int(n * .6) + dy)) if pos == "middle" else (2, max(0, mv + dy))
    W, H = extras.frame(cfg)
    wide = W > H
    top_y, label_y, hook_y = (50, 140, 220) if wide else (160, 330, 520)
    if wide:  # горизонтальный кадр: буквы мельче, отступы свои
        n = max(10, int(n * .72))
        mv = max(0, 60 - dy) if pos == "top" else max(0, 540 - int(n * .6) + dy) if pos == "middle" else max(0, 70 + dy)
    if cfg.get("top_y"):  # перетащили в редакторе
        top_y = int(H * cfg["top_y"])
    if cfg.get("sub_y"):
        al, mv = 8, int(H * cfg["sub_y"])
    label = ass_text(label)
    pic = layout_parts(cfg.get("layout", "center"))[2]
    label_style, label_color = "Top", ""
    if pic == "react" and not wide:
        if not cfg.get("sub_y") and pos not in ("top", "middle"):
            mv = max(0, 500 + dy)  # над окном чата
        label_style, label_y = "Badge", 0
    elif pic == "dual" and not wide:
        if not cfg.get("top_y"):
            top_y = cam_height(cfg) - 70  # заголовок на стыке двух кадров
        label_y, label_color = top_y + int(n * .95), "{\\1c&H005CFF8C&}"
    hn = max(10, int(n * .9))
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\n\n[V4+ Styles]\n" + st +
            f"Style: Default,{f},{int(n * k)},{pc},{sc},{oc},{bc},{bold},0,0,0,100,100,0,0,{bs},{ol},{sh},{al},60,60,{mv},1\n"
            f"Style: Top,{f},{int(n * .8)},&H0000E5FF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,8,60,60,{top_y},1\n"
            f"Style: Badge,{f},38,&H00FFFFFF,&H000000FF,&H00E0561E,&H00E0561E,-1,0,0,0,100,100,0,0,3,14,0,7,36,36,34,1\n"
            f"Style: Hook,{f},{hn},&H00FFFFFF,&H000000FF,&H00000000,&HB4000000,-1,0,0,0,100,100,0,0,3,14,0,8,70,70,{hook_y},1\n\n"
            "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n")
    lines = []
    if cfg["top_text"].strip():
        lines.append(f"Dialogue: 0,0:00:00.00,9:00:00.00,Top,,0,0,0,,{'{' + chr(92) + '1c&HFFFFFF&}' if pic == 'dual' else ''}{_fit_fs(cfg['top_text'], int(n * .8), W - 140)}{ass_text(cfg['top_text'])}")
    if label:
        lines.append(f"Dialogue: 0,0:00:00.00,9:00:00.00,{label_style},,0,0,{label_y},,{label_color}{_fit_fs(label, int(n * .8), W - 140) if label_style == 'Top' else ''}{label.upper()}")
    hook = " ".join(ass_text(hook).split())
    if hook:  # появление: выезд из 70% с прозрачности и плавное исчезновение
        hs = max(0.5, min(float(cfg.get("hook_secs", 2.5)), 10.0))
        lines.append(f"Dialogue: 2,0:00:00.00,{_ts(hs)},Hook,,0,0,0,,{{\\fad(200,300)\\fscx70\\fscy70\\t(0,250,\\fscx100\\fscy100)}}{_fit_fs(hook, hn, W - 180)}{hook.upper()}")
    hl = _bgr(cfg.get("sub_highlight_color")) if cfg.get("sub_highlight") else None
    hi = hi or set()
    efont = extras.emoji_font() if cfg.get("sub_emoji") else None
    for i in range(0, len(words), 3):
        g = words[i:i + 3]
        end = g[-1][2]
        if i + 3 < len(words):
            end = max(end, min(words[i + 3][1], end + 0.3))
        parts, prev_hi = [], False
        for j, w in enumerate(g):
            tag = ""
            if style == "karaoke":
                nxt = g[j + 1][1] if j + 1 < len(g) else end
                tag += f"\\k{max(1, int(round((nxt - w[1]) * 100)))}"
            on = hl is not None and (i + j) in hi
            if on:
                tag += f"\\1c{hl}\\2c{hl}"
            elif prev_hi:
                tag += f"\\1c{pc}\\2c{sc}"
            prev_hi = on
            t = ass_text(w[0])
            t = t.upper() if up else t
            if fit := _fit_fs(w[0], int(n * k), W - 140):  # только это слово мельче
                t = f"{fit}{t}{{\\fs{int(n * k)}}}"
            if efont and (em := extras.emoji_for(w[0])):
                t += f"{{\\fn{efont}}}{em}{{\\fn{f}}}"
            parts.append(("{" + tag + "}" if tag else "") + t)
        text = " ".join(parts)
        if style == "neon":  # слой свечения под текстом
            lines.append(f"Dialogue: 0,{_ts(g[0][1])},{_ts(end)},Default,,0,0,0,,{{\\bord14\\blur12\\1c{oc}\\3c{oc}}}" + re.sub(r"\{[^}]*\}", "", text))
        lines.append(f"Dialogue: 1,{_ts(g[0][1])},{_ts(end)},Default,,0,0,0,,{text}")
    return head + "\n".join(lines) + "\n"


def chat_ass(msgs, dur, font):
    """Окно чата поверх клипа: события ASS с последними шестью сообщениями. msgs — [секунда клипа, ник, цвет, текст]."""
    from .safe import ass_text
    msgs = sorted(msgs)
    if not msgs:
        return ""
    at = [0.0] + sorted({round(m[0], 1) for m in msgs if 0 < m[0] < dur})
    steps = [at[0]]
    for t in at[1:]:
        if t - steps[-1] >= 0.25:  # чаще окно не обновляем: строки не прочитать
            steps.append(t)
    x, y, w, h = 30, 1455, 600, 340
    out = [f"Dialogue: 3,{_ts(0)},{_ts(dur)},Default,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H201810&\\1a&H40&\\p1}}"
           f"m {x} {y} l {x + w} {y} {x + w} {y + h} {x} {y + h}{{\\p0}}",
           f"Dialogue: 4,{_ts(0)},{_ts(dur)},Default,,0,0,0,,{{\\an7\\pos({x + 18},{y + 12})\\fn{font}\\fs28\\bord0\\shad0}}"
           f"{{\\1c&H3030E0&}}● {{\\1c&HDDDDDD&}}CHAT"]
    for i, t in enumerate(steps):
        end = steps[i + 1] if i + 1 < len(steps) else dur
        for row, m in enumerate([m for m in msgs if m[0] <= t + 0.05][-6:]):
            name, text = ass_text(m[1]), ass_text(m[3])
            text = text[:max(8, 38 - len(name))]
            col = _bgr(m[2], "53A8FF")[4:]
            out.append(f"Dialogue: 4,{_ts(t)},{_ts(end)},Default,,0,0,0,,{{\\an7\\pos({x + 18},{y + 60 + row * 45})\\fn{font}\\fs30\\bord0\\shad0}}"
                       f"{{\\1c&H{col}&}}{name}: {{\\1c&HFFFFFF&}}{text}")
    return "\n".join(out) + "\n"


MORE = 20  # на сколько секунд клип можно продлить, чтобы мысль договорили


def snap_to_phrases(words, start, end, dur, cfg):
    """Подгоняет границы клипа под фразы. words — [(слово, с, по)] в секундах всего видео.
    Фраза кончается на паузе от 0.5 с или на . ? ! …  Начало сдвигается не больше чем на 3 с раньше,
    конец продлевается до конца мысли, не больше чем на MORE с (и не за длину видео). Нет слов или выключено: без изменений."""
    if not (cfg.get("snap_phrases") and words):
        return start, end
    ph, cur = [], [words[0]]
    for prev, w in zip(words, words[1:]):
        if w[1] - prev[2] >= 0.5 or prev[0].rstrip().endswith((".", "?", "!", "…")):
            ph.append((cur[0][1], cur[-1][2]))
            cur = []
        cur.append(w)
    ph.append((cur[0][1], cur[-1][2]))
    for ps, pe in ph:
        if ps + 0.05 < start < pe - 0.05 and start - ps <= 3:
            start = max(0.0, ps - 0.1)
            break
    # конец: тянем до конца мысли — длинной паузы или конца предложения с паузой, а не до ближайшего вздоха
    gaps = [(w[2], (words[i + 1][1] - w[2]) if i + 1 < len(words) else math.inf, w[0].rstrip().endswith((".", "?", "!", "…")))
            for i, w in enumerate(words)]
    stop = next((e for e, g, dot in gaps if (g >= 1.0 or dot and g >= 0.35) and e + g > end), None)
    if stop is None or stop > end + MORE:  # говорят без остановки: берём самую длинную паузу в пределах запаса
        stop = max(((g, e) for e, g, _ in gaps if end <= e <= end + MORE and g < math.inf), default=(0, None))[1]
    if stop is not None and stop > end - 0.05:
        end = min(float(dur), stop + 0.15)
    return start, end


def _samples(wav):
    """Звук для распознавания массивом: тогда faster-whisper не открывает файл библиотекой av (av 19 ломает это чтение)."""
    with wave.open(wav, "rb") as f:
        return np.frombuffer(f.readframes(f.getnframes()), np.int16).astype(np.float32) / 32768


def clip_model(cfg):
    """Модель для субтитров клипа: точная, если выбрана и уже скачана. Поиск по всему стриму идёт быстрой."""
    best = cfg.get("speech") == "best" and cfg["whisper_model"] == DEFAULTS["whisper_model"]
    return BEST_SPEECH if best and model_ready(BEST_SPEECH) else cfg["whisper_model"]


def transcribe_clip(src, a, b, cfg):
    wav = _wav(src, a, b - a)

    def words(model):
        segs, _ = _whisper(model).transcribe(_samples(wav), vad_filter=True, word_timestamps=True)
        out = []
        for s in segs:  # куски приходят по мере распознавания: двигаем шкалу
            out += [(w.word.strip(), w.start, w.end) for w in (s.words or []) if w.word.strip()]
            if cfg.get("_progress"):
                cfg["_progress"](min(s.end / max(b - a, 1), 1.0))
        return out
    try:
        model = clip_model(cfg)
        try:
            return words(model)
        except Exception:
            if model == cfg["whisper_model"]:
                raise
            return words(cfg["whisper_model"])  # не хватило памяти на точную модель
    finally:
        os.unlink(wav)


def cut_clip(src, m, out, cfg, words=None):
    """Один клип. words — слова клипа (если уже распознаны). Субтитры не вышли — клип всё равно сохраняется."""
    work = tempfile.mkdtemp()
    try:
        return _cut_clip(src, m, out, cfg, words, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)  # и при ошибке тоже, чтобы не копились временные папки


def _cut_clip(src, m, out, cfg, words, work):
    warn = []
    face = None
    if cfg["layout"] == "face":
        face = face_center(src, m["start"], m["end"])
    dur = m["end"] - m["start"]
    src = os.path.abspath(src)
    for k_ in ("filler_video", "overlay_image", "ad_file", "music_file", "intro_file", "outro_file"):
        if cfg[k_]:
            cfg = {**cfg, k_: os.path.abspath(cfg[k_])}
    for k_, what in (("music_file", "Музыка"), ("intro_file", "Начальная вставка"), ("outro_file", "Конечная вставка")):
        if cfg[k_] and not os.path.isfile(cfg[k_]):
            raise FileNotFoundError(f"{what} не найдена: {cfg[k_]}")
    # звук клипа нужен автозумам, вырезанию пауз, выделению слов и обложке
    want_x = cfg["fx_autozoom"] or cfg["cut_pauses"] or cfg["sub_highlight"] or m.get("_meta")
    x = extras.decode(src, m["start"], dur) if want_x else np.zeros(0, np.float32)
    raw = [tuple(w) for w in words] if words else []  # слова без маски мата, время клипа
    keep = None
    if cfg["cut_pauses"]:
        from . import dialog
        keep = extras.pause_keep(raw, x, dur, extras.num(cfg, "pause_min", 0.2, 2.0, 0.45),
                                 motion=(dialog.motion_curve(src, m["start"], dur), dialog.FPS))
        if keep is None:
            warn.append("паузы не вырезаны: нечего резать или клип стал бы короче 8 с")
    if m.get("cuts"):  # куски, вырезанные в редакторе
        keep = cut_out(keep or [(0.0, dur)], m["cuts"])
        if sum(e - s for s, e in keep) < 3:
            raise ValueError("После вырезания клип короче 3 секунд")
    rm = extras.Remap(keep) if keep else None
    dur2 = rm.total if rm else dur
    zooms = []
    if cfg["fx_autozoom"]:
        zooms = extras.zoom_times(x, dur)
        if rm:
            zooms = [t2 for t2 in (rm.t(t) for t in zooms) if t2 is not None and t2 + extras.ZOOM_LEN <= dur2]
    bad = []
    if raw and cfg["mask_profanity"]:
        bad = [(w[1], w[2]) for w in raw if PROFANITY.search(w[0])]
        words = [(mask_word(w[0]), w[1], w[2]) for w in raw]
    else:
        words = raw
    hi = extras.pick_highlights(words, x if x.size else None) if cfg["sub_highlight"] and words else set()
    if rm:
        words, idx = rm.words(words)
        hi = {j for j, oi in enumerate(idx) if oi in hi}
    if cfg.get("man_shots"):  # секунды исходника переводим во время готового клипа (без вырезанных пауз)
        rel = [(max(0.0, t - m["start"]), r) for t, *r in cfg["man_shots"] if t < m["end"]]
        cfg = {**cfg, "man_clip": [(sum(max(0.0, min(t, e) - s) for s, e in keep) if keep else t, *r) for t, r in rel]}
    if layout_parts(cfg["layout"])[2] == "dialog":
        from . import dialog
        boxes, cuts = dialog.plan(src, m["start"], m["end"])
        if len(boxes) < 2:
            warn.append("диалог: в кадре нашёлся только один источник, камера не переключается")
        graph = layout_graph(cfg, speaker=lambda h: dialog.graph(boxes, cuts, keep, h))
    else:
        if layout_parts(cfg["layout"])[0] and not cfg.get("cam_manual"):
            cam = find_cam(src, m["start"], dur, cfg["facecam"])
            if cam:
                cfg = {**cfg, "facecam": cam}
            else:  # без лица в верхнее окно попал бы кусок экрана
                t = set(cfg["layout"].split("+"))
                t = (t | ({"fill"} if "filler" in t else set())) - {"facecam", "filler"}
                cfg = {**cfg, "layout": "+".join(sorted(t)) or "center"}
                warn.append("вебка не найдена: клип сделан без окна вебки")
        graph = layout_graph(cfg, face)
    if cfg.get("blur_auto") and cfg.get("blur_on", True):
        try:
            from . import adfind
            if ads := adfind.find(ffmpeg_exe(), src, m["start"], dur, **NO_WINDOW):
                cfg = {**cfg, "blur_areas": (cfg.get("blur_areas") or []) + ads}
        except Exception as e:  # поиск рекламы не должен срывать нарезку
            warn.append(f"поиск рекламы не сработал: {e}")
    pre, cur = blur_prefix(cfg)
    cam, _, lay = layout_parts(cfg["layout"])
    # «Весь кадр»: чёрные полосы фильма не должны занимать место (с вебкой и ручными кадрами координаты заданы по всему кадру)
    if lay in ("blur", "movie") and not cam and not cfg.get("man_clip") and (bars := black_bars(src, m["start"], dur)):
        graph = graph.replace("[0:v]", f"[0:v]{bars},", 1)
    if pre:
        graph = pre + graph.replace("[0:v]", cur, 1)
    fx, prog = fx_chain(cfg, random.Random(out), dur2)
    W, H = extras.frame(cfg)
    graph += extras.zoom_filter(zooms, int(extras.num(cfg, "autozoom_pct", 1, 20, 8)), (W, H)) + fx + prog
    inputs = ["-ss", str(m["start"]), "-i", src]
    n = 1  # номер следующего входа ffmpeg
    if layout_parts(cfg["layout"])[1]:
        if not cfg["filler_video"]:  # свой ролик не выбран: берём нарисованный программой
            from . import filler
            cfg = {**cfg, "filler_video": filler.default_file()}
        if not os.path.isfile(cfg["filler_video"]):
            raise FileNotFoundError("Ролик-залипалка не найден: " + cfg["filler_video"])
        inputs += ["-stream_loop", "-1", "-i", cfg["filler_video"]]
        n += 1
    if cfg["overlay_image"]:  # картинка или логотип поверх кадра
        if not os.path.isfile(cfg["overlay_image"]):
            raise FileNotFoundError("Картинка не найдена: " + cfg["overlay_image"])
        pos = {"bottom": "(W-w)/2:H-h-120", "top": "(W-w)/2:120", "center": "(W-w)/2:(H-h)/2",
               "top-right": "W-w-40:40", "bottom-right": "W-w-40:H-h-120"}[cfg["overlay_pos"]]
        inputs += ["-loop", "1", "-i", cfg["overlay_image"]]
        graph += (f"[g{n}];[{n}:v]scale=1080*{cfg['overlay_size'] / 100}:-1,format=rgba[i{n}];"
                  f"[g{n}][i{n}]overlay={pos}:shortest=1")
        n += 1
    if cfg["particles"]:  # снег/искры по экрану
        from . import filler
        pv = filler.particles_file(cfg["particles"])
        inputs += ["-stream_loop", "-1", "-i", pv]
        graph += (f"[g{n}];[{n}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},format=gbrp[p{n}];[g{n}]format=gbrp[q{n}];"
                  f"[q{n}][p{n}]blend=all_mode=screen:shortest=1")
        n += 1
    # эффекты редактора: секунды исходника переводим во время готового клипа
    marks = []
    for it in cfg.get("ed_fx") or []:
        t = it["t"] - m["start"]
        if 0 <= t < dur:
            marks.append({**it, "t": sum(max(0.0, min(t, e) - s) for s, e in keep) if keep else t})
    graph += fx_marks.video(marks, (W, H))
    more, pics = fx_marks.images(marks, (W, H), n)
    inputs += more
    n += len(more) // 4
    graph += pics
    hook = ""
    if str(cfg["hook_text"]).strip():
        hook = (extras.make_title(words, "") if str(cfg["hook_text"]).strip().lower() == "auto" else str(cfg["hook_text"]).strip())[:80]
    if cfg["sub_emoji"] and not extras.emoji_font():
        warn.append("эмодзи в субтитрах пропущены: в системе нет шрифта с эмодзи")
    talk = []
    if layout_parts(cfg["layout"])[2] == "react":
        talk = [[(rm.t(x[0] - m["start"]) if rm and 0 <= x[0] - m["start"] else x[0] - m["start"]), *x[1:]] for x in m.get("chat") or []]
        talk = [x for x in talk if x[0] is not None]
    if (cfg["subtitles"] and words) or cfg["top_text"].strip() or m.get("part_label") or hook or talk:
        open(os.path.join(work, "s.ass"), "w", encoding="utf8").write(
            make_ass(words if cfg["subtitles"] and words else [], cfg, m.get("part_label", ""), hook, hi)
            + chat_ass(talk, dur2, cfg["sub_font"].replace(",", " ")))
        graph += ",ass=s.ass" + (f":fontsdir={shlex_q(cfg['font_dir'])}" if cfg["font_dir"] else "")
    stickers = fx_marks.ass(marks, (W, H), cfg.get("streamer", "") if cfg.get("nick") else "")
    if stickers:
        open(os.path.join(work, "fx.ass"), "w", encoding="utf8").write(stickers)
        graph += ",ass=fx.ass"
    if cfg.get("proxy"):  # черновик для живого просмотра в редакторе
        graph += ",scale=iw/2:ih/2"
    if rm:  # вырезание пауз: до раскладки оставляем только нужные куски
        graph = f"[0:v]select='{rm.select()}',setpts=N/FRAME_RATE/TB[cv];" + graph.replace("[0:v]", "[cv]", 1)
    music_idx = None
    if cfg["music_file"]:
        inputs += ["-stream_loop", "-1", "-i", cfg["music_file"]]
        music_idx = n
        n += 1
    bad = bad + [(q["t"], q["t"] + fx_marks.LEN["beep"]) for q in marks if q["k"] == "beep"]  # «запикать»: слово под писком глушим
    more, noises = fx_marks.sounds(marks, n)
    inputs += more
    ag = extras.audio_graph(extras.has_audio(src), dur2, keep, bad, extras.swoosh_times(zooms), cfg, music_idx, cfg["sfx"])
    if noises:
        ag = fx_marks.mix(ag or extras.audio_graph(extras.has_audio(src), dur2, keep, bad, [], {**cfg, "norm_audio": True}, music_idx, False)
                          or f"anullsrc=r=44100:cl=stereo,atrim=0:{dur2:.2f}[aout]", noises, extras.num(cfg, "fx_vol", 0.1, 3.0, 1.0))
    if ag:
        graph += "[vout];" + ag
        amap = ["-map", "[aout]"]
    else:
        graph += "[vout]"
        amap = ["-map", "0:a?"]
    r = _run([*inputs, "-t", str(dur2), "-filter_complex", graph, "-map", "[vout]", *amap,
              "-c:v", "libx264", "-preset", "veryfast", "-crf", str(cfg["crf"]), "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-y", os.path.abspath(out)], cwd=work,
             progress=cfg.get("_progress"), total=dur2, cpu=cfg.get("_cpu", False))
    shutil.rmtree(work, ignore_errors=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-400:])
    speed = max(0.75, min(1.5, float(cfg.get("speed") or 1)))
    if abs(speed - 1) > 0.01:
        extras.respeed(out, speed)
        words = [(w[0], w[1] / speed, w[2] / speed) for w in words]
    if m.get("_meta"):  # данные для заголовка, обложки и sidecar-json: считаются по готовому клипу
        try:
            m["_x"] = _finalize(src, out, m, raw, words, x, cfg, rm, warn)
        except Exception as e:
            m["_x"] = {}
            warn.append(f"метаданные не созданы: {e}")
    if cfg["intro_file"] or cfg["outro_file"]:
        extras.wrap_clip(out, cfg["intro_file"], cfg["outro_file"])
    add_ads(out, cfg)  # последней: копия без рекламы позволяет потом переставить её
    return "; ".join(warn) or None


_NO_SAVE = {"tg_token", "tg_chat", "yt_secrets", "profiles", "channels", "twitch_client", "twitch_hash",
            "yt_title", "yt_desc", "yt_tags", "caption", "delete_days", "keep_days", "update_repo", "chat_file", "skip_ranges",
            "tt_key", "tt_secret"}  # ключи не пишем в файлы рядом с клипами


def folder_nick(folder, cfg):
    """Ник по папке клипа: клипы лежат в папках стримеров. Общая папка программы ником не считается."""
    folder = os.path.abspath(folder)
    name = os.path.basename(folder)
    root = cfg.get("out_dir")
    return "" if name.lower() == "klipper" or (root and folder == os.path.abspath(root)) else name


def describe(words, cfg, scores=None):
    """(название, описание, хештеги, писал ли ИИ): пара слов по теме клипа, без ИИ из самой речи."""
    tags = extras.make_tags(cfg.get("streamer", ""), extras.frame(cfg)[1] > extras.frame(cfg)[0])
    if cfg["ai_text"] and words and _ollama_up(cfg):
        got = extras.ai_improve(extras._text(words), cfg, scores)
        if got:
            return (*got, tags, True)
    title = extras.make_title(words)
    return title, title, tags, False


def ai_meta(clip, meta, cfg):
    """Название и текст для уже нарезанного клипа. Нет слов в sidecar: распознаёт речь самого клипа."""
    words, nick = [], ""
    try:
        d = json.load(open(meta, encoding="utf8"))
        nick = d.get("streamer") or ""
        words = [(w["w"], w["s"], w["e"]) for w in d.get("words") or []]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    words = words or transcribe_clip(clip, 0, duration(clip), cfg)
    if not words:
        raise RuntimeError("В клипе не слышно речи: название придумать не из чего")
    cfg = {**cfg, "streamer": nick or folder_nick(os.path.dirname(os.path.abspath(clip)), cfg)}
    title, desc, tags, ai = describe(words, cfg)
    if meta:
        _patch_meta(meta, title=title, description=desc, tags=tags)
    return {"title": title, "description": desc, "tags": tags, "ai": ai}


def meta_path_for(out):
    return os.path.splitext(out)[0] + ".klipper.json"


def measure(x, src):
    """Динамика (как часто меняется громкость) и качество (разрешение записи, перегруз звука), 1–10. Считаются без ИИ."""
    res = {}
    try:
        if x.size:
            fr = extras.frame_rms(x, 0.5)
            jump = float(np.abs(np.diff(fr)).mean() / (fr.mean() + 1e-6)) if fr.size > 1 else 0.0
            res["dynamics"] = int(max(1, min(10, round(1 + jump * 18))))
        side = min(extras.clip_size(src))
        clipped = float((np.abs(x) > 0.99).mean()) if x.size else 0.0
        q = 10 if side >= 1080 else 8 if side >= 720 else 5 if side >= 480 else 3
        res["quality"] = max(1, q - (2 if clipped > 0.005 else 0))
    except Exception:
        pass
    return res


def _finalize(src, out, m, raw, words, x, cfg, rm, warn):
    """Заголовок, описание, теги, обложка, srt и sidecar-json клипа. words — слова на времени готового клипа."""
    from .safe import write_json
    base = os.path.splitext(out)[0]
    scores = measure(x, src)
    if words and cfg["ai_text"]:
        cfg = {**cfg, "_screen": screen_text(src, (m["start"] + m["end"]) / 2, cfg)}
    title, desc, tags, _ = (*m["_keep"], False) if m.get("_keep") else describe(words, cfg, scores)  # правка не переименовывает клип
    res = {"scores": scores, "title": title, "description": desc, "tags": tags, "thumb": "", "srt": "",
           "meta": meta_path_for(out)}
    peak = 0.0
    if x.size:
        fr = extras.frame_rms(x, 0.1)
        peak = float(fr.argmax() * 0.1) if fr.size else 0.0
        peak = (rm.t(peak) or 0.0) if rm else peak
    try:
        res["thumb"] = extras.make_thumb(out, base + ".jpg", title, peak, cfg)
    except Exception as e:
        warn.append(f"обложка не создана: {e}")
    if cfg["export_srt"] and words:
        lead = duration(cfg["intro_file"]) if cfg["intro_file"] else 0.0
        res["srt"] = extras.write_srt(words, base + ".srt", lead)
    st = m["start"]
    write_json(res["meta"], {
        "source": src, "chat": m.get("chat") or [], "cuts": [[st + a, st + b] for a, b in m.get("cuts") or []], "streamer": cfg.get("streamer", ""), "start": st, "end": m["end"], "peak": m.get("peak"), "score": m.get("score"), "layout": cfg["layout"],
        "words": [{"w": w[0], "s": round(st + w[1], 3), "e": round(st + w[2], 3)} for w in raw],
        "title": title, "description": desc, "tags": res["tags"], "scores": scores,
        "cfg": {k: v for k, v in cfg.items() if (k in DEFAULTS or k == "banners") and k not in _NO_SAVE}})
    os.chmod(res["meta"], 0o600)
    return res


CLEAN = "_без_рекламы"  # копии клипов без рекламы, удаляются вместе с клипом
AD_TIMES = ("start", "middle", "late")


def clean_copy(clip):
    return os.path.join(os.path.dirname(os.path.abspath(clip)), CLEAN, os.path.basename(clip))


def pick_ad(cfg, when, file="", pause=None, scale=None):
    """Настройки с выбором пользователя: когда показать рекламу и, если указан, другой файл."""
    if when == "none":
        return {**cfg, "ad_file": "", "banners": [], "ad_time": ""}
    out = {**cfg, "ad_time": when if when in AD_TIMES else "", "ad_pause": "" if pause is None else "yes" if pause else "no"}
    if isinstance(scale, (int, float)) and math.isfinite(scale):  # размер рекламы, % от обычного
        out["ad_scale"] = int(max(30, min(200, scale)))
    if file:
        if file.lower().endswith(extras.IMG_EXT):
            out.update(ad_file="", banners=[{"file": file, "mode": "over", "size": 60, "pos": "bottom", "dur": 5}])
        else:
            out.update(ad_file=file, banners=[])
    return out


def _fit(at, file, total):
    """Сдвигает начало раньше, чтобы ролик успел доиграть до конца клипа."""
    if file.lower().endswith(extras.IMG_EXT) or not os.path.isfile(file):
        return at
    return max(0.0, min(at, total - duration(file)))


def missing_ads(cfg):
    """Файлы рекламы из настроек, которых на диске уже нет (переместили, переименовали, удалили)."""
    files = [cfg.get("ad_file")] + [b["file"] for b in extras.clean_banners(cfg.get("banners"))]
    return [f for f in files if f and not os.path.isfile(f)]


def _put_ads(clip, cfg):
    gone = set(missing_ads(cfg))  # нет файла — клип выходит без этой рекламы, а не пропадает
    banners = [b for b in extras.clean_banners(cfg.get("banners")) if b["file"] not in gone]
    if cfg["ad_file"] in gone:
        cfg = {**cfg, "ad_file": ""}
    pause = {"yes": True, "no": False}.get(cfg.get("ad_pause"))
    if pause is not None:  # баннер «по кругу» идёт весь клип, ставить на паузу ради него нечего
        banners = [b if b.get("loop") else {**b, "mode": "stop" if pause else "over"} for b in banners]
    scale = cfg.get("ad_scale") or 100
    xy = cfg.get("ad_xy") or []
    banners = [{**b, "scale": scale, "xy": xy} for b in banners]
    at, exact, dur = None, float(cfg.get("ad_at", -1)), float(cfg.get("ad_dur") or 0)
    if dur > 0:
        banners = [{**b, "dur": dur} for b in banners]
    if exact >= 0 or cfg.get("ad_time") in AD_TIMES:
        total = duration(clip)
        at = min(exact, total - 0.5) if exact >= 0 else {"start": min(3.0, total / 2), "middle": total / 2, "late": total * 0.8}[cfg["ad_time"]]
        # баннер «по кругу» идёт весь клип, время ему не нужно
        banners = [b if b.get("loop") else
                   {**b, "at": at if b.get("mode") == "stop" else _fit(at, b["file"], total), "until": 0} for b in banners]
    if cfg["ad_file"]:
        insert_ad(clip, cfg["ad_file"], cfg["ad_when"] if at is None else at, pause, scale, xy)
    if banners:
        extras.apply_banners(clip, banners)


def add_ads(clip, cfg):
    if cfg["ad_file"] or cfg.get("banners"):
        keep = clean_copy(clip)
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        shutil.copy2(clip, keep)
        _put_ads(clip, cfg)


def redo_ads(clip, cfg):
    """Ставит рекламу в готовый клип заново (без рекламы в настройках — убирает). Ошибка клип не портит."""
    use_device(cfg)
    keep = clean_copy(clip)
    if not os.path.isfile(keep):
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        shutil.copy2(clip, keep)
    tmp = keep + ".new.mp4"
    try:
        shutil.copyfile(keep, tmp)
        _put_ads(tmp, cfg)
        shutil.copystat(keep, tmp)  # срок хранения считается от нарезки, не от вставки рекламы
        os.replace(tmp, clip)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def insert_ad(clip, ad, when="middle", pause=None, scale=100, xy=None):
    """Вставляет свой рекламный ролик в клип: в середину, в конец или на секунде N."""
    if not os.path.isfile(ad):
        raise FileNotFoundError("Реклама не найдена: " + ad)
    total = duration(clip)
    t = total / 2 if when == "middle" else total if when == "end" else min(float(when), total)
    keyed = extras.alpha_info(ad)[0] or extras.green_screen(ad)
    if pause is None:
        pause = not keyed  # прозрачный или зелёный фон по умолчанию идёт поверх, обычный ролик вставляется
    if keyed or not pause or scale != 100 or xy:  # поверх идущего видео или поверх стоп-кадра (так же с другим размером)
        w, h = extras.clip_size(clip)
        if not pause:
            t = max(0.0, min(t, total - duration(ad)))  # чтобы реклама успела доиграть
        extras.apply_banners(clip, [{"file": ad, "mode": "stop" if pause else "over", "size": 56 if w > h else 100,
                                     "pos": "center", "at": t, "scale": scale, "xy": xy}])
        return
    has_a = "Audio:" in subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", ad], capture_output=True, text=True, encoding="utf8", errors="replace",
                                       **NO_WINDOW).stderr
    fmt = "aformat=sample_rates=44100:channel_layouts=stereo"
    adur = duration(ad)
    a2 = f"[1:a]{fmt},asetpts=PTS-STARTPTS[a2];" if has_a else f"anullsrc=r=44100:cl=stereo,atrim=0:{adur:.2f}[a2];"
    W, H = extras.clip_size(clip)
    g = (f"[0:v]trim=0:{t:.3f},setpts=PTS-STARTPTS[v1];[0:a]{fmt},atrim=0:{t:.3f},asetpts=PTS-STARTPTS[a1];"
         f"[1:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30,setsar=1,setpts=PTS-STARTPTS[v2];{a2}")
    seq = "[v1][a1][v2][a2]"
    cnt = 2
    if t < total - 0.1:
        g += (f"[0:v]trim={t:.3f},setpts=PTS-STARTPTS[v3];[0:a]{fmt},atrim={t:.3f},asetpts=PTS-STARTPTS[a3];")
        seq += "[v3][a3]"
        cnt = 3
    tmp = clip + ".ad.mp4"
    clip_a = "Audio:" in subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", clip], capture_output=True, text=True, encoding="utf8", errors="replace",
                                        **NO_WINDOW).stderr
    sil = [] if clip_a else ["-f", "lavfi", "-t", f"{total:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
    if not clip_a:
        g = g.replace("[0:a]", "[2:a]")
    r = _run(["-i", clip, "-i", ad, *sil, "-filter_complex", g + f"{seq}concat=n={cnt}:v=1:a=1[vo][ao]", "-map", "[vo]",
              "-map", "[ao]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-y", tmp])
    if r.returncode:
        raise RuntimeError("реклама не вставилась: " + r.stderr.strip()[-300:])
    os.replace(tmp, clip)


def test_render(src, cfg, t, out, seconds=6):
    """Быстрый пробный клип с текущими настройками, чтобы посмотреть оформление."""
    cfg = shape({**DEFAULTS, **cfg, "crf": 30})
    use_device(cfg)
    d_ = duration(src)
    t = max(0.0, min(float(t), d_ - seconds))  # у короткого видео начинаем с начала
    m = {"start": t, "end": min(t + seconds, d_), "part_label": part_label(cfg, 1, 1)}
    words = None
    if cfg["subtitles"] or cfg["mask_profanity"]:
        try:
            words = transcribe_clip(src, m["start"], m["end"], cfg)
        except Exception:
            pass
    cut_clip(src, m, out, cfg, words)
    return out


SAMPLE_WORDS = [("ВОТ", 0.0, 0.4), ("ТАК", 0.4, 0.8), ("БУДУТ", 0.8, 1.3), ("ВЫГЛЯДЕТЬ", 1.3, 1.9), ("СУБТИТРЫ", 1.9, 2.4)]


def sample_video():
    """Запасное видео для предпросмотра, когда своего файла ещё нет."""
    p = os.path.join(os.path.expanduser("~"), ".klipper_sample.mp4")
    if not os.path.isfile(p):
        subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=1920x1080:r=25:d=8", "-f", "lavfi", "-i", "sine=f=300:d=8", "-shortest",
                        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", p], check=True, **NO_WINDOW)
    return p


SAMPLE_STREAMER = "bratishkinoff"
SAMPLE_FMT = "bv*[height<=720]+ba/b[height<=720]/b"


def stream_sample(source):
    """(путь, ссылка) образца для предпросмотра: отрывок стрима из вставленной ссылки, иначе bratishkinoff."""
    link = source if re.match(r"https?://", source or "") else SAMPLE_STREAMER
    key = hashlib.md5(link.encode("utf8", "replace")).hexdigest()[:8]
    return os.path.join(os.path.expanduser("~"), f".klipper_sample_{key}.mp4"), link


def _sample_candidates(link):
    """Откуда взять отрывок: (адрес, отрезки; None — ролик целиком). У Twitch сначала клипы: они открыты всем
    и маленькие, а записи бывают только для подписчиков. Если канал из ссылки не отдаёт ничего, берём bratishkinoff."""
    from . import watcher
    if re.search(r"/videos/\d+|watch\?v=|youtu\.be/|/shorts/", link):
        yield link, [(600, 610), (0, 10)]
    else:
        kind, url = watcher.kind(link)
        tabs = ["clips?range=all", "videos?filter=archives&sort=time"] if kind == "tw" else ["streams", "videos"]
        for tab in tabs:
            try:
                found = watcher.latest(url, tab)[:3]
            except Exception as e:
                yield e, None
                continue
            for _, u, dur in found:
                if tab.startswith("clips"):
                    yield u, [None]
                else:
                    a = int((dur or 0) * .4)
                    yield u, [(a, a + 10)]
    if link != SAMPLE_STREAMER:
        yield from _sample_candidates(SAMPLE_STREAMER)


def fetch_sample(path, link):
    """Качает отрывок стрима. Берёт тот, где видно лицо: стример не всегда в кадре. Неудачные пропускает."""
    from . import dialog
    tmp = path + ".part.d"
    best, error, got_n = None, None, 0
    try:
        for url, spots in _sample_candidates(link):
            if isinstance(url, Exception):
                error = url
                continue
            for part in spots:
                try:
                    got = download(url, tmp, name=str(got_n), fmt=SAMPLE_FMT, part=part)
                    got_n += 1
                    best = best or got
                    face = dialog.faces(got, 0, min(10, duration(got)))
                except Exception as e:
                    error = e
                    continue
                if face:
                    best = got
                    break
            else:
                if got_n < 4:  # без лица пробуем ещё несколько, потом берём что есть
                    continue
            break
        if not best:
            raise RuntimeError(str(error or "у канала нет открытых записей и клипов"))
        os.replace(best, path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def preview(src, cfg, out_jpg):
    """Один кадр с текущим оформлением (без распознавания речи: субтитры показываются на примерных словах)."""
    video = out_jpg.endswith(".mp4")  # видео: 6 секунд с рекламой, как в готовом клипе
    cfg = shape({**DEFAULTS, **cfg, "crf": 30 if video else 38})
    if not (src and os.path.isfile(src)):
        src = sample_video()
    d = duration(src)
    t = 0.0 if d < 8 else min(30.0, d * 0.3)
    m = {"start": t, "end": min(t + (6 if video else 2.4), d), "part_label": part_label(cfg, 1, 3)}
    words = [(w, s + k * 2.6, e + k * 2.6) for k in range(3 if video else 1) for w, s, e in SAMPLE_WORDS
             if e + k * 2.6 <= m["end"] - t] if cfg["subtitles"] else None
    if video:
        ad = cfg["ad_file"] if os.path.isfile(cfg["ad_file"] or "") else ""
        cut_clip(src, m, out_jpg, {**cfg, "ad_file": ad, "intro_file": "", "outro_file": "", "music_file": "",
                                   "cut_pauses": False}, words)
        return out_jpg
    tmp = out_jpg + ".mp4"
    try:
        cut_clip(src, m, tmp, {**cfg, "ad_file": ""}, words)
        at = max(0.0, min(0.9, duration(tmp) - 0.2))  # у очень короткого видео кадр берём раньше
        subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-ss", str(at), "-i", tmp,
                        "-frames:v", "1", "-q:v", "4", out_jpg], check=True, **NO_WINDOW)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return out_jpg


def shlex_q(p):
    return "'" + p.replace("\\", "/").replace(":", "\\:").replace("'", "") + "'"


# ---------- загрузка ----------

def download_note(d):
    s = f"Скачано {int(d.get('downloaded_bytes') or 0) >> 20} МБ"
    total = d.get("total_bytes") or d.get("total_bytes_estimate")
    if total:
        s += f" из {'' if d.get('total_bytes') else '~'}{int(total) >> 20}"
    if d.get("speed"):
        s += f" · {d['speed'] / 1048576:.1f} МБ/с"
    return s


VIDEO_FMT = "bv*[height<=1080]+ba/b[height<=1080]/b"
WHO = {}  # скачанный файл → ник автора, для хештега
PART_PAD = 90  # запас до и после момента: подгонка границ по фразам и правка клипа в редакторе


NET_ERR = re.compile(r"Failed to resolve|getaddrinfo|timed out|Connection ?(reset|aborted|refused|error)|"
                     r"RemoteDisconnected|TransportError|SSL|10054|10060|11001|Unable to find the server|"
                     # ffmpeg в Windows отдаёт код сети без знака: 4294957242 = -10054 (соединение разорвано)
                     r"code (429495723[56]|429495724[23]|4294956295)|"
                     r"Connection was reset|curl: \((7|28|35|52|56)\)", re.I)  # так пишет соединение «как из браузера»
# адрес не нашёлся или защищённое соединение не открылось: запрос не дошёл до сайта, повтор не задвоит ролик
NO_DNS = re.compile(r"Unable to find the server|getaddrinfo|Failed to resolve|11001|handshake operation timed out", re.I)
NET_WAIT = (5, 15, 30)  # паузы между повторами, секунды


def online(call, log=None, cancel=None):
    """Повторяет call при сбое сети; если сеть так и не появилась, объясняет это по-русски."""
    for wait in (*NET_WAIT, None):
        try:
            return call()
        except Exception as e:
            if cancel and cancel.is_set():  # yt-dlp заворачивает нашу остановку в свою ошибку
                raise InterruptedError
            if not NET_ERR.search(str(e)):
                raise
            if wait is None:
                host = re.search(r"host='([^']+)'", str(e))
                raise ValueError(f"Нет связи с {host[1] if host else 'сайтом'}. Проверь интернет: открывается ли сайт "
                                 "в браузере, и переключи VPN (VPN-расширение браузера на программу не действует). "
                                 f"Потом запусти нарезку ещё раз. Ответ сети: {safe.redact(e)[:250]}") from e
            if log:
                log(f"Нет связи, пробую ещё раз через {wait} с…")
            if cancel and cancel.wait(wait):
                raise InterruptedError
            if not cancel:
                time.sleep(wait)


# оборвавшаяся связь: ffmpeg иначе ждёт данные бесконечно. 60 с тишины — ошибка, дальше обычные повторы
NO_HANG = ["-rw_timeout", "60000000", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "10"]


def download(url, folder, progress=None, log=None, fmt=VIDEO_FMT, name="%(id)s", part=None, cancel=None, from_start=False):
    """part=(с, по): скачать только этот отрезок видео (ffmpeg берёт из потока нужные куски)."""
    from yt_dlp import YoutubeDL
    from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor

    # параметр ffmpeg_location не доходит до проверки перед скачиванием отрезка, только эта переменная
    FFmpegPostProcessor._ffmpeg_location.set(ffmpeg_exe())
    said = [0.0]

    def hook(d):
        if cancel and cancel.is_set():
            raise InterruptedError
        if log and d.get("status") == "downloading" and time.time() - said[0] >= 2:  # живая строка: что качается прямо сейчас
            said[0] = time.time()
            log(download_note(d))
        if progress and d.get("status") == "downloading":
            t = d.get("total_bytes") or d.get("total_bytes_estimate")
            if t:
                progress(min(1.0, d["downloaded_bytes"] / t))
            elif d.get("fragment_count"):  # Twitch/HLS: размер заранее неизвестен
                progress((d.get("fragment_index") or 0) / d["fragment_count"])

    opts = {"format": fmt, "merge_output_format": "mp4",
            "outtmpl": os.path.join(folder, name + ".%(ext)s"), "ffmpeg_location": ffmpeg_exe(),
            "progress_hooks": [hook], "quiet": True, "noprogress": True,
            "noplaylist": True, "max_filesize": 30 * 1024 ** 3, "js_runtimes": js_runtimes()}
    # у записи идущего эфира ffmpeg без этого начал бы с конца плейлиста
    ffin = NO_HANG + (["-live_start_index", "0"] if from_start else [])
    if part:
        from yt_dlp.utils import download_range_func
        # точные границы: иначе кусок начинается с ближайшего ключевого кадра и время съезжает
        opts.update(download_ranges=download_range_func(None, [part]), force_keyframes_at_cuts=True,
                    external_downloader_args={"ffmpeg_i": ffin})  # иначе ffmpeg может ждать вечно
    def get(way):
        extra = {}
        if way:  # добавки: повторы после обрыва
            extra = {"socket_timeout": 60, "retries": 5, "fragment_retries": 10,
                     "external_downloader_args": {"ffmpeg_i": ffin},
                     "retry_sleep_functions": {k: lambda n: min(2 ** n, 15) for k in ("http", "fragment")}}
        if way == 2:  # и соединение «как из браузера Chrome»
            from yt_dlp.networking.impersonate import ImpersonateTarget
            extra["impersonate"] = ImpersonateTarget.from_str("chrome")
        with YoutubeDL({**opts, **extra}) as y:
            info = y.extract_info(url, download=True)
            path = y.prepare_filename(info)
            return info, path if os.path.exists(path) else os.path.splitext(path)[0] + ".mp4"

    def attempt():
        """Сначала обычное скачивание, как в 1.10.0; добавки — только если связь оборвалась."""
        ways = [0, 1, 2] if importlib.util.find_spec("curl_cffi") else [0, 1]
        for way in ways:
            try:
                return get(way)
            except Exception as e:
                if (cancel and cancel.is_set()) or way == ways[-1] or not NET_ERR.search(str(e)):
                    raise
                if log:
                    log("Соединение обрывается, пробую другим способом…")

    info, path = online(attempt, log, cancel)
    nick = str(info.get("uploader_id") or "")
    if not nick or re.match(r"UC[\w-]{22}$", nick):  # у YouTube это служебный номер канала
        nick = str(info.get("uploader") or "")
    WHO[os.path.abspath(path)] = nick
    return path


def _chat_times(url, dur, cfg, log, cancel, progress, texts=None):
    """Времена сообщений чата или [] (тогда ищем только по звуку)."""
    try:
        if cfg["chat_file"]:
            return chat.load_json(cfg["chat_file"], texts)
        vid = chat.vod_id(url)
        if cfg["use_chat"] and vid:
            log("Качаю чат стрима…")
            said = [-1]

            def step(f):
                progress(0.4 + f * 0.05)
                if (m := int(f * dur // 60)) != said[0]:
                    said[0] = m
                    log(f"Чат скачивается: {m}-я минута из {int(dur // 60)}")
            return chat.fetch(vid, dur, cancel, step,
                              cfg.get("twitch_client") or None, cfg.get("twitch_hash") or None, log, texts)
    except InterruptedError:
        raise
    except Exception as e:
        log(f"Чат недоступен ({e}), ищу только по звуку")
    return []


def drop_temps(files):
    for f in set(files):
        try:
            os.remove(f)
        except OSError:
            continue  # уже нет или открыт в плеере
        parent = os.path.dirname(f)
        if os.path.basename(parent) == "_отрезки" and not os.listdir(parent):
            os.rmdir(parent)


def keep_reserve(src, m, clip, meta, stream):
    """Скачанное после нарезки удаляется, поэтому кладём рядом с клипом кусок с запасом для редактора."""
    folder = os.path.join(os.path.dirname(os.path.abspath(clip)), "_запас")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, os.path.splitext(os.path.basename(clip))[0] + ".src.mp4")  # имя не совпадает с клипом
    off = 0.0
    if os.path.exists(dest):
        os.remove(dest)
    if stream:  # отрезок стрима уже с запасом
        try:
            os.link(src, dest)
        except OSError:
            shutil.copyfile(src, dest)
    else:
        off = max(0.0, m["start"] - PART_PAD)
        r = _run(["-ss", str(off), "-i", src, "-t", str(m["end"] + PART_PAD - off), "-map", "0:v:0", "-map", "0:a:0?",
                  "-c", "copy", "-y", dest])
        if r.returncode:
            raise RuntimeError(r.stderr.strip()[-200:])
    d = json.load(open(meta, encoding="utf8"))
    d["source"] = dest
    for k in ("start", "end", "peak"):
        if d.get(k) is not None:
            d[k] -= off
    for w in d.get("words") or []:
        w["s"], w["e"] = round(w["s"] - off, 3), round(w["e"] - off, 3)
    d["cuts"] = [[a - off, b - off] for a, b in d.get("cuts") or []]
    safe.write_json(meta, d)


def cut_out(keep, cuts):
    """Из оставляемых кусков убирает вырезанные пользователем."""
    for a, b in cuts:
        keep = [p for s, e in keep for p in ((s, min(e, a)), (max(s, b), e)) if p[1] - p[0] > 0.05]
    return keep


# ---------- весь процесс ----------

def split_parts(total, cfg):
    cfg = {**cfg, "part_len": max(10, cfg["part_len"]), "parts_n": max(1, cfg["parts_n"])}
    n = cfg["parts_n"] if cfg["part_by"] == "count" else int(total // cfg["part_len"]) + 1
    L = total / cfg["parts_n"] if cfg["part_by"] == "count" else cfg["part_len"]
    parts = [(i * L, min((i + 1) * L, total)) for i in range(min(n, 200))]
    return [(a, b) for a, b in parts if b - a >= 10]


def rate(moments, ref, floor=None):
    """Оценка 1–10: сила момента относительно самого яркого места видео, но не ниже порога «яркого» момента
    (rating_ref), чтобы в слабом видео не было десяток."""
    ref = max(float(ref), DEFAULTS["rating_ref"] if floor is None else float(floor))
    for m in moments:
        m["rating"] = int(min(10, max(1, round(1 + 9 * m["score"] / ref))))
        m["label"] = "В Shorts" if m["rating"] >= 8 else "Можно" if m["rating"] >= 5 else "Проходная"


def _patch_meta(path, **kw):
    if not path or not os.path.isfile(path):
        return
    try:
        from .safe import write_json
        d = json.load(open(path, encoding="utf8"))
        d.update(kw)
        write_json(path, d)
    except (OSError, ValueError):
        pass


def _ollama_up(cfg):
    """Ollama отвечает; если установлена, но не запущена, запускаем."""
    if extras.ollama_ready(cfg):
        return True
    try:
        from . import aisetup
        if aisetup.find_exe():
            aisetup.start_server()
    except Exception:
        return False
    return extras.ollama_ready(cfg)


def llm_model(cfg):
    """Модель ИИ для этой нарезки. Выбранную пользователем не трогаем; обычную заменяем на сильную, если ПК тянет и она скачана."""
    from . import aisetup
    m = str(cfg.get("ollama_model") or aisetup.MODEL)
    if m == aisetup.MODEL and cfg.get("device") != "cpu":
        best = aisetup.best_model()
        if best != m and aisetup.has_model(best):
            return best
    return m


def _model_ok(cfg):
    from . import aisetup
    return aisetup.has_model(str(cfg.get("ollama_model") or aisetup.MODEL))


def _ai_order(cand):
    top = max((m["score"] for m in cand), default=0) or 1
    cand.sort(key=lambda m: -(0.6 * (m.get("ai") or 5) / 10 + 0.4 * m["score"] / top))


def screen_text(src, t, cfg):
    """Что на экране в момент t. Только когда модель со зрением включена для этой нарезки."""
    if not cfg.get("vision"):
        return ""
    jpg = subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-ss", str(max(0.0, t)), "-i", src, "-frames:v", "1",
                          "-vf", "scale=640:-2", "-f", "mjpeg", "-"], capture_output=True, **NO_WINDOW).stdout
    return extras.see(jpg, cfg)


def _ai_rerank(cand, source, cfg, dur, log, cancel, progress=None):
    """ИИ (локальная Ollama) читает речь вокруг каждого кандидата и переставляет их: 60% оценка ИИ, 40% звук.
    Два сбоя подряд или 15 минут: останавливаемся и оставляем выбор по звуку."""
    screens = {}
    if cfg.get("vision"):  # сначала все кадры, потом все тексты: иначе модели перезагружаются на каждом моменте
        log("ИИ смотрит, что на экране…")
        for i, m in enumerate(cand):
            if cancel and cancel.is_set():
                raise InterruptedError
            screens[i] = screen_text(source, m.get("peak", m["start"]), cfg)
    t0, miss = time.time(), 0
    for i, m in enumerate(cand, 1):
        if cancel and cancel.is_set():
            raise InterruptedError
        if miss >= 2 or time.time() - t0 > 900:
            break
        log(f"ИИ читает момент {i}/{len(cand)}…")
        if progress:
            progress(0.45 + 0.2 * i / len(cand))
        try:
            raw = transcribe_clip(source, max(0.0, m["start"]), min(dur, m["end"]), cfg)
            seen = screens.get(i - 1)
            m["ai"] = extras.ai_rate(" ".join(w for w, _, _ in raw) + (f"\nНа экране: {seen}" if seen else ""), cfg)
        except Exception:
            m["ai"] = None
        miss = miss + 1 if m["ai"] is None else 0
    if not any(m.get("ai") for m in cand):
        log("ИИ не смог оценить моменты: оставляю выбор по звуку")
        return
    _ai_order(cand)


def _hook_bonus(cand, rms, source, cfg, off, dur, texts):
    """Мягкий бонус (до +15% к score) моментам с сильным началом: громкие первые 3 с, вопрос/число/«секрет»…
    Список сортируется заново; оценка 1–10 считается позже от самого яркого."""
    for c in cand:
        i = int(c["start"] - off)
        seg = rms[max(0, i): max(0, i) + 12] if rms.size else []
        words = None
        if texts:
            try:
                words = [(w, s_, e_) for w, s_, e_ in transcribe_clip(source, c["start"], min(dur, c["start"] + 3.5), cfg)]
            except Exception:
                pass
        c["score"] = round(c["score"] * (1 + 0.15 * extras.hook_strength(seg, words)), 2)
    cand.sort(key=lambda c: -c["score"])


def _used_path(out_dir, name):
    return os.path.join(out_dir, f"{name}_used.json")


def shape(cfg):
    """Обычные видео и подборка: кадр 16:9 и свои длины моментов."""
    f = cfg.get("video_format") or "shorts"
    if f == "shorts":
        return cfg
    if f == "compilation" and cfg["mode"] == "parts":
        f = "video"
    c = {**cfg, "video_format": f, "layout": "wide"}
    if cfg["mode"] == "parts":
        return c
    if f == "video":
        sec = int(extras.num(cfg, "video_min", 1, 9, 3) * 60)
        c.update(clips=int(extras.num(cfg, "video_n", 1, 20, 3)), pre=int(sec * .65), post=sec - int(sec * .65),
                 min_gap=sec + 30, len_min=0)
    else:  # подборка: моменты около 50 с
        c.update(clips=math.ceil(extras.num(cfg, "comp_min", 3, 30, 10) * 60 / 50), pre=30, post=20, min_gap=60, len_min=0)
    return c


def compile_video(done, said, name, out_dir, cfg, log):
    """Склеивает моменты по порядку в одно видео; реклама, баннеры и заставки кладутся на него один раз."""
    done = sorted(done, key=lambda c: c["start"])
    seg_dir = os.path.dirname(done[0]["file"])
    words, t = [], 0.0
    for c in done:
        words += [(w, s + t, e + t) for w, s, e in said.get(c["file"]) or []]
        t += duration(c["file"])
    lst = os.path.join(seg_dir, "list.txt")
    with open(lst, "w", encoding="utf8") as f:
        f.writelines(f"file '{os.path.basename(c['file'])}'\n" for c in done)
    out = free_name(out_dir, name, 1)
    log(f"Склеиваю подборку из {len(done)} моментов…")
    try:
        r = _run(["-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "-movflags", "+faststart", "-y",
                  os.path.abspath(out)], cwd=seg_dir)
        if r.returncode:
            raise RuntimeError("подборка не склеилась: " + r.stderr.strip()[-300:])
    finally:
        for p in [lst] + [c["file"] for c in done]:
            if os.path.exists(p):
                os.remove(p)
    if cfg["intro_file"] or cfg["outro_file"]:
        extras.wrap_clip(out, cfg["intro_file"], cfg["outro_file"])
    add_ads(out, cfg)
    m = {"peak": None, "start": 0, "end": duration(out), "score": max(c["score"] for c in done)}
    x = _finalize("", out, m, words, words, np.zeros(0, np.float32), cfg, None, [])
    best = max(done, key=lambda c: c["rating"])
    warn = "; ".join(sorted({c["warn"] for c in done if c.get("warn")})) or None
    return [{**m, "file": out, "warn": warn, "rating": best["rating"], "label": best["label"], **x}]


@contextlib.contextmanager
def keep_awake():
    """Пока идёт нарезка, компьютер не засыпает (экран гаснуть может). Не вышло — режем как обычно."""
    mac = None
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # CONTINUOUS | SYSTEM_REQUIRED, на этот поток
        elif sys.platform == "darwin":
            mac = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    except OSError:
        pass
    try:
        yield
    finally:
        if sys.platform == "win32":
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        elif mac:
            mac.terminate()


@keep_awake()
def run(source, out_dir, cfg, log, progress, cancel):
    """source — путь к файлу или ссылка. Возвращает список готовых клипов (лучшие первыми)."""
    cfg = shape({**DEFAULTS, **cfg})
    use_device(cfg)
    os.makedirs(out_dir, exist_ok=True)
    from . import aisetup
    want_llm = str(cfg["ollama_model"] or aisetup.MODEL)
    cfg["ollama_model"] = llm_model(cfg)
    if (cfg["ai_pick"] or cfg["ai_text"]) and want_llm == aisetup.MODEL and cfg["device"] != "cpu" \
            and cfg["ollama_model"] != aisetup.best_model() and aisetup.has_model(aisetup.MODEL):  # ИИ стоит, а сильной модели ещё нет
        log("Для мощной видеокарты в фоне качается ИИ посильнее (4,7 ГБ), заработает со следующей нарезки")
        aisetup.pull_later(aisetup.best_model())
    cfg["vision"] = False
    if (cfg["ai_pick"] or cfg["ai_text"]) and cfg["device"] != "cpu" and aisetup.best_model() == aisetup.STRONG:
        cfg["vision"] = aisetup.has_model(aisetup.VISION)
        if not cfg["vision"] and aisetup.has_model(aisetup.MODEL):
            log("В фоне качается ИИ, который видит картинку (3,2 ГБ), заработает в одной из следующих нарезок")
            aisetup.pull_later(aisetup.VISION)
    if os.path.isdir(source):  # папка с сериями или видео: режем каждый файл по очереди
        vids = sorted(f for f in os.listdir(source) if f.lower().endswith((".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts")))
        if not vids:
            raise RuntimeError("В папке нет видеофайлов")
        allc = []
        env = {}
        if cfg["skip_intro"] and len(vids) > 1:
            log("Ищу заставки и повторы между сериями (первые 10 минут)…")
            for f in vids:
                env[f] = audio_energy(os.path.join(source, f), 0, 600, cancel)
        for i, f in enumerate(vids):
            log(f"Файл {i + 1}/{len(vids)}: {f}")
            skip = []
            if env:
                other = vids[i + 1] if i + 1 < len(vids) else vids[i - 1]
                skip = common_ranges(env[f], env[other])
                if skip:
                    log("Не режу повторяющиеся места: " + ", ".join(f"{a}–{b} с" for a, b in skip))
            try:
                allc += run(os.path.join(source, f), out_dir, {**cfg, "skip_ranges": skip}, log,
                            lambda p, i=i: progress((i + p) / len(vids)), cancel)
            except RuntimeError as e:  # в одном файле ничего не нашлось — идём дальше
                log(f"{f}: {e}")
        if not allc:
            raise RuntimeError("Из папки ничего не нарезалось")
        return sorted(allc, key=lambda c: -c["rating"])
    seen, outer = [0.0], progress

    def progress(f):
        seen[0] = max(seen[0], f)
        outer(f)
    url = source
    temps = []  # скачанное программой: после удачной нарезки удаляется. Свои файлы пользователя сюда не попадают
    stream = False  # True: скачан только звук, видео берём отрезками
    piece = cfg.get("_part") if re.match(r"https?://", source) else None
    if piece:  # автонарезка эфира: только новый кусок записи
        log(f"Скачиваю кусок записи: с {int(piece[0] // 60)}-й по {int(piece[1] // 60)}-ю минуту…")
        source = download(url, out_dir, lambda f: progress(f * 0.15), log, name=f"%(id)s.live{int(piece[0])}",
                          part=tuple(piece), cancel=cancel, from_start=True)
        temps.append(os.path.abspath(source))
        cfg["start"] = cfg["end"] = 0
    elif re.match(r"https?://", source):
        if cfg["mode"] != "parts":  # по частям нужно всё видео
            try:
                log("Скачиваю только звук записи, видео потом возьму отрезками…")
                source = download(url, out_dir, lambda f: progress(f * 0.15), log, fmt="ba", name="%(id)s.audio", cancel=cancel)
                stream = True
            except (InterruptedError, ValueError):  # ValueError: нет сети, всё видео тут не поможет
                raise
            except Exception as e:
                log(f"Отдельного звука у этой ссылки нет ({safe.redact(e)[:120]}), скачиваю всё видео")
        if not stream:
            log("Скачиваю видео…")
            source = download(url, out_dir, lambda f: progress(f * 0.15), log, cancel=cancel)
        temps.append(os.path.abspath(source))
    source = os.path.abspath(source)
    if not os.path.isfile(source):
        raise FileNotFoundError("Файл не найден: " + source)
    cfg["streamer"] = WHO.get(source) or folder_nick(out_dir, cfg)
    if cfg["audio_lang"] and (track := audio_track(source, cfg["audio_lang"])):
        # копия без перекодирования с нужной озвучкой: дальше всё берёт из неё первую дорожку
        log("Беру выбранную озвучку…")
        copy = os.path.join(out_dir, os.path.splitext(os.path.basename(source))[0] + f".{cfg['audio_lang']}.mkv")
        r = _run(["-i", source, "-map", "0:v:0", "-map", f"0:a:{track}", "-c", "copy", "-y", copy])
        if r.returncode:
            log("Не получилось взять эту озвучку, режу с первой")
        else:
            source = os.path.abspath(copy)
            temps.append(source)
    dur = duration(source)
    cfg["start"] = max(0, int(cfg["start"]))
    end = int(cfg["end"]) if cfg["end"] and cfg["end"] < dur else 0
    named = re.sub(r"\.audio\.\w+$", ".mp4", source) if stream else source  # имя клипов как при полном скачивании
    name = re.sub(r"[^\w\-]+", "_", os.path.splitext(os.path.basename(named))[0])[:32]
    name += "_" + hashlib.md5(named.encode("utf8", "replace")).hexdigest()[:4]
    log(f"Видео {int(dur // 60)} мин. Ищу яркие моменты по звуку…")
    feats = {}
    rms = audio_energy(source, cfg["start"], end, cancel, lambda f: progress(0.15 + f * 0.25), dur, feats)
    need_words = (cfg["subtitles"] or cfg["mask_profanity"] or cfg["skip_casino"] or cfg["find_wow"] > 0
                  or cfg["snap_phrases"] and cfg["mode"] != "parts")
    model_err = None
    if (need_words or cfg["words"].strip()) and not model_ready(cfg["whisper_model"]):
        step = [-1]

        def dl(f):
            if int(f * 20) > step[0]:  # в лог не чаще раза на 5%
                step[0] = int(f * 20)
                log(f"Скачиваю модель распознавания речи {step[0] * 5}%")
        try:
            ensure_model(cfg["whisper_model"], dl)
        except RuntimeError as e:
            model_err = str(e)
            need_words = False
            log("Внимание: " + model_err)
    if need_words and cfg.get("speech") == "best" and cfg["whisper_model"] == DEFAULTS["whisper_model"] \
            and not model_ready(BEST_SPEECH):
        # 1,6 ГБ на слабом интернете это десятки минут: нарезку не держим, в этот раз режем на обычной
        log("Точная модель речи (1,6 ГБ) докачивается в фоне, пока режу на обычной")
        fetch_later(BEST_SPEECH)
    hits = []
    if cfg["words"].strip() and not model_err:
        log("Ищу слова в речи (долго на длинных видео)…")
        hits = phrase_boost(source, cfg["words"], cfg["whisper_model"], cfg["start"], end, cancel,
                            progress=lambda f: progress(0.4 + min(f, 1) * 0.2))
    if rms.size == 0 and cfg["mode"] != "parts":
        raise RuntimeError("В видео нет звука, по громкости искать нечего. Выбери режим «по частям»")
    score = score_energy(rms) * (float(cfg["find_loud"]) / 3) + sound_score(feats, rms.size, cfg)
    if cfg["find_wow"] > 0 and not model_err:
        off_ = cfg["start"]
        for t_ in wow_times(transcript(source, cfg["whisper_model"], cfg["start"], end, cancel,
                                       lambda f: progress(0.6 + min(f, 1) * 0.05))):
            i_ = int(t_) - off_
            if 0 <= i_ < score.size:
                score[max(0, i_ - 3): i_ + 4] += cfg["find_wow"] / 10 * cfg["word_boost"]
    for a_, b_ in cfg["skip_ranges"]:  # заставки и повторы из режима папки
        score[max(0, int(a_ - cfg["start"])): max(0, int(b_ - cfg["start"]))] = 0
    if cfg["phrase_only"] and not cfg["words"].strip():
        log("Галочка «только мои слова» стоит, а слова не заданы: режу по обычным моментам")
    elif cfg["phrase_only"]:
        if model_err:
            raise RuntimeError(model_err)
        if not hits:
            raise RuntimeError(f"Этих слов в речи не нашлось: «{cfg['words'].strip()}». Измени слова или сними галочку "
                               "«Резать только там, где сказаны мои слова»")
        score = np.zeros_like(score)  # остаются только места со словами
    msgs = [] if layout_parts(cfg["layout"])[2] == "react" else None  # тексты нужны только для окна чата
    times = _chat_times(url, piece[1] if piece else dur, cfg, log, cancel, progress, msgs)
    if piece and msgs:
        msgs = [[x[0] - piece[0], *x[1:]] for x in msgs if x[0] >= piece[0]]
    if piece:  # время чата отсчитано от начала эфира, а файл начинается с piece[0]
        times = [t - piece[0] for t in times if t >= piece[0]]
    if times:
        z = chat.activity(times, rms.size, cfg["start"], cfg["chat_delay"])
        score = cfg["audio_weight"] * score + cfg["chat_weight"] * z
        log(f"Чат: {len(times)} сообщений учтено вместе со звуком")
    if cfg.get("_on_signal") and score.size:  # ≤240 столбиков для дорожки в интерфейсе
        step = max(1, math.ceil(score.size / 240))
        pk = np.array([score[i:i + step].max() for i in range(0, score.size, step)], float).clip(0)
        cfg["_on_signal"]({"dur": float(score.size), "off": cfg["start"], "score": (pk / (pk.max() or 1)).round(3).tolist()})
    used = []
    if cfg["mode"] == "parts":
        total = end or dur
        cand = []
        for a, b in split_parts(total - cfg["start"], cfg):
            a, b = a + cfg["start"], b + cfg["start"]
            seg = score[int(a - cfg["start"]): int(b - cfg["start"])]
            cand.append({"peak": a + int(seg.argmax()) if seg.size else a, "start": a, "end": b,
                         "score": round(float(seg.max()) if seg.size else 0, 2)})
        want = len(cand)
        if cfg["part_text"]:
            for i, m in enumerate(cand, 1):
                m["part_label"] = part_label(cfg, i, len(cand))
    else:
        want = cfg["clips"]
        if cfg["no_repeat"] and os.path.exists(_used_path(out_dir, name)):
            used = json.load(open(_used_path(out_dir, name)))
        ai = cfg["ai_pick"] and _ollama_up(cfg) and _model_ok(cfg)
        if cfg["ai_pick"] and not ai:
            log("ИИ недоступен (Ollama не запущена или нет модели): выбираю моменты по звуку и чату. Поставить ИИ можно кнопкой в «Нарезке»")
        mult = max(want * 3 if cfg["skip_casino"] else want * 2 if cfg["hook_score"] else want, want * 3 if ai else 0)
        pool = {**cfg, "clips": mult}
        cand = pick_moments(score, pool, hits, used)
        if ai and len(cand) > 1:
            _ai_rerank(cand, source, cfg, dur, log, cancel)
        if cfg["hook_score"] and len(cand) > 1:
            _hook_bonus(cand, rms, source, cfg, cfg["start"], dur, need_words and not model_err)
            if ai:
                _ai_order(cand)  # бонус за начало не должен стирать порядок ИИ
    if not cand:
        raise RuntimeError("Ярких моментов не нашлось. Уменьши отступы или длину минимального промежутка.")
    want = min(want, len(cand))
    log(f"Кандидатов: {len(cand)}. Режу клипы…")
    for f in missing_ads(cfg):
        log("Файл рекламы не найден, режу без него: " + f)
    snap = cfg["snap_phrases"] and cfg["mode"] != "parts"
    # два клипа режутся одновременно только на 4+ ядрах: энкодер x264 и так занимает все ядра
    cores = os.cpu_count() or 1
    workers = 3 if cores >= 12 else 2 if cfg["device"] == "both" or cores >= 4 else 1
    done, jobs, failed = [], [], []
    comp = cfg["video_format"] == "compilation"
    said, once = {}, {}
    clip_dir = out_dir
    if comp:  # моменты режутся без рекламы и заставок: они один раз ложатся на готовую подборку
        once = dict(cfg)
        cfg = {**cfg, "ad_file": "", "intro_file": "", "outro_file": "", "banners": [], "hook_text": "", "music_file": ""}
        clip_dir = os.path.join(out_dir, "_отрезки")
        os.makedirs(clip_dir, exist_ok=True)

    base = max(seen[0], 0.45)
    part = [0.0] * want  # готовность каждого клипа: скачивание 0–35%, речь до 65%, монтаж до конца

    def tick(i, f):
        part[i] = max(part[i], f)
        progress(base + (1 - base) * sum(part) / max(want, 1))

    def finish(m, out, warn, off, fut, src, i):
        try:
            w2 = fut.result()
        except InterruptedError:
            raise
        except Exception as e:  # один неудачный клип не должен отменять остальные
            tick(i, 1.0)
            failed.append(str(e))
            log("Клип не получился: " + safe.redact(e)[:200])
            if os.path.exists(out):
                os.remove(out)
            return
        warn = "; ".join(x_ for x_ in (warn, w2) if x_) or None
        x_ = m.pop("_x", None) or {}
        m.pop("_meta", None)
        if src in temps and x_.get("meta"):
            try:
                keep_reserve(src, m, out, x_["meta"], stream)
            except Exception as e:
                warn = "; ".join(x for x in (warn, f"запас для редактора не сохранён: {safe.redact(e)[:80]}") if x)
        if off:  # в списке клипов время по всей записи; в sidecar остаётся время отрезка (для правки)
            m.update({k: m[k] + off for k in ("start", "end", "peak") if m.get(k) is not None})
        done.append({**m, "file": out, "warn": warn, "title": "", "description": "", "tags": [], "thumb": "", "srt": "",
                     "meta": "", **x_})
        log(f"Клип {len(done)}/{want} готов" + (f" ({warn})" if warn else ""))
        tick(i, 1.0)

    enc = hw_encoder() if DEVICE != "cpu" else None
    both = bool(enc) and cfg["device"] == "both"
    log(f"Видео кодирует {'видеокарта (' + enc + ')' if enc else 'процессор' + cpu_reason()}{' и процессор по очереди клипов' if both else ''}")
    if not enc and DEVICE != "cpu":
        for k, v in HW_ERR.items():  # в файл журнала, по этим строкам видно, что чинить
            log(f"{k}: {v}")
    pool = ThreadPoolExecutor(workers)
    lost, lost_why = 0, ""  # отрезки, которые не скачались подряд
    try:
        for m in cand:
            if len(jobs) >= want:
                break
            if cancel and cancel.is_set():
                raise InterruptedError
            words, warn = None, None
            src, sdur, off, peak = source, dur, 0, m["peak"]
            if stream:
                a_, b_ = max(0, int(m["start"]) - PART_PAD), min(dur, m["end"] + PART_PAD + (MORE if snap else 0))  # snap может продлить конец на MORE
                log(f"Качаю отрезок {len(jobs) + 1} из {want} ({int(b_ - a_)} с видео)…")
                part_dir = os.path.join(out_dir, "_отрезки")
                got = None
                for wait in (*NET_WAIT[:2], None):
                    try:
                        got = os.path.abspath(download(url, part_dir, name=f"%(id)s.{a_}-{int(b_)}", part=(a_, b_), cancel=cancel,
                                                       progress=lambda f, i=len(jobs): tick(i, 0.35 * f)))
                        break
                    except InterruptedError:
                        raise
                    except Exception as e:
                        lost_why = safe.redact(e)[:200]
                        if wait is None or isinstance(e, ValueError):  # ValueError: сеть уже перепробована в download
                            break
                        log(f"Отрезок не скачался, пробую ещё раз через {wait} с…")
                        if cancel and cancel.wait(wait):
                            raise InterruptedError
                        if not cancel:
                            time.sleep(wait)
                if not got:  # весь стрим вместо отрезка не качаем: это гигабайты
                    lost += 1
                    log(f"Отрезок не скачался ({lost_why[:120]}), пропускаю этот момент")
                    if lost >= 3:
                        break
                    continue
                src, lost = got, 0
                temps.append(src)
                sdur, off = duration(src), a_
                m = {**m, **{k: m[k] - off for k in ("start", "end", "peak") if m.get(k) is not None}}
            if model_err and (cfg["subtitles"] or cfg["mask_profanity"]):
                warn = ("Без субтитров: " if cfg["subtitles"] else "Распознавание речи недоступно: ") + model_err
            tick(len(jobs), 0.35)
            if need_words:
                try:
                    back = 6 if cfg["extend_start"] else 3
                    ws, we = (max(0.0, m["start"] - back), min(sdur, m["end"] + MORE + 2)) if snap else (m["start"], m["end"])
                    raw = transcribe_clip(src, ws, we, {**cfg, "_progress": lambda f, i=len(jobs): tick(i, 0.35 + 0.3 * f)})
                    if snap:  # слова вокруг клипа нужны, чтобы найти границы фраз
                        a2, b2 = snap_to_phrases([(w, ws + s_, ws + e_) for w, s_, e_ in raw], m["start"], m["end"], sdur, cfg)
                        if cfg["extend_start"]:
                            a2 = min(a2, extras.extend_start([(w, ws + s_, ws + e_) for w, s_, e_ in raw], a2))
                        m = {**m, "start": a2, "end": b2}
                        raw = [(w, s_ + ws - a2, e_ + ws - a2) for w, s_, e_ in raw]
                        words = [w for w in raw if w[2] > 0 and w[1] < b2 - a2]
                    else:
                        words = raw
                except Exception as e:
                    warn = f"речь не распознана: {e}"
            if cfg["skip_casino"] and words and is_casino(words):
                log(f"Пропущен момент {int(peak)} с: казино/ставки")
                continue
            out = free_name(clip_dir, name + ("_part" if comp else ""), len(jobs) + 1)
            said[out] = words
            m = {**m, "_meta": not comp}
            if msgs:  # сообщения клипа (и чуть раньше, чтобы окно не было пустым), в секундах этого видео
                m["chat"] = [[x[0] - off, *x[1:]] for x in msgs if m["start"] + off - 40 <= x[0] < m["end"] + off][-300:]
            i = len(jobs)
            tick(i, 0.65)
            ccfg = {**cfg, "_progress": lambda f, i=i: tick(i, 0.65 + 0.35 * f), "_cpu": both and i % 2 == 1}
            jobs.append((m, out, warn, off, pool.submit(cut_clip, src, m, out, ccfg, words), os.path.abspath(src), i))
            used.append(peak)
            if workers == 1:
                finish(*jobs[-1])
        for j in jobs[len(done) + len(failed):]:  # что уже разобрано по одному, второй раз не берём
            finish(*j)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    if not done:
        if not failed and lost_why:
            raise RuntimeError("Не удалось скачать отрезки стрима: проверь интернет и VPN и запусти ещё раз. "
                               f"Весь стрим специально не качаю. ({lost_why})")
        raise RuntimeError(failed[0] if failed else "Все найденные моменты оказались с казино/ставками.")
    rate(done, score.max() if score.size else 0, cfg["rating_ref"])
    if cfg["video_format"] != "shorts":
        for c in done:
            c["label"] = c["label"].replace("В Shorts", "Отличный")
    done.sort(key=lambda c: c["start"])  # по порядку стрима, и в подборке тоже
    if comp:
        done = compile_video(done, said, name, out_dir, once, log)
    for c in done:  # оценка в sidecar, чтобы rerender мог её сохранить
        _patch_meta(c.get("meta"), rating=c["rating"], label=c["label"])
    title_names(done, cfg.get("out_dir") or out_dir, name)
    if cfg["mode"] == "best":
        json.dump(used, open(_used_path(out_dir, name), "w"))
    json.dump(done, open(os.path.join(out_dir, f"{name}_clips.json"), "w", encoding="utf8"),
              ensure_ascii=False, indent=1)
    drop_temps(temps)
    return done


# ---------- правка готового клипа и график сигналов ----------

def _edit_cfg(meta, folder, edits, cfg):
    """Настройки пересборки клипа: сохранённые в клипе, поверх них текущие и правки редактора."""
    saved = meta.get("cfg", {})
    xy = (edits or {}).get("ad_xy") or saved.get("ad_xy") or []  # куда перетащили рекламу
    cfg = {**DEFAULTS, **saved, **(cfg or {})}
    use_device(cfg)
    cfg["video_format"] = saved.get("video_format", "shorts")  # правка не меняет формат готового клипа
    cfg["ad_time"], cfg["ad_pause"] = saved.get("ad_time", ""), saved.get("ad_pause", "")
    try:  # ползунок в редакторе; не трогали: как было у клипа
        cfg["ad_scale"] = int(max(30, min(200, float((edits or {}).get("ad_scale") or saved.get("ad_scale", 100)))))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Неверный размер рекламы")
    adfile = str((edits or {}).get("ad_file") or "").strip().strip('"')
    if adfile:  # реклама, выбранная прямо в редакторе
        if not os.path.isfile(adfile):
            raise ValueError("Файл рекламы не найден: " + adfile)
        cfg = pick_ad(cfg, cfg["ad_time"] or "middle", adfile, None, cfg["ad_scale"])
    for k, lo, hi in (("ad_at", -1, 600), ("ad_dur", 0, 600), ("top_y", 0, .95), ("sub_y", 0, .95)):  # что подвинули в редакторе
        try:
            cfg[k] = max(lo, min(hi, float((edits or {}).get(k, saved.get(k, DEFAULTS[k])))))
        except (TypeError, ValueError):
            raise ValueError("Неверное значение из редактора: " + k)
    def rect(r):
        x, y, w, hh = (max(0.0, min(1.0, float(q))) for q in r)
        w, hh = min(w, 1 - x), min(hh, 1 - y)
        if w < .03 or hh < .03:
            raise ValueError("слишком маленький кадр")
        return [round(q, 4) for q in (x, y, w, hh)]
    try:
        shots = (edits or {}).get("shots", saved.get("man_shots") or [])
        cfg["man_shots"] = sorted([max(0.0, float(s[0])), *rect(s[1:])] for s in shots[:30])
        cam = (edits or {}).get("cam")
        cfg["cam_manual"] = bool(saved.get("cam_manual")) if cam is None else bool(cam)
        if cam:  # окно вебки показано вручную: включаем его и в раскладке
            cfg["facecam"] = rect(cam)
            if not layout_parts(cfg["layout"])[0]:
                cfg["layout"] = "facecam+" + cfg["layout"]
        elif cfg["cam_manual"]:
            cfg["facecam"] = rect(saved["facecam"])
    except (TypeError, ValueError, KeyError, IndexError):
        raise ValueError("Неверно задан ручной кадр")
    if (edits or {}).get("ad_off"):
        cfg = pick_ad(cfg, "none")
    if cfg["video_format"] != "shorts":
        cfg["layout"] = "wide"
    blur = (edits or {}).get("blur")  # области, замазанные в редакторе: весь список для этого клипа
    if blur is None:  # не трогали: замазанное в клипе остаётся, плюс общие области из настроек
        blur = [list(r) for r in dict.fromkeys(tuple(r) for r in (saved.get("blur_areas") or []) + (cfg.get("blur_areas") or []))]
    else:
        blur = safe.clean_settings({"blur_areas": blur}, DEFAULTS).get("blur_areas", [])
        cfg["blur_on"] = True
    cfg["blur_areas"] = blur
    cfg["ed_fx"] = fx_marks.clean((edits or {}).get("fx", saved.get("ed_fx") or []))
    try:
        cfg["speed"] = max(0.75, min(1.5, float((edits or {}).get("speed", saved.get("speed", 1)))))
    except (TypeError, ValueError):
        raise ValueError("Неверная скорость")
    cfg["nick"] = bool((edits or {}).get("nick", saved.get("nick")))
    cfg["streamer"] = meta.get("streamer") or folder_nick(folder, cfg)
    try:
        cfg["ad_xy"] = [max(0.0, min(1.0, float(xy[0]))), max(0.0, min(1.0, float(xy[1])))] if xy else []
    except (TypeError, ValueError, IndexError, KeyError):
        raise ValueError("Неверное место рекламы")
    return cfg


def ad_stage(meta_path, at, edits, cfg, out_jpg):
    """Живой кадр для редактора: клип без рекламы и отдельно сама реклама, чтобы таскать её мышью."""
    with open(meta_path, encoding="utf8") as f:
        meta = json.load(f)
    src = meta.get("source") or ""
    if not os.path.isfile(src):
        raise RuntimeError("Исходник этого клипа уже удалён")
    cfg = _edit_cfg(meta, os.path.dirname(os.path.abspath(meta_path)), {**(edits or {}), "ad_file": (edits or {}).get("ad_file")}, cfg)
    t = max(0.0, min(float(at), duration(src) - 1.0))
    words = [(w["w"], max(0.0, w["s"] - t), min(1.0, w["e"] - t)) for w in meta.get("words") or [] if w["e"] > t and w["s"] < t + 1]
    clean = {**cfg, "speed": 1.0, "ad_file": "", "banners": [], "intro_file": "", "outro_file": "", "music_file": "", "cut_pauses": False, "crf": 30,
             "subtitles": False, "top_text": "", "hook_text": ""}  # текст редактор рисует сам, поверх
    tmp = out_jpg + ".mp4"
    try:
        cut_clip(src, {"start": t, "end": t + 1.0}, tmp, clean, words)
        _ff_ok(["-y", "-ss", "0.4", "-i", tmp, "-frames:v", "1", "-q:v", "4", out_jpg])
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    W, H = extras.frame(cfg)
    n = int(cfg["sub_size"])
    n = max(10, int(n * .72)) if W > H else n
    dy, pos = int(cfg.get("sub_dy") or 0), cfg.get("sub_pos")
    mv = _ST[cfg["sub_style"] if cfg.get("sub_style") in SUB_STYLES else "classic"][8]
    default = 200 - dy if pos == "top" else H / 2 - n / 2 - dy if pos == "middle" else H - n - (70 if W > H else mv) - dy
    res = {"title_y": cfg["top_y"] or (50 if W > H else 160) / H, "sub_y": cfg["sub_y"] or max(0.0, min(.95, default / H)),
           "title_h": n * .8 / H, "sub_h": n / H, "title": bool(cfg["top_text"].strip()), "subs": bool(cfg["subtitles"]),
           "w": W, "h": H, "style": cfg["sub_style"], "ad": "", "xy": cfg["ad_xy"], "scale": cfg["ad_scale"], "size": 0, "pos": "center", "full": False}
    banner = (extras.clean_banners(cfg.get("banners")) or [None])[0]
    if cfg["ad_file"] and os.path.isfile(cfg["ad_file"]):  # свой ролик: по центру, без прозрачности на весь кадр
        file = cfg["ad_file"]
        keyed = extras.alpha_info(file)[0] or extras.green_screen(file)
        pause = {"yes": True, "no": False}.get(cfg.get("ad_pause"), not keyed)
        res.update(size=0.56 if W > H else 1.0, full=bool(pause and not keyed))
    elif banner and os.path.isfile(banner["file"]):
        file = banner["file"]
        res.update(size=banner["size"] / 100, pos=banner["pos"])
    else:
        return res
    res["size"] *= 1080 / W  # ширина рекламы долей ширины кадра при размере 100%
    png = out_jpg + ".png"
    skip = [] if file.lower().endswith(extras.IMG_EXT) or duration(file) < 2 else ["-ss", "1"]
    _ff_ok(["-y", *extras.alpha_info(file)[1], *skip, "-i", file, "-frames:v", "1", "-vf",
            "scale=480:-2,format=rgba" + extras._bg({"file": file, "bg": banner["bg"] if banner and not cfg["ad_file"] else ""}), png])
    res["ad"] = png
    if not file.lower().endswith(extras.IMG_EXT):
        res["ad_len"] = duration(file)  # длина блока рекламы на дорожке
    return res


def ed_proxy(meta_path, a, b, edits, cfg, out):
    """Черновик для живого просмотра: только раскладка кадра и замазанное. Текст, реклама и эффекты рисуются поверх в редакторе."""
    with open(meta_path, encoding="utf8") as f:
        meta = json.load(f)
    src = meta.get("source") or ""
    if not os.path.isfile(src):
        raise RuntimeError("Исходник этого клипа уже удалён")
    cfg = _edit_cfg(meta, os.path.dirname(os.path.abspath(meta_path)), {**(edits or {}), "ad_file": None}, cfg)
    total = duration(src)
    a = max(0.0, min(float(a), total - 1.0))
    b = max(a + 1.0, min(float(b), total, a + 620))
    cut_clip(src, {"start": a, "end": b}, out, {**cfg, "speed": 1.0, "ad_file": "", "banners": [], "intro_file": "", "outro_file": "",
             "music_file": "", "cut_pauses": False, "subtitles": False, "top_text": "", "hook_text": "", "ed_fx": [], "nick": False,
             "norm_audio": False, "sfx": False, "crf": 28, "proxy": True})
    return {"a": a, "b": b}


def cover(clip, at, text, out_jpg):
    """Кадр клипа с крупной надписью."""
    at = 0.0 if clip.lower().endswith(extras.IMG_EXT) else min(at, max(0.0, duration(clip) - 0.1))
    work = tempfile.mkdtemp()
    try:
        vf = []
        if text.strip():
            W, H = extras.clip_size(clip)
            open(os.path.join(work, "c.ass"), "w", encoding="utf8").write(
                f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\n\n[V4+ Styles]\n"
                "Format: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,Bold,BorderStyle,Outline,Alignment,MarginL,MarginR,MarginV,Encoding\n"
                f"Style: C,Arial,{W // 8},&H0000E5FF,&H00000000,-1,1,9,2,60,60,{H // 4},1\n\n"
                "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
                f"Dialogue: 0,0:00:00.00,9:00:00.00,C,,0,0,0,,{safe.ass_text(text).upper()}\n")
            vf = ["-vf", "ass=c.ass"]
        r = _run(["-ss", f"{at:.2f}", "-i", os.path.abspath(clip), "-frames:v", "1", *vf, "-q:v", "3", "-y", os.path.abspath(out_jpg)], cwd=work)
        if r.returncode:
            raise RuntimeError("обложка не получилась: " + r.stderr.strip()[-200:])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _ff_ok(args):
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *args], capture_output=True, **NO_WINDOW)
    if r.returncode:
        raise RuntimeError("кадр не получился: " + r.stderr.decode("utf8", "replace").strip()[-200:])


def _swap(tmp, target, x):
    """Пересобранный клип занимает место старого: видео, данные, обложка и субтитры под прежними именами."""
    a, b = tmp[:-4], target[:-4]
    old = os.stat(target) if os.path.isfile(target) else None
    for attempt in range(20):  # Windows не даёт заменить файл, пока плеер его отпускает
        try:
            os.replace(tmp, target)  # сначала видео: не вышло, значит старый клип цел полностью
            break
        except PermissionError:
            if attempt == 19:
                raise RuntimeError("Клип сейчас открыт в плеере или другой программе: закрой его и повтори")
            time.sleep(0.5)
    for ext in (".klipper.json", ".jpg", ".srt"):
        if os.path.isfile(a + ext):
            os.replace(a + ext, b + ext)
        elif ext == ".srt" and os.path.isfile(b + ext):
            os.remove(b + ext)
    if old:  # срок хранения считается от нарезки, не от правки
        os.utime(target, (old.st_atime, old.st_mtime))
    if os.path.isfile(clean_copy(target)):  # копия без рекламы относится к старой версии
        os.remove(clean_copy(target))
    return {**x, **{k: b + x[k][len(a):] for k in ("meta", "thumb", "srt") if x.get(k)}}


def rerender(meta_path, start, end, edits, cfg, out=None, cancel=None):
    """Пересобирает клип по sidecar-json: новые границы (секунды исходника) и правки слов субтитров.
    edits = {"words": {"<номер слова>": "новый текст" или "" (удалить)}}. Возвращает dict клипа, как в run."""
    try:
        meta = json.load(open(meta_path, encoding="utf8"))
        src = meta["source"]
    except (OSError, ValueError, KeyError, TypeError):
        raise RuntimeError("Не удалось прочитать файл данных клипа: " + str(meta_path))
    if src == "":
        raise RuntimeError("Подборку из нескольких моментов подрезать нельзя")
    if not os.path.isfile(src):
        raise RuntimeError("Исходное видео не найдено: " + str(src) + ". Скачанный стрим удаляется после нарезки; свой файл верни на прежнее место.")
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError):
        raise ValueError("Границы клипа должны быть числами")
    if not (math.isfinite(start) and math.isfinite(end)) or start >= end:
        raise ValueError("Начало должно быть раньше конца")
    saved = meta.get("cfg", {})
    top = 600 if saved.get("video_format", "shorts") != "shorts" else 180
    if not 3 <= end - start <= top:
        raise ValueError(f"Длина клипа должна быть от 3 до {top} секунд")
    total = duration(src)
    if start < 0 or end > total + 0.5:
        raise ValueError(f"Границы выходят за видео (длина {total:.1f} с)")
    end = min(end, total)
    ed = (edits or {}).get("words") or {}
    ws = []
    for i, w in enumerate(meta.get("words") or []):
        t = ed.get(str(i), w["w"])
        if not isinstance(t, str):
            raise ValueError("Текст слова должен быть строкой")
        if t.strip() and w["e"] > start and w["s"] < end:
            ws.append((t.strip(), max(0.0, w["s"] - start), min(end - start, w["e"] - start)))
    folder = os.path.dirname(os.path.abspath(meta_path))
    cfg = _edit_cfg(meta, folder, edits, cfg)
    target = ""
    if not out:  # правка меняет тот же клип: собираем во временный файл и подменяем им старый
        target = os.path.abspath(meta_path)[: -len(".klipper.json")] + ".mp4"
        out = target[:-4] + ".edit.mp4"
    # клип растянули в запас: субтитры для добавленного распознаём заново
    if cfg["subtitles"] or cfg["mask_profanity"]:
        new = ((start, min(end, meta.get("start", start))), (max(start, meta.get("end", end)), end))
        for a, b in new if meta.get("words") else ((start, end),):  # субтитры включили впервые: распознаём всё
            if b - a > 0.5:
                try:
                    ws += [(w, s + a - start, e + a - start) for w, s, e in transcribe_clip(src, a, b, cfg)]
                except Exception:
                    pass
        ws.sort(key=lambda w: w[1])
    try:
        cuts = [(max(0.0, float(a) - start), min(end, float(b)) - start) for a, b in (edits or {}).get("cuts") or []]
    except (TypeError, ValueError):
        raise ValueError("Вырезаемые куски заданы неверно")
    m = {"peak": meta.get("peak"), "start": start, "end": end, "score": meta.get("score") or 0, "_meta": True,
         "cuts": [(a, b) for a, b in cuts if b > a], "chat": meta.get("chat") or []}
    if cancel and cancel.is_set():
        raise InterruptedError
    if meta.get("title"):
        m["_keep"] = (meta["title"], meta.get("description") or meta["title"], meta.get("tags") or [])
    try:
        warn = cut_clip(src, m, out, cfg, ws or None)
        m.pop("_keep", None)
        x = m.pop("_x", None) or {}
        _patch_meta(x.get("meta"), rating=meta.get("rating"), label=meta.get("label"), record=meta.get("record"))
        if target and os.path.isfile(out):
            x = _swap(out, target, x)
            out = target
    finally:
        if target:  # после ошибки временные файлы не остаются
            for ext in (".mp4", ".klipper.json", ".jpg", ".srt"):
                if os.path.isfile(target[:-4] + ".edit" + ext):
                    os.remove(target[:-4] + ".edit" + ext)
    m.pop("_meta", None)
    m.pop("cuts", None)
    rating = meta.get("rating") or 5
    return {**m, "rating": rating, "label": meta.get("label") or ("В Shorts" if rating >= 8 else "Можно" if rating >= 5 else "Проходная"),
            "file": out, "warn": warn, "title": "", "description": "", "tags": [], "thumb": "", "srt": "", "meta": "", **x}


def _down(a, step):
    n = len(a) // step * step
    head = np.asarray(a[:n], float).reshape(-1, step).mean(1) if n else np.zeros(0)
    return np.r_[head, [np.mean(a[n:])]] if len(a) > n else head


def signals(source, cfg, cancel=None):
    """Данные для графика: громкость, чат и итоговая яркость по секундам (≤600 точек) и найденные моменты."""
    cfg = {**DEFAULTS, **cfg}
    if re.match(r"https?://", str(source)):
        raise RuntimeError("График считается по скачанному файлу: сначала нарежь или скачай видео")
    source = os.path.abspath(source)
    if not os.path.isfile(source):
        raise FileNotFoundError("Файл не найден: " + source)
    dur = duration(source)
    off = max(0, int(cfg["start"]))
    end = int(cfg["end"]) if cfg["end"] and cfg["end"] < dur else 0
    rms = audio_energy(source, off, end, cancel, None, dur)
    score = score_energy(rms)
    z = np.zeros(0)
    times = _chat_times(source, dur, cfg, lambda s: None, cancel, lambda p: None)
    if times:
        z = chat.activity(times, rms.size, off, cfg["chat_delay"])
        score = cfg["audio_weight"] * score + cfg["chat_weight"] * z
    moments = pick_moments(score, cfg)
    rate(moments, score.max() if score.size else 0, cfg["rating_ref"])
    step = max(1, math.ceil(rms.size / 600))

    def norm(a):
        a = np.clip(np.asarray(a, float), 0, None)
        return (a / a.max()).round(3).tolist() if a.size and a.max() > 0 else [0.0] * len(a)
    db = 20 * np.log10(rms + 1.0)
    au = _down(db - db.min() if db.size else db, step)
    return {"dur": dur, "step": step, "t": [off + i * step for i in range(len(au))], "audio": norm(au),
            "chat": norm(_down(z, step)) if z.size else [], "score": norm(_down(score, step)),
            "moments": [{"start": m["start"], "end": m["end"], "rating": m["rating"], "peak": m["peak"]} for m in moments]}

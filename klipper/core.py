"""Ядро клиппера: поиск ярких моментов, нарезка 9:16, субтитры, загрузка.

Всё работает через ffmpeg (его даёт imageio-ffmpeg, отдельная установка не нужна),
поэтому одинаково на Windows и macOS.
"""
import hashlib
from concurrent.futures import ThreadPoolExecutor
import json, math, os, random, re, shutil, subprocess, sys, tempfile, threading
import numpy as np
from . import chat

NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
SR = 16000  # частота для анализа звука

DEFAULTS = {
    "clips": 10,            # сколько клипов
    "pre": 20,              # секунд до пика
    "post": 12,             # секунд после пика
    "min_gap": 90,          # минимум между клипами
    "snap_phrases": True,   # границы клипа подгоняются под фразы (нужны субтитры/слова)
    "rating_ref": 4.0,      # «яркий» момент: ниже этого оценка 10 не выдаётся
    "skip_start": 0,        # не искать в первых N сек
    "skip_end": 0,          # и в последних N сек
    "layout": "center",     # center | facecam | blur
    "facecam": [0.0, 0.0, 0.262, 0.262],  # x, y, w, h долями кадра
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
    "particles": "",        # snow | sparks | "" — частицы поверх клипа
    "ad_file": "", "ad_when": "middle",   # свой рекламный ролик: middle | end | секунда
    "part_text": "",        # подпись у частей, например «Часть {n} из {total}»
    "update_repo": "sangarranbaev0-bot/klipper",      # «владелец/репозиторий» на GitHub, где лежат релизы
    "twitch_client": "",    # свой Client-ID, если встроенный перестал работать
    "twitch_hash": "",      # свой хеш запроса чата (меняется у Twitch)
    "skip_ranges": [],      # [[с, по], …] секунды, где не искать моменты (ставит режим папки)
    "skip_intro": True,     # в режиме папки не брать заставки и «Ранее в сериале»
    "phrase_only": False,   # резать только места, где сказаны слова из поля «Слова»
    "profiles": [],         # профили публикации: свой канал/чат для каждого источника
    "channels": [],         # автонарезка: каналы Twitch/Kick/YouTube
    "publish_times": ["12:00", "18:00"],
    "caption": "",
    "tg_token": "", "tg_chat": "", "tg_auto": False, "tg_as_file": False,
    "yt_secrets": "", "yt_auto": False, "yt_privacy": "private", "yt_title": "", "yt_desc": "", "yt_tags": "",
}


def ffmpeg_exe():
    exe = os.environ.get("KLIPPER_FFMPEG") or shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _run(args, **kw):
    return subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *args],
                          capture_output=True, text=True, **NO_WINDOW, **kw)


def duration(path):
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True,
                       text=True, **NO_WINDOW)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", p.stderr)
    if not m:
        raise RuntimeError("Не удалось прочитать видео: " + path)
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


# ---------- поиск моментов ----------

def audio_energy(path, start=0, end=0, cancel=None, progress=None, dur=None):
    """Громкость по секундам (RMS), читаем поток ffmpeg, память почти не растёт."""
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
            tail = b[full * 2:]
            if progress:
                progress(len(out) / max(total, 1))
        n = len(tail) // 2  # последняя неполная секунда
        if n:
            x = np.frombuffer(tail[: n * 2], dtype=np.int16).astype(np.float32)
            out.append(float(np.sqrt(np.mean(x * x))))
    finally:
        p.stdout.close()
        p.wait()
    return np.array(out, dtype=np.float32)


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


def phrase_boost(path, words, model, start, end, cancel=None, progress=None):
    """[(время, вес)] там, где в речи встретились нужные слова. Окончания не важны."""
    stems = []
    for w in re.split(r"[,\n]", words):
        w = w.strip().lower()
        if w:
            stems.append(w if " " in w else w[: max(3, len(w) - 2)])
    if not stems:
        return []
    hits = []
    wav = _wav(path, start, end - start if end else 0)
    try:
        segs, _ = _whisper(model).transcribe(wav, vad_filter=True, word_timestamps=True)
        for s in segs:
            if cancel and cancel.is_set():
                raise InterruptedError
            for w in s.words or []:
                t = w.word.lower().strip(" .,!?…")
                if any(t.startswith(st) for st in stems):
                    hits.append(start + w.start)
            if s.text and any(st in s.text.lower() for st in stems if " " in st):
                hits.append(start + s.start)
            if progress:
                progress(s.end / max((end - start) or 1, 1))
    finally:
        os.unlink(wav)
    return hits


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


def layout_graph(cfg, face=None):
    """Граф ffmpeg: вход [0:v] (и [1:v] у залипалки), выход без метки, к нему дописываются субтитры."""
    lay = cfg["layout"]
    if lay == "facecam":
        x, y, w, h = cfg["facecam"]
        return (f"[0:v]split[a][b];[a]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},"
                f"scale=1080:608:force_original_aspect_ratio=increase,crop=1080:608[cam];"
                f"[b]scale=1080:1312:force_original_aspect_ratio=increase,crop=1080:1312[game];"
                f"[cam][game]vstack,setsar=1")
    if lay == "filler":
        x, y, w, h = cfg["facecam"]
        return (f"[0:v]split[a][b];[a]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},"
                f"scale=1080:608:force_original_aspect_ratio=increase,crop=1080:608[cam];"
                f"[b]scale=1080:700:force_original_aspect_ratio=increase,crop=1080:700[game];"
                f"[1:v]scale=1080:612:force_original_aspect_ratio=increase,crop=1080:612[fill];"
                f"[cam][game][fill]vstack=inputs=3,setsar=1")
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


def face_center(src, a, b):
    """Где лицо в кадре (доли 0–1): медиана по 6 кадрам клипа. Окно не следит за лицом, а стоит на месте."""
    import cv2
    d = max(b - a, 1)
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", str(a), "-t", str(d), "-i", src,
                        "-vf", f"fps=6/{d},scale=640:360", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                       capture_output=True, **NO_WINDOW)
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    pts = []
    for i in range(len(p.stdout) // (640 * 360)):
        img = np.frombuffer(p.stdout, np.uint8, 640 * 360, i * 640 * 360).reshape(360, 640)
        f = det.detectMultiScale(img, 1.1, 5, minSize=(40, 40))
        if len(f):
            x, y, w, h = max(f, key=lambda r: r[2] * r[3])
            pts.append(((x + w / 2) / 640, (y + h / 2) / 360))
    return (float(np.median([q[0] for q in pts])), float(np.median([q[1] for q in pts]))) if pts else None


def _hex(c):
    return "0x" + c.lstrip("#")


def blur_prefix(cfg):
    """Размываем выбранные области исходного кадра до раскладки. Возвращает (граф, имя метки входа)."""
    areas = cfg.get("blur_areas") or []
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
    if z > 1.0001:
        f.append("crop=1080:1920")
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
        prog = (f"[m];color=c={_hex(cfg['fx_progress_color'])}:s=1080x14:r=30:d={dur:.2f}[bar];"
                f"[m][bar]overlay=x='-w+w*t/{dur:.2f}':y=H-h:shortest=1")
    return ("," + ",".join(f)) if f else "", prog


_models = {}
_mlock = threading.Lock()


_failed = {}  # имя модели -> ошибка: после первого сбоя скачивания не пытаемся снова до конца запуска


def _repo(name):
    from faster_whisper.utils import _MODELS
    return _MODELS.get(name) or f"Systran/faster-whisper-{name}"


def model_ready(name):
    """Есть ли модель в кэше huggingface (без сети). Путь к своей папке с моделью тоже считается."""
    if os.path.isdir(name):
        return True
    try:
        from huggingface_hub import snapshot_download
        snapshot_download(_repo(name), local_files_only=True)
        return True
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


def _whisper(name):
    with _mlock:
        if name not in _models:
            ensure_model(name)  # нет в кэше и нет сети: один раз понятная ошибка, дальше быстро
            from faster_whisper import WhisperModel
            try:
                m = WhisperModel(name, device="cuda", compute_type="float16")
                import numpy as _np  # без нужных библиотек CUDA модель создаётся, но падает при первом распознавании
                list(m.transcribe(_np.zeros(16000, dtype="float32"))[0])
                _models[name] = m
            except Exception:
                _models[name] = WhisperModel(name, device="cpu", compute_type="int8")
        return _models[name]


def free_name(folder, name, k):
    """Следующее свободное имя клипа, чтобы повторная нарезка не затирала прошлую."""
    while True:
        p = os.path.join(folder, f"{name}_{k:02d}.mp4")
        if not os.path.exists(p):
            return p
        k += 1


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


def make_ass(words, cfg, label=""):
    """Субтитры по 3 слова + надпись сверху. Крупно, белые с чёрной обводкой, заглавными."""
    st = ("Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
          "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,"
          "MarginR,MarginV,Encoding\n")
    from .safe import ass_text
    f, n = ass_text(cfg["sub_font"]).replace(",", " "), int(cfg["sub_size"])
    label = ass_text(label)
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n[V4+ Styles]\n" + st +
            f"Style: Default,{f},{n},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,420,1\n"
            f"Style: Top,{f},{int(n * .8)},&H0000E5FF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,8,60,60,160,1\n\n"
            "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n")
    lines = []
    if cfg["top_text"].strip():
        lines.append(f"Dialogue: 0,0:00:00.00,9:00:00.00,Top,,0,0,0,,{ass_text(cfg['top_text'])}")
    if label:
        lines.append(f"Dialogue: 0,0:00:00.00,9:00:00.00,Top,,0,0,330,,{label.upper()}")
    for i in range(0, len(words), 3):
        g = words[i:i + 3]
        end = g[-1][2]
        if i + 3 < len(words):
            end = max(end, min(words[i + 3][1], end + 0.3))
        text = ass_text(" ".join(w[0] for w in g)).upper()
        lines.append(f"Dialogue: 0,{_ts(g[0][1])},{_ts(end)},Default,,0,0,0,,{text}")
    return head + "\n".join(lines) + "\n"


def snap_to_phrases(words, start, end, dur, cfg):
    """Подгоняет границы клипа под фразы. words — [(слово, с, по)] в секундах всего видео.
    Фраза кончается на паузе от 0.5 с или на . ? ! …  Начало сдвигается не больше чем на 3 с раньше,
    конец продлевается не больше чем на 4 с (и не за длину видео). Нет слов или выключено: без изменений."""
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
    for ps, pe in ph:
        if ps + 0.05 < end < pe - 0.05 and pe - end <= 4:
            end = min(float(dur), pe + 0.15)
            break
    return start, end


def transcribe_clip(src, a, b, cfg):
    wav = _wav(src, a, b - a)
    try:
        segs, _ = _whisper(cfg["whisper_model"]).transcribe(wav, vad_filter=True, word_timestamps=True)
        return [(w.word.strip(), w.start, w.end) for s in segs for w in (s.words or []) if w.word.strip()]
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
    warn = None
    face = None
    if cfg["layout"] == "face":
        face = face_center(src, m["start"], m["end"])
    dur = m["end"] - m["start"]
    graph = layout_graph(cfg, face)
    pre, cur = blur_prefix(cfg)
    if pre:
        graph = pre + graph.replace("[0:v]", cur, 1)
    fx, prog = fx_chain(cfg, random.Random(out), dur)
    graph += fx + prog
    src = os.path.abspath(src)
    for k_ in ("filler_video", "overlay_image", "ad_file"):
        if cfg[k_]:
            cfg = {**cfg, k_: os.path.abspath(cfg[k_])}
    inputs = ["-ss", str(m["start"]), "-i", src]
    n = 1  # номер следующего входа ffmpeg
    if cfg["layout"] == "filler":
        if not os.path.isfile(cfg["filler_video"]):
            raise FileNotFoundError("Для раскладки «залипалка» укажи свой ролик (filler_video)")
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
        graph += (f"[g{n}];[{n}:v]format=gbrp[p{n}];[g{n}]format=gbrp[q{n}];"
                  f"[q{n}][p{n}]blend=all_mode=screen:shortest=1")
        n += 1
    af = []
    if words and cfg["mask_profanity"]:
        bad = [(w[1], w[2]) for w in words if PROFANITY.search(w[0])]
        words = [(mask_word(w[0]), w[1], w[2]) for w in words]
        if bad:
            af = ["-af", "volume=enable='" + "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in bad[:60]) + "':volume=0"]
    if (cfg["subtitles"] and words) or cfg["top_text"].strip() or m.get("part_label"):
        open(os.path.join(work, "s.ass"), "w", encoding="utf8").write(
            make_ass(words if cfg["subtitles"] and words else [], cfg, m.get("part_label", "")))
        graph += ",ass=s.ass" + (f":fontsdir={shlex_q(cfg['font_dir'])}" if cfg["font_dir"] else "")
    r = _run([*inputs, "-t", str(dur), "-filter_complex", graph + "[vout]", "-map", "[vout]", "-map", "0:a?", *af,
              "-c:v", "libx264", "-preset", "veryfast", "-crf", str(cfg["crf"]), "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-y", os.path.abspath(out)], cwd=work)
    shutil.rmtree(work, ignore_errors=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-400:])
    if cfg["ad_file"]:
        insert_ad(out, cfg["ad_file"], cfg["ad_when"])
    return warn


def insert_ad(clip, ad, when="middle"):
    """Вставляет свой рекламный ролик в клип: в середину, в конец или на секунде N."""
    if not os.path.isfile(ad):
        raise FileNotFoundError("Реклама не найдена: " + ad)
    total = duration(clip)
    t = total / 2 if when == "middle" else total if when == "end" else min(float(when), total)
    has_a = "Audio:" in subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", ad], capture_output=True, text=True,
                                       **NO_WINDOW).stderr
    fmt = "aformat=sample_rates=44100:channel_layouts=stereo"
    adur = duration(ad)
    a2 = f"[1:a]{fmt},asetpts=PTS-STARTPTS[a2];" if has_a else f"anullsrc=r=44100:cl=stereo,atrim=0:{adur:.2f}[a2];"
    parts = [("v1", "a1", f"trim=0:{t:.3f}", f"atrim=0:{t:.3f}")]
    g = (f"[0:v]trim=0:{t:.3f},setpts=PTS-STARTPTS[v1];[0:a]{fmt},atrim=0:{t:.3f},asetpts=PTS-STARTPTS[a1];"
         f"[1:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30,setsar=1,setpts=PTS-STARTPTS[v2];{a2}")
    seq = "[v1][a1][v2][a2]"
    cnt = 2
    if t < total - 0.1:
        g += (f"[0:v]trim={t:.3f},setpts=PTS-STARTPTS[v3];[0:a]{fmt},atrim={t:.3f},asetpts=PTS-STARTPTS[a3];")
        seq += "[v3][a3]"
        cnt = 3
    tmp = clip + ".ad.mp4"
    clip_a = "Audio:" in subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", clip], capture_output=True, text=True,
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
    cfg = {**DEFAULTS, **cfg, "crf": 30}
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
                        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", p], check=True)
    return p


def preview(src, cfg, out_jpg):
    """Один кадр с текущим оформлением (без распознавания речи: субтитры показываются на примерных словах)."""
    cfg = {**DEFAULTS, **cfg, "crf": 38}
    if not (src and os.path.isfile(src)):
        src = sample_video()
    d = duration(src)
    t = 0.0 if d < 5 else min(30.0, d * 0.3)
    m = {"start": t, "end": min(t + 2.4, d), "part_label": part_label(cfg, 1, 3)}
    tmp = out_jpg + ".mp4"
    try:
        cut_clip(src, m, tmp, {**cfg, "ad_file": ""}, SAMPLE_WORDS if cfg["subtitles"] else None)
        at = max(0.0, min(0.9, duration(tmp) - 0.2))  # у очень короткого видео кадр берём раньше
        subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-ss", str(at), "-i", tmp,
                        "-frames:v", "1", "-q:v", "4", out_jpg], check=True)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return out_jpg


def shlex_q(p):
    return "'" + p.replace("\\", "/").replace(":", "\\:").replace("'", "") + "'"


# ---------- загрузка ----------

def download(url, folder, progress=None):
    from yt_dlp import YoutubeDL

    def hook(d):
        if progress and d.get("status") == "downloading" and d.get("total_bytes"):
            progress(d["downloaded_bytes"] / d["total_bytes"])

    opts = {"format": "bv*[height<=1080]+ba/b[height<=1080]/b", "merge_output_format": "mp4",
            "outtmpl": os.path.join(folder, "%(id)s.%(ext)s"), "ffmpeg_location": ffmpeg_exe(),
            "progress_hooks": [hook], "quiet": True, "noprogress": True,
            "noplaylist": True, "max_filesize": 30 * 1024 ** 3}
    with YoutubeDL(opts) as y:
        info = y.extract_info(url, download=True)
        return y.prepare_filename(info) if os.path.exists(y.prepare_filename(info)) else \
            os.path.splitext(y.prepare_filename(info))[0] + ".mp4"


def _chat_times(url, dur, cfg, log, cancel, progress):
    """Времена сообщений чата или [] (тогда ищем только по звуку)."""
    try:
        if cfg["chat_file"]:
            return chat.load_json(cfg["chat_file"])
        vid = chat.vod_id(url)
        if cfg["use_chat"] and vid:
            log("Качаю чат стрима…")
            return chat.fetch(vid, dur, cancel, lambda f: progress(0.2 + f * 0.1),
                              cfg.get("twitch_client") or None, cfg.get("twitch_hash") or None)
    except InterruptedError:
        raise
    except Exception as e:
        log(f"Чат недоступен ({e}), ищу только по звуку")
    return []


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


def _used_path(out_dir, name):
    return os.path.join(out_dir, f"{name}_used.json")


def run(source, out_dir, cfg, log, progress, cancel):
    """source — путь к файлу или ссылка. Возвращает список готовых клипов (лучшие первыми)."""
    cfg = {**DEFAULTS, **cfg}
    os.makedirs(out_dir, exist_ok=True)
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
    url = source
    if re.match(r"https?://", source):
        log("Скачиваю видео…")
        source = download(source, out_dir, lambda f: progress(f * 0.2))
    source = os.path.abspath(source)
    if not os.path.isfile(source):
        raise FileNotFoundError("Файл не найден: " + source)
    dur = duration(source)
    cfg["start"] = max(0, int(cfg["start"]))
    end = int(cfg["end"]) if cfg["end"] and cfg["end"] < dur else 0
    name = re.sub(r"[^\w\-]+", "_", os.path.splitext(os.path.basename(source))[0])[:32]
    name += "_" + hashlib.md5(os.path.abspath(source).encode("utf8", "replace")).hexdigest()[:4]
    log(f"Видео {int(dur // 60)} мин. Ищу яркие моменты по звуку…")
    rms = audio_energy(source, cfg["start"], end, cancel, lambda f: progress(0.2 + f * 0.3), dur)
    need_words = cfg["subtitles"] or cfg["mask_profanity"] or cfg["skip_casino"]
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
    hits = []
    if cfg["words"].strip() and not model_err:
        log("Ищу слова в речи (долго на длинных видео)…")
        hits = phrase_boost(source, cfg["words"], cfg["whisper_model"], cfg["start"], end, cancel)
    if rms.size == 0 and cfg["mode"] != "parts":
        raise RuntimeError("В видео нет звука, по громкости искать нечего. Выбери режим «по частям»")
    score = score_energy(rms)
    for a_, b_ in cfg["skip_ranges"]:  # заставки и повторы из режима папки
        score[max(0, int(a_ - cfg["start"])): max(0, int(b_ - cfg["start"]))] = 0
    if cfg["phrase_only"]:
        if model_err:
            raise RuntimeError(model_err)
        if not hits:
            raise RuntimeError("Этих слов в речи не нашлось")
        score = np.zeros_like(score)  # остаются только места со словами
    times = _chat_times(url, dur, cfg, log, cancel, progress)
    if times:
        z = chat.activity(times, rms.size, cfg["start"], cfg["chat_delay"])
        score = cfg["audio_weight"] * score + cfg["chat_weight"] * z
        log(f"Чат: {len(times)} сообщений учтено вместе со звуком")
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
        pool = {**cfg, "clips": want * 3 if cfg["skip_casino"] else want}
        cand = pick_moments(score, pool, hits, used)
    if not cand:
        raise RuntimeError("Ярких моментов не нашлось. Уменьши отступы или длину минимального промежутка.")
    log(f"Кандидатов: {len(cand)}. Режу клипы…")
    snap = cfg["snap_phrases"] and cfg["subtitles"] and cfg["mode"] != "parts"
    # два клипа режутся одновременно только на 4+ ядрах: энкодер x264 и так занимает все ядра
    workers = 2 if (os.cpu_count() or 1) >= 4 else 1
    done, jobs = [], []

    def finish(m, out, warn, fut):
        warn = fut.result() or warn
        done.append({**m, "file": out, "warn": warn})
        log(f"Клип {len(done)}/{want} готов" + (f" ({warn})" if warn else ""))
        progress(0.5 + 0.5 * len(done) / want)

    pool = ThreadPoolExecutor(workers)
    try:
        for m in cand:
            if len(jobs) >= want:
                break
            if cancel and cancel.is_set():
                raise InterruptedError
            words, warn = None, None
            if model_err and (cfg["subtitles"] or cfg["mask_profanity"]):
                warn = ("Без субтитров: " if cfg["subtitles"] else "Распознавание речи недоступно: ") + model_err
            if need_words:
                try:
                    ws, we = (max(0.0, m["start"] - 3), min(dur, m["end"] + 4)) if snap else (m["start"], m["end"])
                    raw = transcribe_clip(source, ws, we, cfg)
                    if snap:  # слова вокруг клипа нужны, чтобы найти границы фраз
                        a2, b2 = snap_to_phrases([(w, ws + s_, ws + e_) for w, s_, e_ in raw], m["start"], m["end"], dur, cfg)
                        m = {**m, "start": a2, "end": b2}
                        raw = [(w, s_ + ws - a2, e_ + ws - a2) for w, s_, e_ in raw]
                        words = [w for w in raw if w[2] > 0 and w[1] < b2 - a2]
                    else:
                        words = raw
                except Exception as e:
                    warn = f"речь не распознана: {e}"
            if cfg["skip_casino"] and words and is_casino(words):
                log(f"Пропущен момент {int(m['peak'])} с: казино/ставки")
                continue
            out = free_name(out_dir, name, len(jobs) + 1)
            jobs.append((m, out, warn, pool.submit(cut_clip, source, m, out, cfg, words)))
            used.append(m["peak"])
            if workers == 1:
                finish(*jobs[-1])
        for j in jobs[len(done):]:
            finish(*j)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    if not done:
        raise RuntimeError("Все найденные моменты оказались с казино/ставками.")
    rate(done, score.max() if score.size else 0, cfg["rating_ref"])
    done.sort(key=lambda c: -c["rating"])
    if cfg["mode"] == "best":
        json.dump(used, open(_used_path(out_dir, name), "w"))
    json.dump(done, open(os.path.join(out_dir, f"{name}_clips.json"), "w", encoding="utf8"),
              ensure_ascii=False, indent=1)
    return done

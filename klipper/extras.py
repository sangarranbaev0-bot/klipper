"""Дополнения к клиппера: автозумы, паузы, эмодзи, заголовки, обложка, склейка вставок, Ollama.

Чистые функции (без ffmpeg) тут же, всё что дёргает ffmpeg берёт core лениво (иначе круговой импорт).
"""
import json
import math
import os
import re
import subprocess
from functools import lru_cache

import numpy as np

SR = 16000
HEX = re.compile(r"#?[0-9a-fA-F]{6}")

# ---------- звук клипа ----------


def decode(src, start, dur):
    """Моно 16 кГц float32 звук куска. Нет звука: пустой массив."""
    from . import core
    p = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", str(start), "-t", str(dur),
                        "-i", src, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                       capture_output=True, **core.NO_WINDOW)
    return np.frombuffer(p.stdout[: len(p.stdout) // 2 * 2], dtype="<i2").astype(np.float32)


def has_audio(path):
    from . import core
    p = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True,
                       encoding="utf8", errors="replace", **core.NO_WINDOW)
    return "Audio:" in p.stderr


def frame_rms(x, hop=0.02):
    n = int(SR * hop)
    k = x.size // n
    return np.sqrt(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1)) if k else np.zeros(0, np.float32)


def num(cfg, key, lo, hi, default):
    try:
        v = float(cfg.get(key, default))
    except (TypeError, ValueError):
        v = default
    return min(hi, max(lo, v)) if v == v else default


# ---------- автозумы ----------

ZOOM_LEN = 1.1  # длительность одного «наезда», с


def zoom_times(x, dur, lo=3, hi=6, gap=3.0):
    """Начала зумов (с, от начала клипа) на пиках громкости: 3–6 штук, не чаще раза в `gap` секунд."""
    room = dur - ZOOM_LEN - 0.2
    if room <= 0:
        return []
    maxn = int(min(hi, max(1, (room // gap) + 1)))
    env = frame_rms(x, 0.1)
    if env.size < 5 or env.max() <= 0:  # звука нет: равномерно
        n = min(lo, maxn)
        return [round(0.5 + (room - 0.5) * (i + 0.5) / n, 2) for i in range(n)]
    env = np.convolve(env, np.ones(3) / 3, mode="same")
    picked = []
    for i in np.argsort(-env):
        t0 = min(max(0.1, i * 0.1 - ZOOM_LEN / 2), room)
        if all(abs(t0 - q) >= gap for q in picked):
            picked.append(t0)
        if len(picked) >= maxn:
            break
    # слабые пики (ниже 1.3 медианы) оставляем только до минимума lo
    med = float(np.median(env)) + 1e-6
    strong = [t for t in picked if env[min(env.size - 1, int((t + ZOOM_LEN / 2) * 10))] > 1.3 * med]
    picked = strong if len(strong) >= min(lo, maxn) else picked[: min(lo, maxn)]
    return sorted(round(float(t), 2) for t in picked)


def zoom_expr(times, pct):
    """Выражение масштаба от времени t: плавный наезд (sin²) на pct% и возврат к 100%."""
    p = pct / 100.0
    terms = "+".join(f"between(t,{t:.2f},{t + ZOOM_LEN:.2f})*pow(sin(PI*(t-{t:.2f})/{ZOOM_LEN}),2)" for t in times)
    return f"(1+{p:.3f}*({terms}))"


def frame(cfg):
    """(ширина, высота) готового клипа."""
    return (1080, 1920) if cfg.get("video_format", "shorts") == "shorts" else (1920, 1080)


def clip_size(path):
    """(ширина, высота) готового видео; не прочиталось: вертикальный клип."""
    from . import core
    try:
        err = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True,
                             encoding="utf8", errors="replace", **core.NO_WINDOW).stderr
        w, h = re.search(r"Video:.*?, (\d{2,5})x(\d{2,5})", err).groups()
        return int(w), int(h)
    except Exception:
        return 1080, 1920


def zoom_filter(times, pct, size=(1080, 1920)):
    """Фильтры для кадра 1080×1920 (после любой раскладки): scale по кадрам и обрезка обратно по центру."""
    if not times:
        return ""
    z = zoom_expr(times, pct)
    w, h = size
    return f",scale=w='trunc({w}*{z}/2)*2':h='trunc({h}*{z}/2)*2':eval=frame:flags=bilinear,crop={w}:{h}"


# ---------- паузы и «эээ» ----------

FILLERS = {"э", "ээ", "эээ", "эм", "эмм", "мм", "ммм", "м", "хм", "хмм", "ам", "ааа", "аа", "uh", "um", "uhm", "umm", "er", "erm", "hmm", "mm"}
SOFT_FILLERS = {"ну", "like"}  # режем, только если рядом пауза


def _norm(w):
    return re.sub(r"[^\w]", "", str(w).lower())


def _merge(iv):
    out = []
    for a, b in sorted(iv):
        if out and a <= out[-1][1] + 1e-3:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def pause_keep(words, x, dur, pause_min=0.45, keep_gap=0.12, min_total=8.0, max_segs=120, motion=None):
    """Какие куски клипа оставить: [(с, по)] или None (резать нечего или клип станет короче min_total).
    words — [(слово, с, по)] клипа; x — звук клипа. Паузы длиннее pause_min сжимаются до keep_gap."""
    cuts = []
    fr = frame_rms(x, 0.02)
    p90 = float(np.percentile(fr, 90)) if fr.size else 0.0
    thr = max(p90 * 0.08, 1.0)
    if fr.size and p90 > 0:  # тишина по энергии
        sil = np.r_[False, fr < thr, False]
        d = np.diff(sil.astype(np.int8))
        for a, b in zip(np.where(d == 1)[0], np.where(d == -1)[0]):
            s, e = a * 0.02, b * 0.02
            if e - s >= pause_min:
                cuts.append((s, e))
    if words:
        edges = [(0.0, words[0][1])] + [(words[i][2], words[i + 1][1]) for i in range(len(words) - 1)] + [(words[-1][2], dur)]
        for s, e in edges:
            if e - s >= pause_min:
                seg = fr[int(s / 0.02): int(e / 0.02)]
                if not seg.size or p90 <= 0 or np.median(seg) < 0.25 * p90:  # в паузе правда тихо
                    cuts.append((s, e))
    if motion is not None and len(motion[0]):  # тихо, но на экране что-то происходит: такую паузу оставляем
        # shortcut: «происходит» = движения заметно больше обычного для клипа; смысл картинки не понимаем
        curve, fps = motion
        busy = max(float(np.median(curve)) * 1.6, 4.0)
        kept = []
        for s, e in cuts:
            seg = curve[int(s * fps): max(int(e * fps), int(s * fps) + 1)]
            if not seg.size or float(seg.mean()) < busy:
                kept.append((s, e))
        cuts = kept
    if words:
        for i, (w, s, e) in enumerate(words):
            n = _norm(w)
            before = s - words[i - 1][2] if i else s
            after = (words[i + 1][1] - e) if i + 1 < len(words) else dur - e
            if n in FILLERS or (n in SOFT_FILLERS and max(before, after) >= 0.25):
                cuts.append((max(0.0, s - 0.02), min(dur, e + 0.02)))
    # пауза сжимается: остаётся keep_gap, остальное вырезается; слово-паразит вырезается целиком
    iv = []
    for s, e in cuts:
        if e - s > keep_gap + 0.05:
            iv.append((s + keep_gap / 2, e - keep_gap / 2) if e - s >= pause_min else (s, e))
    iv = _merge(iv)
    if len(iv) > max_segs - 1:
        iv = sorted(sorted(iv, key=lambda c: c[0] - c[1])[: max_segs - 1])
    keep, pos = [], 0.0
    for a, b in iv:
        if a - pos > 0.08:
            keep.append((pos, a))
        pos = max(pos, b)
    if dur - pos > 0.08:
        keep.append((pos, dur))
    total = sum(b - a for a, b in keep)
    if not iv or total < min_total or dur - total < 0.15:
        return None
    return keep


class Remap:
    """Пересчёт времени после вырезания: keep — оставленные куски [(с, по)] исходного времени клипа."""

    def __init__(self, keep):
        self.keep = list(keep)
        self.off, acc = [], 0.0
        for a, b in self.keep:
            self.off.append(acc)
            acc += b - a
        self.total = acc

    def t(self, x):
        for (a, b), o in zip(self.keep, self.off):
            if a - 1e-6 <= x <= b + 1e-6:
                return o + x - a
        return None

    def words(self, words):
        """(новые слова, номера исходных слов). Слово живёт, если его середина попала в оставленный кусок."""
        out, idx = [], []
        for i, (w, s, e) in enumerate(words):
            mid = (s + e) / 2
            for (a, b), o in zip(self.keep, self.off):
                if a <= mid <= b:
                    out.append((w, o + max(s, a) - a, o + min(e, b) - a))
                    idx.append(i)
                    break
        return out, idx

    def select(self):
        return "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in self.keep)


# ---------- субтитры: эмодзи и выделение ----------

EMOJI = [  # (начало слова (нижний регистр), эмодзи)
    ("ахах", "😂"), ("хаха", "😂"), ("смех", "😂"), ("смешн", "😂"), ("угар", "😂"), ("лол", "😂"), ("lol", "😂"), ("lmao", "😂"),
    ("огон", "🔥"), ("жёстк", "🔥"), ("жестк", "🔥"), ("fire", "🔥"), ("крут", "🔥"),
    ("деньг", "💰"), ("денег", "💰"), ("бабк", "💰"), ("money", "💰"), ("миллион", "💰"), ("cash", "💰"),
    ("сердц", "❤️"), ("люблю", "❤️"), ("love", "❤️"), ("любов", "❤️"),
    ("череп", "💀"), ("умер", "💀"), ("убил", "💀"), ("dead", "💀"), ("смерт", "💀"),
    ("сотк", "💯"), ("100", "💯"), ("сто", "💯"), ("вау", "😮"), ("wow", "😮"), ("ничего себе", "😮"),
    ("победа", "🏆"), ("выиграл", "🏆"), ("win", "🏆"), ("gg", "🏆"),
]
HI_WORDS = ("никогда", "секрет", "смотри", "представь", "вот", "жёстк", "жестк", "невероят", "миллион", "never", "secret", "insane")


@lru_cache(maxsize=1)
def emoji_font():
    """Имя шрифта с эмодзи, который libass найдёт в системе, или None."""
    import sys
    if sys.platform == "win32":
        return "Segoe UI Emoji" if os.path.isfile(os.path.expandvars(r"%WINDIR%\Fonts\seguiemj.ttf")) else None
    if sys.platform == "darwin":
        return "Apple Color Emoji" if os.path.isfile("/System/Library/Fonts/Apple Color Emoji.ttc") else None
    try:
        r = subprocess.run(["fc-list", ":lang=und-zsye", "family"], capture_output=True, text=True, timeout=5)
        fam = r.stdout.strip().splitlines()
        return fam[0].split(",")[0].strip() if fam and fam[0].strip() else None
    except Exception:
        return None


def emoji_for(word):
    t = _norm(word)
    for st, em in EMOJI:
        if t.startswith(st) if len(st) >= 4 or st.isdigit() else t == st:
            return em
    return ""


def pick_highlights(words, x=None, share=0.08):
    """Номера слов для цветного выделения: самые громкие (около 8%) и слова из словаря HI_WORDS."""
    hi = {i for i, (w, _, _) in enumerate(words) if _norm(w).startswith(HI_WORDS) or re.search(r"\d", w)}
    if x is not None and x.size and words:
        fr = frame_rms(x, 0.02)
        lv = []
        for i, (w, s, e) in enumerate(words):
            seg = fr[int(s / 0.02): int(e / 0.02) + 1]
            lv.append((float(seg.max()) if seg.size else 0.0, i))
        long_ = [p for p in lv if len(_norm(words[p[1]][0])) >= 4]
        for _, i in sorted(long_, reverse=True)[: max(1, int(len(words) * share))]:
            hi.add(i)
    return hi


# ---------- заголовок, описание, теги (без сети) ----------

STOP = set("это как так что чтоб если или для при над под про без ещё еще уже вот там тут тоже даже когда потом после "
           "очень просто сейчас сегодня всё все его ему они она оно мне меня тебя себя было были будет быть есть нет "
           "this that with have from they what when then them were been will just like about there their".split())
HOOK_RE = re.compile(r"\?|\d|никогда|секрет|смотри|представь|невероят|жёстк|жестк|never|secret|watch|look|imagine|insane", re.I)


def _text(words):
    return " ".join(w[0] for w in words)


def _phrases(words):
    ph, cur = [], []
    for i, w in enumerate(words):
        if cur and (w[1] - words[i - 1][2] >= 0.5 or cur[-1][0].rstrip().endswith((".", "?", "!", "…"))):
            ph.append(cur)
            cur = []
        cur.append(w)
    return ph + ([cur] if cur else [])


def best_phrase(words):
    """Самая «цепляющая» фраза клипа: длина 3–12 слов, вопрос/число/сильные слова, ближе к началу."""
    best, bs = None, -1e9
    for k, ph in enumerate(_phrases(words)):
        n = len(ph)
        if n < 2:
            continue
        t = _text(ph)
        sc = (3 if 3 <= n <= 12 else 0) + 2 * bool(HOOK_RE.search(t)) + 1.0 * t.rstrip().endswith(("?", "!")) - 0.15 * k - 0.1 * abs(n - 7)
        if sc > bs:
            best, bs = ph, sc
    return best or (words[:8] if words else [])


def make_title(words, fallback="Яркий момент"):
    """Заголовок в пару слов из лучшей фразы клипа. Без сети."""
    ph = best_phrase(words) if words else []
    t = re.sub(r"\s+", " ", _text(ph)).strip(" ,;:-—")
    if not t:
        return fallback
    t = re.sub(r"^(и|а|но|ну|э+м*|м+)\s+", "", t, flags=re.I)
    t = t[:1].upper() + t[1:]
    return short(t, 5)


def short(t, n):
    """Не больше n слов, без висящих знаков препинания."""
    w = str(t).split()
    return (" ".join(w[:n]).rstrip(" ,;:-—.") if len(w) > n else " ".join(w))[:80]


def make_tags(streamer="", shorts=True):
    """Хештеги у всех клипов одни и те же плюс ник стримера."""
    nick = re.sub(r"\W+", "", str(streamer)).lower()
    return ["#twitch"] + (["#shorts"] if shorts else []) + ["#playerok"] + (["#" + nick] if nick else [])


_CPU = []


def _generate(base, body, timeout):
    """Запрос к Ollama. 500 чаще всего значит, что модель не загрузилась на видеокарту (старый драйвер): считаем на процессоре."""
    import requests
    cpu = {**body, "options": {**body.get("options", {}), "num_gpu": 0}}
    r = requests.post(base + "/api/generate", json=cpu if _CPU else body, timeout=timeout)
    if getattr(r, "status_code", 200) == 500 and not _CPU:
        r = requests.post(base + "/api/generate", json=cpu, timeout=timeout)
        if getattr(r, "status_code", 200) == 200:
            _CPU.append(True)  # видеокарта не тянет: до перезапуска сразу считаем на процессоре
    r.raise_for_status()
    return r


def _dev(cfg):
    return {"num_gpu": 0} if cfg.get("device") == "cpu" else {}


def ai_improve(text, cfg, scores=None):
    """(название, описание) от локальной Ollama по расшифровке клипа. Нет ответа: None."""
    try:
        import requests
        base = _ollama(cfg)
        if not base or not text.strip():
            return None
        wide = cfg.get("video_format", "shorts") != "shorts"
        if len(text) > 1500:  # длинное видео: начало, середина и конец, а не только начало
            mid = len(text) // 2
            text = text[:500] + " … " + text[mid - 250:mid + 250] + " … " + text[-500:]
        who = str(cfg.get("streamer") or "").strip()
        prompt = (f"Ты пишешь заголовки для YouTube-канала с нарезками стримов. Ниже расшифровка "
                  f"{'горизонтального видео' if wide else 'короткого вертикального видео'}"
                  f"{' стримера ' + who if who else ''}. Придумай название и описание, чтобы захотелось открыть: "
                  "интрига, эмоция, юмор или неожиданный вопрос, по желанию один эмодзи. Опирайся только на то, что "
                  "есть в расшифровке, ничего не выдумывай. Не пересказывай фразы дословно и не пиши «яркий момент», "
                  "«лучшие моменты», «нарезка стрима». Название: 3-7 слов. Описание: "
                  f"{'2-3 предложения' if wide else 'одно живое предложение до 15 слов'}, не повторяет название. "
                  "Без хештегов. Пиши на языке расшифровки. Ещё оцени сам фрагмент от 1 до 10: interest (насколько интересно смотреть) "
                  "и completeness (законченная ли это мысль, понятна ли без остального стрима). Верни ТОЛЬКО JSON "
                  "{\"title\":\"...\",\"description\":\"...\",\"interest\":0,\"completeness\":0}.\nРасшифровка: " + text)
        if cfg.get("_screen"):
            prompt += "\nНа экране в это время: " + str(cfg["_screen"])
        r = _generate(base, {"model": str(cfg.get("ollama_model") or "qwen2.5:3b"), "prompt": prompt, "stream": False,
                             "format": "json", "keep_alive": "10m", "options": {"temperature": 0.95, "repeat_penalty": 1.15, **_dev(cfg)}}, 180)  # первый ответ ждёт загрузку модели
        d = json.loads(r.json()["response"])
        t, de = short(d["title"], 8), short(d["description"], 45 if wide else 18)
        for k in ("interest", "completeness"):
            try:
                if scores is not None:
                    scores[k] = int(max(1, min(10, round(float(d[k])))))
            except (KeyError, ValueError, TypeError, OverflowError):
                pass
        return (t, de) if t and de else None
    except Exception:
        return None


def _ollama(cfg):
    from urllib.parse import urlparse
    u = urlparse(str(cfg.get("ollama_url") or ""))
    if u.scheme not in ("http", "https") or u.hostname not in ("127.0.0.1", "localhost"):
        return None
    return f"{u.scheme}://{u.hostname}:{u.port or 11434}"


def ollama_ready(cfg):
    """True, если локальная Ollama отвечает (адрес только 127.0.0.1/localhost)."""
    try:
        import requests
        base = _ollama(cfg)
        return bool(base) and requests.get(base + "/api/tags", timeout=2).ok
    except Exception:
        return False


def see(jpg, cfg):
    """Что происходит на кадре, одной фразой (локальная модель со зрением). Ошибка: пустая строка."""
    try:
        import base64
        from . import aisetup
        base = _ollama(cfg)
        if not base or not jpg:
            return ""
        r = _generate(base, {"model": aisetup.VISION, "stream": False, "keep_alive": "1m",
                             "prompt": "Опиши по-русски одним коротким предложением, что происходит на этом кадре стрима.",
                             "images": [base64.b64encode(jpg).decode()], "options": {"num_predict": 60, "temperature": 0}}, 90)
        return str(r.json()["response"]).strip()[:200]
    except Exception:
        return ""


def ai_rate(text, cfg):
    """Оценка 1-10, насколько фрагмент речи годится для яркого шорта (локальная Ollama). Ошибка или пусто: None."""
    try:
        import requests
        base = _ollama(cfg)
        if not base or len(text.strip()) < 8:
            return None
        prompt = ("Это расшифровка фрагмента стрима. Оцени от 1 до 10, насколько это смешной, яркий или эмоциональный "
                  "момент для короткого вертикального видео. Учитывай смысл: законченная мысль или история с развязкой выше, "
                  "обрывок без начала или конца не выше 4. Скучная болтовня, паузы и реклама: 1-3. "
                  "Верни ТОЛЬКО JSON {\"score\": число}.\nТекст: " + text[:1500])
        r = _generate(base, {"model": str(cfg.get("ollama_model") or "qwen2.5:3b"), "prompt": prompt,
                                "stream": False, "format": "json", "keep_alive": "10m",
                                "options": {"num_predict": 24, "temperature": 0, **_dev(cfg)}}, 90)
        return max(1.0, min(10.0, float(json.loads(r.json()["response"])["score"])))
    except Exception:
        return None


# ---------- SRT ----------

def _srt_ts(t):
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(words, path, lead=0.0):
    out = []
    for k, i in enumerate(range(0, len(words), 3), 1):
        g = words[i:i + 3]
        end = g[-1][2]
        if i + 3 < len(words):
            end = max(end, min(words[i + 3][1], end + 0.3))
        out.append(f"{k}\n{_srt_ts(g[0][1] + lead)} --> {_srt_ts(end + lead)}\n{_text(g)}\n")
    with open(path, "w", encoding="utf8") as f:
        f.write("\n".join(out))
    os.chmod(path, 0o600)
    return path


# ---------- обложка ----------

def find_font(cfg=None):
    """Путь к ttf с кириллицей или None."""
    cands = []
    fd = (cfg or {}).get("font_dir")
    if fd and os.path.isdir(fd):
        cands += [os.path.join(fd, f) for f in sorted(os.listdir(fd)) if f.lower().endswith((".ttf", ".otf"))]
    cands += [os.path.expandvars(r"%WINDIR%\Fonts\arialbd.ttf"), os.path.expandvars(r"%WINDIR%\Fonts\arial.ttf"),
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]
    return next((c for c in cands if os.path.isfile(c)), None)


def make_thumb(clip, out_jpg, title, peak_t, cfg=None):
    """Обложка 1080×1920: кадр клипа с лицом (OpenCV), иначе кадр на пике; сверху заголовок (нужен Pillow и шрифт)."""
    from . import core
    d = max(core.duration(clip), 0.5)
    t = min(max(peak_t, 0.0), max(d - 0.2, 0.0))
    W, H = clip_size(clip)
    W, H = (1920, 1080) if W > H else (1080, 1920)
    aw, ah = W // 4, H // 4
    try:
        import cv2
        n = 8
        p = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", clip, "-vf",
                            f"fps={n}/{d:.3f},scale={aw}:{ah}", "-frames:v", str(n), "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                           capture_output=True, **core.NO_WINDOW)
        det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        best = 0
        for i in range(len(p.stdout) // (aw * ah)):
            img = np.frombuffer(p.stdout, np.uint8, aw * ah, i * aw * ah).reshape(ah, aw)
            f = det.detectMultiScale(img, 1.1, 5, minSize=(24, 24))
            a = max((r[2] * r[3] for r in f), default=0)
            if a > best:
                best, t = a, min((i + 0.5) * d / n, d - 0.1)
    except Exception:
        pass
    r = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", clip,
                        "-frames:v", "1", "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}",
                        "-q:v", "3", "-y", out_jpg], capture_output=True, **core.NO_WINDOW)
    if r.returncode or not os.path.isfile(out_jpg):
        raise RuntimeError("обложка не создана")
    font = find_font(cfg)
    if title and font:
        try:
            from PIL import Image, ImageDraw, ImageFont
            im = Image.open(out_jpg).convert("RGB")
            dr = ImageDraw.Draw(im)
            f = ImageFont.truetype(font, 84)
            lines, cur = [], ""
            for w in title.upper().split():
                if cur and dr.textlength(cur + " " + w, font=f) > W - 120:
                    lines.append(cur)
                    cur = w
                else:
                    cur = (cur + " " + w).strip()
            lines.append(cur)
            y = 200 if H > W else 70
            for ln in lines[:4]:
                x = (W - dr.textlength(ln, font=f)) / 2
                dr.text((x, y), ln, font=f, fill=(255, 229, 0), stroke_width=8, stroke_fill=(0, 0, 0))
                y += 104
            im.save(out_jpg, quality=90)
        except Exception:
            pass
    os.chmod(out_jpg, 0o644)
    return out_jpg


# ---------- звук: свуш, музыка ----------

def audio_graph(has_a, dur, keep, bad, zooms, cfg, music_idx, sfx):
    """Звуковая часть filter_complex, итоговая метка [aout]; None, если звука нет вообще.
    keep — оставленные куски (вырезание пауз), bad — [(с, по)] где глушим мат, zooms — моменты свуша."""
    norm, mus = cfg.get("norm_audio"), music_idx is not None
    zs = zooms if sfx else []
    if not (has_a or mus) or not (norm or mus or zs or keep or bad):
        return None
    fmt = "aformat=sample_rates=44100:channel_layouts=stereo"
    ch = []
    if bad:
        ch.append("volume=enable='" + "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in bad[:60]) + "':volume=0")
    if keep:
        ch += [f"aselect='{Remap(keep).select()}'", "asetpts=N/SR/TB"]
    ch.append(fmt)
    g = (f"[0:a]{','.join(ch)}[sp];" if has_a else f"anullsrc=r=44100:cl=stereo,atrim=0:{dur:.2f},{fmt}[sp];")
    cur = "[sp]"
    if zs:
        zs = zs[:8]
        g += (f"anoisesrc=d=0.45:c=pink:r=44100:a=0.7,highpass=f=500,lowpass=f=6000,afade=t=in:d=0.2,afade=t=out:st=0.2:d=0.25,"
              f"aformat=channel_layouts=stereo,volume=0.5,asplit={len(zs)}" + "".join(f"[w{i}]" for i in range(len(zs))) + ";")
        for i, t in enumerate(zs):
            ms = int(max(0, t) * 1000)
            g += f"[w{i}]adelay={ms}|{ms}[d{i}];"
        g += f"{cur}" + "".join(f"[d{i}]" for i in range(len(zs))) + f"amix=inputs={len(zs) + 1}:duration=first:dropout_transition=0,volume={len(zs) + 1}[sx];"
        cur = "[sx]"
    if mus:
        vol = num(cfg, "music_vol", 0.0, 1.0, 0.15)
        g += (f"{cur}asplit=2[s1][s2];[{music_idx}:a]{fmt},volume={vol:.3f}[mu];"
              f"[mu]adelay={int(num(cfg, 'music_at', 0.0, 600.0, 0.0) * 1000)}:all=1,afade=t=out:st={max(0.0, dur - 1.5):.2f}:d=1.5[mf];[mf][s1]sidechaincompress=threshold=0.04:ratio=10:attack=20:release=400[mc];"
              f"[s2][mc]amix=inputs=2:duration=first:dropout_transition=0,volume=2[mx];")
        cur = "[mx]"
    if norm:
        g += f"{cur}loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100[aout]"
    else:
        g += f"{cur}anull[aout]"
    return g


def swoosh_times(zooms):
    return [t + 0.1 for t in zooms]


# ---------- вставки: интро и концовка ----------

def wrap_clip(clip, intro="", outro=""):
    """Склеивает intro + клип + outro в один mp4 1080×1920 30 к/с со стерео-звуком (нет звука у вставки: тишина)."""
    from . import core
    parts = [p for p in (intro, clip, outro) if p]
    if len(parts) == 1:
        return
    for p in (intro, outro):
        if p and not os.path.isfile(p):
            raise FileNotFoundError("Вставка не найдена: " + p)
    fmt = "aformat=sample_rates=44100:channel_layouts=stereo"
    W, H = clip_size(clip)
    g, ins, seq = "", [], ""
    for i, p in enumerate(parts):
        d = core.duration(p)
        ins += ["-i", p]
        g += (f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30,setsar=1,"
              f"format=yuv420p,setpts=PTS-STARTPTS[v{i}];")
        g += (f"[{i}:a]{fmt},asetpts=PTS-STARTPTS[a{i}];" if has_audio(p) else
              f"anullsrc=r=44100:cl=stereo,atrim=0:{d:.3f},asetpts=PTS-STARTPTS[a{i}];")
        seq += f"[v{i}][a{i}]"
    tmp = clip + ".wrap.mp4"
    r = core._run([*ins, "-filter_complex", g + f"{seq}concat=n={len(parts)}:v=1:a=1[vo][ao]", "-map", "[vo]", "-map", "[ao]",
                   "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac",
                   "-b:a", "160k", "-movflags", "+faststart", "-y", tmp])
    if r.returncode:
        raise RuntimeError("вставки не склеились: " + r.stderr.strip()[-300:])
    os.replace(tmp, clip)


# ---------- выбор начала и бонус «хука» ----------

STARTERS = {"и", "а", "но", "это", "он", "она", "они", "потому", "поэтому", "тогда", "там"}


def extend_start(words, start, maxback=6.0):
    """Если клип начинается с «и/а/но/…» или с середины предложения, сдвигает начало к началу фразы (до maxback с назад).
    words — [(слово, с, по)] всего видео (абсолютное время)."""
    if not words:
        return start
    ph = []
    for cur in _phrases(words):
        ph.append(cur)
    k = next((i for i, p in enumerate(ph) if p[-1][2] > start + 0.05), None)
    if k is None:
        return start
    s0 = start

    def weak(i):
        w = ph[i][0][0].strip()
        if _norm(w) in STARTERS:
            return True
        prev_end = i > 0 and ph[i - 1][-1][0].rstrip().endswith((".", "?", "!", "…"))
        return bool(w) and w[0].islower() and not prev_end

    # клип начался внутри фразы: первое слово не её начало, тогда фраза и есть «начало» (его уже поправил snap)
    k0 = k
    while k > 0 and weak(k) and s0 - ph[k - 1][0][1] <= maxback:
        k -= 1
    return max(0.0, min(start, ph[k][0][1] - 0.1)) if k != k0 else start


def hook_strength(rms, words=None):
    """0..1: энергия первых 3 секунд (rms по секундам клипа) + вопрос/число/слова-крючки в начале речи."""
    e = 0.0
    if rms is not None and len(rms) >= 4:
        r = np.asarray(rms[:3], float).mean()
        e = float(min(1.0, max(0.0, (r / (np.asarray(rms, float).mean() + 1e-6) - 1) / 0.6)))
    t = 0.0
    if words:
        txt = _text([w for w in words if w[1] < 3.5])
        t = 1.0 if HOOK_RE.search(txt) or re.search(r"\bвот\b", txt, re.I) else 0.0
    return 0.6 * e + 0.4 * t


# ---------- рекламные баннеры (видео или картинка) ----------

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp")
BANNER_POS = {"top": "(W-w)/2:80", "bottom": "(W-w)/2:H-h-160", "center": "(W-w)/2:(H-h)/2",
              "top-right": "W-w-40:80", "bottom-right": "W-w-40:H-h-160"}
BG_KEY = {"green": ("0x00FF00", 0.35), "black": ("0x000000", 0.25), "white": ("0xFFFFFF", 0.25)}
_AFMT = "aformat=sample_rates=44100:channel_layouts=stereo"
_ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart", "-y"]


def _xy(v):
    """Центр баннера долями кадра или пусто."""
    try:
        return [max(0.0, min(1.0, float(v[0]))), max(0.0, min(1.0, float(v[1])))] if v else []
    except (TypeError, ValueError, IndexError, KeyError):
        return []


def _place(b, default):
    return f"W*{b['xy'][0]:.4f}-w/2:H*{b['xy'][1]:.4f}-h/2" if b.get("xy") else default


def clean_banners(v):
    """Баннеры связки: до 5, поля проверены (они попадают в ffmpeg). mode: over — поверх, stop — остановить клип и показать."""
    out = []
    for b in (v if isinstance(v, list) else [])[:50]:
        if len(out) >= 5:
            break
        if not isinstance(b, dict) or not str(b.get("file", "")).strip():
            continue

        def num(k, lo, hi, d):
            try:
                return max(lo, min(hi, float(b.get(k, d))))
            except (TypeError, ValueError):
                return d
        out.append({"file": str(b["file"]).strip()[:500], "mode": "stop" if b.get("mode") == "stop" else "over",
                    "at": num("at", 0, 3600, 0), "until": num("until", 0, 3600, 0), "size": int(num("size", 10, 100, 50)), "scale": int(num("scale", 30, 200, 100)),
                    "pos": b.get("pos") if b.get("pos") in BANNER_POS else "bottom", "dur": num("dur", 1, 30, 5),
                    "bg": b.get("bg") if b.get("bg") in BG_KEY or b.get("bg") == "auto" else "",
                    "loop": bool(b.get("loop")) and b.get("mode") != "stop", **({"xy": xy} if (xy := _xy(b.get("xy"))) else {})})
    return out


def green_screen(f):
    """Цвет хромакея, если реклама снята на зелёном фоне (смотрим углы первого кадра), иначе пусто."""
    from . import core
    px = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", f, "-frames:v", "1", "-vf",
                         "scale=16:16:flags=neighbor,format=rgb24", "-f", "rawvideo", "-"],
                        capture_output=True, **core.NO_WINDOW).stdout
    if len(px) < 768:
        return ""
    green = [c for c in (px[i * 3:i * 3 + 3] for i in (0, 15, 240, 255)) if c[1] > 180 and c[0] < 100 and c[2] < 100]
    return "0x%02X%02X%02X" % tuple(green[0]) if len(green) >= 3 else ""


def _bg(b):
    """Фильтр «убрать фон баннера»: хромакей по цвету. auto — цвет левого верхнего пикселя первого кадра."""
    from . import core
    k = b.get("bg")
    green = green_screen(b["file"])
    if green:  # зелёный фон убирается сам, что бы ни стояло в настройке
        c, sim = green, 0.3
    elif k in BG_KEY:
        c, sim = BG_KEY[k]
    elif k == "auto":
        r = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", b["file"], "-frames:v", "1",
                            "-vf", "format=rgb24,crop=1:1:0:0", "-f", "rawvideo", "-"], capture_output=True, **core.NO_WINDOW)
        if len(r.stdout) < 3:
            return ""
        c, sim = "0x%02X%02X%02X" % tuple(r.stdout[:3]), 0.25
    else:
        return ""
    return f",colorkey={c}:{sim}:0.1"


def alpha_info(f):
    """(есть ли прозрачность, ключи декодера). Обычный декодер webm прозрачность теряет, и фон становится чёрным."""
    from . import core
    s = subprocess.run([core.ffmpeg_exe(), "-hide_banner", "-i", f], capture_output=True, text=True, encoding="utf8",
                       errors="replace", **core.NO_WINDOW).stderr
    if re.search(r"alpha_mode\s*:\s*1", s, re.I):
        return True, ["-c:v", "libvpx-vp9" if "Video: vp9" in s else "libvpx"]
    return bool(re.search(r"Video:.*?(yuva|argb|rgba|bgra|abgr|gbrap)", s)), []


def _banner_src(b):
    """Входные ключи ffmpeg и длина баннера. Картинка показывается b['dur'] секунд."""
    from . import core
    f = b["file"]
    if not os.path.isfile(f):
        raise FileNotFoundError("Баннер не найден: " + f)
    if f.lower().endswith(IMG_EXT):
        d = float(b.get("dur", 5))
        return ["-loop", "1", "-framerate", "30", "-t", f"{d:.2f}", "-i", f], d, False
    d = core.duration(f)
    if d <= 0:
        raise ValueError("Баннер не читается: " + f)
    return [*alpha_info(f)[1], "-i", f], min(d, 60.0), has_audio(f)


def _banner_over(clip, b, total):
    """Баннер поверх клипа один раз: с секунды at до until (0 — пока не кончится сам)."""
    from . import core
    at = min(float(b["at"]), max(0.0, total - 0.5))
    ins, d, b_audio = _banner_src(b)
    end = min(float(b["until"]) if b["until"] > at else total, total)
    if b.get("loop"):  # повторять баннер, пока не кончится показ (для рекламы на весь ролик)
        d, b_audio = end - at, False
        ins = (["-loop", "1", "-framerate", "30", "-t", f"{d:.2f}", "-i", b["file"]] if b["file"].lower().endswith(IMG_EXT)
               else [*alpha_info(b["file"])[1], "-stream_loop", "-1", "-t", f"{d:.2f}", "-i", b["file"]])
    d = min(d, end - at)
    if d <= 0.05:
        return
    w = int(round(1080 * b["size"] * b["scale"] / 10000 / 2)) * 2
    g = (f"[1:v]scale={w}:-2,format=rgba{_bg(b)},setpts=PTS-STARTPTS+{at:.3f}/TB[b];"
         f"[0:v][b]overlay={_place(b, BANNER_POS[b['pos']])}:enable='between(t,{at:.3f},{at + d:.3f})':eof_action=pass[vo]")
    maps = ["-map", "[vo]"]
    if has_audio(clip):
        if b_audio:
            ms = int(at * 1000)
            g += (f";[1:a]{_AFMT},atrim=0:{d:.3f},asetpts=PTS-STARTPTS,adelay={ms}|{ms}[ba];"
                  f"[0:a]{_AFMT}[ca];[ca][ba]amix=inputs=2:duration=first:normalize=0[ao]")
            maps += ["-map", "[ao]"]
        else:
            maps += ["-map", "0:a"]
    tmp = clip + ".bn.mp4"
    r = core._run(["-i", clip, *ins, "-filter_complex", g, *maps, *_ENC, tmp])
    if r.returncode:
        raise RuntimeError("баннер не наложился: " + r.stderr.strip()[-300:])
    os.replace(tmp, clip)


def _banner_stop(clip, b, total):
    """Останавливает клип на секунде at (кадр темнеет), играет баннер и продолжает клип с того же места."""
    from . import core
    t = max(0.5, min(float(b["at"]), total - 0.5))
    ins, d, b_audio = _banner_src(b)
    w = int(round(1080 * b["size"] * b["scale"] / 10000 / 2)) * 2
    norm = "fps=30,setsar=1,format=yuv420p"
    g = (f"[0:v]trim=0:{t:.3f},setpts=PTS-STARTPTS,{norm}[v1];"
         f"[0:v]trim=start={t:.3f},setpts=PTS-STARTPTS,{norm}[v3];"
         f"[0:v]trim=start={t:.3f},setpts=PTS-STARTPTS,select=eq(n\\,0),loop=loop=-1:size=1,trim=duration={d:.3f},"
         f"setpts=PTS-STARTPTS,fps=30,format=yuv420p[fz];"
         f"[1:v]scale={w}:-2,format=rgba{_bg(b)},setpts=PTS-STARTPTS[bv];[fz][bv]overlay={_place(b, '(W-w)/2:(H-h)/2')}:eof_action=pass,"
         f"setsar=1,format=yuv420p[v2];")
    clip_a = has_audio(clip)
    ca = "[0:a]" if clip_a else "[2:a]"
    g += (f"{ca}{_AFMT},atrim=0:{t:.3f},asetpts=PTS-STARTPTS[a1];{ca}{_AFMT},atrim=start={t:.3f},asetpts=PTS-STARTPTS[a3];")
    g += (f"[1:a]{_AFMT},atrim=0:{d:.3f},asetpts=PTS-STARTPTS[a2];" if b_audio else
          f"anullsrc=r=44100:cl=stereo,atrim=0:{d:.3f},asetpts=PTS-STARTPTS[a2];")
    sil = [] if clip_a else ["-f", "lavfi", "-t", f"{total:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
    tmp = clip + ".bn.mp4"
    r = core._run(["-i", clip, *ins, *sil, "-filter_complex", g + "[v1][a1][v2][a2][v3][a3]concat=n=3:v=1:a=1[vo][ao]",
                   "-map", "[vo]", "-map", "[ao]", *_ENC, tmp])
    if r.returncode:
        raise RuntimeError("баннер не вставился: " + r.stderr.strip()[-300:])
    os.replace(tmp, clip)


def apply_banners(clip, banners):
    """Баннеры «поверх» кладутся первыми (время по исходному клипу), потом вставки с остановкой с конца к началу,
    чтобы секунды ранних вставок не сдвигались."""
    from . import core
    bs = clean_banners(banners)
    for b in [x for x in bs if x["mode"] == "over"]:
        _banner_over(clip, b, core.duration(clip))
    for b in sorted((x for x in bs if x["mode"] == "stop"), key=lambda x: -x["at"]):
        _banner_stop(clip, b, core.duration(clip))


def respeed(clip, speed):
    """Ускоряет или замедляет готовый клип вместе со звуком и субтитрами."""
    from . import core
    tmp = clip + ".speed.mp4"
    a = ["-filter:a", f"atempo={speed:.3f}", "-c:a", "aac", "-b:a", "160k"] if has_audio(clip) else []
    r = core._run(["-i", clip, "-filter:v", f"setpts=PTS/{speed:.3f},fps=30", *a, "-c:v", "libx264", "-preset", "veryfast",
                   "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-y", tmp])
    if r.returncode:
        raise RuntimeError("скорость не изменилась: " + r.stderr.strip()[-300:])
    os.replace(tmp, clip)

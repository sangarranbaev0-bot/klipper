"""Защитные мелочи: запись файлов настроек, проверка настроек из API, вычистка токенов из текста."""
import json
import secrets
import os
import re
import tempfile
import threading
import time

_lock = threading.Lock()
HEX = re.compile(r"#?[0-9a-fA-F]{6}")
# ключи, которых нет в DEFAULTS, но которые интерфейс вправе сохранять
EXTRA = {"out_dir", "last_source"}
RECT_KEYS = {"facecam": 4, "frame2": 4, "blur_areas": None}


def write_json(path, obj):
    """Атомарная запись: сначала во временный файл (права 0600), потом замена. Читатель не увидит половину файла."""
    data = json.dumps(obj, ensure_ascii=False)
    with _lock:
        d = os.path.dirname(str(path)) or "."
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".klipper_")
        try:
            with os.fdopen(fd, "w", encoding="utf8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            for i in range(20):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:  # Windows: файл в этот миг читают
                    if i == 19:
                        raise
                    time.sleep(0.05)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


def redact(text):
    """Убирает токен Telegram (bot123:ABC…) и ключи из текста ошибок и логов."""
    text = re.sub(r"bot\d+:[\w-]+", "bot***", str(text))
    text = re.sub(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b", "***", text)  # токен Telegram без префикса bot
    text = re.sub(r"(?i)bearer\s+[\w.~+/=-]+", "Bearer ***", text)
    text = re.sub(r'(?i)("?(?:api[_-]?key|token|secret|password)"?\s*[:=]\s*)"[^"]*"', r'\1"***"', text)
    return re.sub(r"(?i)(token|secret|key)=([^&\s]+)", r"\1=***", text)


def _rect(v):
    r = [float(x) for x in v]
    if len(r) != 4 or not all(0 <= x <= 1 for x in r):
        raise ValueError
    return r


# ключи, которые входят в пресет: поиск моментов и оформление (токены, каналы и пути публикации не входят)
LOOK = ["ai_pick", "layout", "facecam", "frame2", "cam_size", "subtitles", "sub_font", "sub_size", "sub_style", "sub_pos", "sub_dy", "sub_emoji", "sub_highlight",
        "sub_highlight_color", "top_text", "hook_text", "hook_secs", "mask_profanity", "filler_video", "font_dir", "crf",
        "whisper_model", "clips", "len_min", "pre", "post", "min_gap", "skip_casino", "no_repeat", "words", "word_boost", "chat_weight",
        "audio_weight", "find_loud", "find_shots", "find_laugh", "find_scream", "find_hit", "find_wow",
        "fx_zoom", "fx_tilt", "fx_hue", "fx_grain", "fx_vignette", "fx_sharpen", "fx_border", "fx_border_color",
        "fx_progress", "fx_progress_color", "fx_random", "fx_autozoom", "autozoom_pct", "cut_pauses", "particles",
        "blur_areas", "blur_on", "blur_auto", "overlay_image", "overlay_pos", "overlay_size", "ad_file", "ad_when", "norm_audio", "music_file",
        "music_vol", "sfx", "intro_file", "outro_file"]
PSTR = ("name", "tg_token", "tg_chat", "yt_secrets", "yt_title", "yt_desc", "yt_tags", "caption", "preset")
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


FORMATS = ("shorts", "video", "compilation")


def clean_profiles(v):
    """Профили публикации: известные поля, свой id, не больше 30."""
    out, seen = [], set()
    for p in list(v)[:30]:
        if not isinstance(p, dict):
            continue
        pid = re.sub(r"[^a-z0-9]", "", str(p.get("id", "")).lower())[:16] or secrets.token_hex(4)
        if pid in seen:
            continue
        seen.add(pid)
        q = {"id": pid}
        for k in PSTR:
            q[k] = str(p.get(k, ""))[:500]
        q["yt_privacy"] = p.get("yt_privacy") if p.get("yt_privacy") in ("private", "unlisted", "public") else "private"
        for k in ("tg_auto", "yt_auto", "tt_auto", "tg_as_file", "ask"):
            q[k] = bool(p.get(k))
        try:
            q["max_clips"] = max(0, min(50, int(p.get("max_clips") or 0)))
        except (TypeError, ValueError):
            q["max_clips"] = 0
        q["video_format"] = p.get("video_format") if p.get("video_format") in FORMATS else ""
        from .extras import clean_banners
        ads = p.get("ads")
        if ads is None and p.get("ad_image"):  # баннер из версии 1.1.1: одна картинка поверх всего клипа
            ads = [{"file": p["ad_image"], "mode": "over", "size": p.get("ad_size", 60), "pos": p.get("ad_pos", "bottom")}]
        q["ads"] = clean_banners(ads)
        q["ad_time"] = p.get("ad_time") if p.get("ad_time") in ("start", "middle", "late") else ""
        q["ad_pause"] = p.get("ad_pause") if p.get("ad_pause") in ("yes", "no") else ""
        for k, ok in (("sources", lambda x: True), ("publish_times", TIME.fullmatch)):
            lst = p.get(k) if isinstance(p.get(k), list) else []
            q[k] = [str(x).strip()[:300] for x in lst if str(x).strip() and ok(str(x).strip())][:50]
        out.append(q)
    return out


def clean_settings(src, defaults):
    """Оставляет только известные ключи нужного типа. Значения, которые попадут в ffmpeg, проверяются строго."""
    out = {}
    for k, v in (src or {}).items():
        if k not in defaults and k not in EXTRA:
            continue
        d = defaults.get(k)
        try:
            if k in ("fx_border_color", "fx_progress_color"):
                if not HEX.fullmatch(str(v)):
                    continue
                v = str(v)
            elif k == "profiles":
                v = clean_profiles(v)
            elif k in ("facecam", "frame2"):
                v = _rect(v) if v else v
            elif k == "blur_areas":
                v = [_rect(r) for r in v]
            elif k == "particles":
                if v not in ("", "snow", "sparks", "embers"):
                    continue
            elif k == "video_format":
                if v not in FORMATS:
                    continue
            elif k == "sub_pos":
                if v not in ("top", "middle", "bottom"):
                    continue
            elif k == "overlay_pos":
                if v not in ("bottom", "top", "center", "top-right", "bottom-right"):
                    continue
            elif isinstance(d, bool):
                v = bool(v)
            elif isinstance(d, int):
                v = int(v)
            elif isinstance(d, float):
                v = float(v)
            elif isinstance(d, str) and not isinstance(v, str):
                continue
            elif isinstance(d, list) and not isinstance(v, list):
                continue
        except (TypeError, ValueError):
            continue
        out[k] = v
    return out


def ass_text(s):
    """Текст для субтитров без переводов строк и тегов."""
    return re.sub(r"[\r\n{}\\]", " ", str(s)).strip()


SERVICE = "Klipper"


def secret_set(name, value):
    """Кладёт секрет в системное хранилище (Windows Credential Manager, macOS Keychain). False, если его нет."""
    try:
        import keyring
        keyring.set_password(SERVICE, name, value)
        return True
    except Exception:
        return False


def secret_get(name):
    try:
        import keyring
        return keyring.get_password(SERVICE, name) or ""
    except Exception:
        return ""

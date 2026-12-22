"""Защитные мелочи: запись файлов настроек, проверка настроек из API, вычистка токенов из текста."""
import json
import os
import re
import tempfile
import threading

_lock = threading.Lock()
HEX = re.compile(r"#?[0-9a-fA-F]{6}")
# ключи, которых нет в DEFAULTS, но которые интерфейс вправе сохранять
EXTRA = {"out_dir", "last_source"}
RECT_KEYS = {"facecam": 4, "blur_areas": None}


def write_json(path, obj):
    """Атомарная запись: сначала во временный файл (права 0600), потом замена. Читатель не увидит половину файла."""
    data = json.dumps(obj, ensure_ascii=False)
    with _lock:
        d = os.path.dirname(str(path)) or "."
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".klipper_")
        try:
            with os.fdopen(fd, "w", encoding="utf8") as f:
                f.write(data)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


def redact(text):
    """Убирает токен Telegram (bot123:ABC…) и ключи из текста ошибок и логов."""
    text = re.sub(r"bot\d+:[\w-]+", "bot***", str(text))
    return re.sub(r"(?i)(token|secret|key)=([^&\s]+)", r"\1=***", text)


def _rect(v):
    r = [float(x) for x in v]
    if len(r) != 4 or not all(0 <= x <= 1 for x in r):
        raise ValueError
    return r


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
            elif k == "facecam":
                v = _rect(v) if v else v
            elif k == "blur_areas":
                v = [_rect(r) for r in v]
            elif k == "particles":
                if v not in ("", "snow", "sparks"):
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

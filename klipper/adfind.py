"""Поиск рекламы букмекеров и казино по надписям на кадре: найденные места потом размываются."""
import re
import subprocess

import numpy as np

# только явные названия: короткие слова вроде «leon» или «stake» встречаются и в самой игре
BRANDS = re.compile(r"1x\s?bet|1хбет|f[o0]nbet|фонбет|winline|винлайн|pin[\s\-]?up|betboom|бетбум|melbet|мелбет|betcity|бетсити|"
                    r"1win|1вин|mostbet|мостбет|лига\s?ставок|olimpbet|олимпбет|marathonbet|parimatch|casino|казино", re.I)
W, H = 1280, 720
_engine = None


def _read(img):
    """[(четыре угла, текст)] на кадре. Без библиотеки распознавания ничего не находим."""
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _engine = RapidOCR()
    return [(r[0], r[1]) for r in _engine(img)[0] or []]


def frame(ffmpeg, src, t, **kw):
    raw = subprocess.run([ffmpeg, "-loglevel", "error", "-ss", f"{max(0.0, t):.2f}", "-i", src, "-frames:v", "1",
                          "-vf", f"scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True, **kw).stdout
    return np.frombuffer(raw, np.uint8).reshape(H, W, 3) if len(raw) == W * H * 3 else None


def rects(found, pad=0.6):
    """Надписи с названиями букмекеров → области [x, y, ширина, высота] долями кадра, с запасом под логотип."""
    out = []
    for box, text in found:
        if not BRANDS.search(text):
            continue
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        dx, dy = (max(xs) - min(xs)) * pad / 2, (max(ys) - min(ys)) * pad
        x0, y0 = max(0.0, (min(xs) - dx) / W), max(0.0, (min(ys) - dy) / H)
        x1, y1 = min(1.0, (max(xs) + dx) / W), min(1.0, (max(ys) + dy) / H)
        out.append([x0, y0, x1, y1])
    return out


def merge(boxes):
    """Пересекающиеся области с разных кадров объединяются в одну. [x0, y0, x1, y1] → [x, y, ширина, высота]."""
    done = []
    for b in boxes:
        b = list(b)
        while hit := next((d for d in done if b[0] <= d[2] and d[0] <= b[2] and b[1] <= d[3] and d[1] <= b[3]), None):
            done.remove(hit)
            b = [min(b[0], hit[0]), min(b[1], hit[1]), max(b[2], hit[2]), max(b[3], hit[3])]
        done.append(b)
    return [[round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)] for x0, y0, x1, y1 in done]


def find(ffmpeg, src, start, dur, **kw):
    """Области рекламы по трём кадрам клипа."""
    boxes = []
    for part in (0.1, 0.5, 0.9):
        img = frame(ffmpeg, src, start + dur * part, **kw)
        if img is not None:
            boxes += rects(_read(img))
    return merge(boxes)[:8]

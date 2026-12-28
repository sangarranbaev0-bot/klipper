"""Раскладка «Диалог»: кадр 9:16 переключается на камеру того, кто говорит.
Говорящего узнаём по движению рта, пока в записи есть звук."""
import subprocess

import numpy as np

from . import core

W, H, FPS = 960, 540, 8
STEP = 4        # решение раз в полсекунды (4 кадра)
HOLD = 3        # не переключаемся чаще, чем раз в 1,5 с


def _frames(src, a, dur, fps):
    p = subprocess.Popen([core.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", str(a), "-t", str(dur), "-i", src,
                          "-vf", f"fps={fps},scale={W}:{H}", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                         stdout=subprocess.PIPE, **core.NO_WINDOW)
    with p:
        while len(raw := p.stdout.read(W * H)) == W * H:
            yield np.frombuffer(raw, np.uint8).reshape(H, W)


def faces(src, a, dur):
    """Люди в кадре: [(x, y, w, h)] в точках 960×540, слева направо. Случайные срабатывания отсеяны."""
    import cv2
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    groups, n = [], 0
    for img in _frames(src, a, dur, 2):
        n += 1
        for x, y, w, h in det.detectMultiScale(img, 1.1, 6, minSize=(28, 28)):
            for g in groups:
                gx, gy, gw, gh = g[-1]
                if abs(x + w / 2 - gx - gw / 2) < gw * .8 and abs(y + h / 2 - gy - gh / 2) < gh * .8:
                    g.append((x, y, w, h))
                    break
            else:
                groups.append([(x, y, w, h)])
    keep = sorted((g for g in groups if len(g) >= max(2, n * .2)), key=len, reverse=True)[:4]
    return sorted(tuple(int(v) for v in np.median(np.array(g), axis=0)) for g in keep)


def mouth_motion(src, a, dur, boxes):
    """Насколько шевелится рот каждого, по полсекунды. Движение всей головы вычитается (по области глаз)."""
    prev, rows = None, []
    for img in _frames(src, a, dur, FPS):
        img = img.astype(np.int16)
        row = [0.0] * len(boxes)
        if prev is not None:
            d = np.abs(img - prev)
            for i, (x, y, w, h) in enumerate(boxes):
                mouth = d[y + h * 62 // 100:y + h * 95 // 100, x + w // 4:x + w * 3 // 4]
                eyes = d[y + h // 5:y + h // 2, x + w // 8:x + w * 7 // 8]
                row[i] = max(0.0, float(mouth.mean() - .6 * eyes.mean()))
        rows.append(row)
        prev = img
    n = len(rows) // STEP
    return np.array(rows[:n * STEP]).reshape(n, STEP, len(boxes)).mean(axis=1) if n else np.zeros((0, len(boxes)))


def shots(scores, loud):
    """[(начало в секундах, номер человека)]. В тишине и при сомнении камера остаётся на месте."""
    if not len(scores):
        return [(0.0, 0)]
    voiced = scores[loud] if loud.any() else scores
    cur = int(voiced[:HOLD * 2].mean(axis=0).argmax())
    out, last = [(0.0, cur)], 0
    for i in range(len(scores)):
        near = scores[i:i + 2].mean(axis=0)  # чуть смотрим вперёд: переключение без опоздания
        best = int(near.argmax())
        if loud[i] and best != cur and i - last >= HOLD and near[best] > near[cur] * 1.4 + .5:
            cur, last = best, i
            out.append((i * STEP / FPS, cur))
    return out


def plan(src, a, b):
    """Лица и порядок кадров клипа. Никого не нашли: ([], [])."""
    dur = b - a
    boxes = faces(src, a, dur)
    if len(boxes) < 2:
        return boxes, [(0.0, 0)] if boxes else []
    scores = mouth_motion(src, a, dur, boxes)
    x = core.extras.decode(src, a, dur)
    n = len(scores)
    rms = np.array([np.sqrt(np.mean(c * c)) if c.size else 0.0 for c in np.array_split(x, n)]) if n and x.size else np.ones(n)
    loud = rms > max(float(rms.mean()) * .5, 1e-3)
    return boxes, shots(scores, loud)


def graph(boxes, cuts, keep=None, h=1920):
    """Фильтр ffmpeg: окно 9:16 вокруг лица говорящего. keep — куски, оставшиеся после вырезания пауз."""
    if not boxes:
        return f"scale=1080:{h}:force_original_aspect_ratio=increase,crop=1080:{h}"
    if keep:  # время переключений переносим в ролик без пауз
        cuts = [(sum(max(0.0, min(t, e) - s) for s, e in keep), i) for t, i in cuts]
    face = max(float(np.median([bx[3] for bx in boxes])), 40.0)
    wide = h < 1000  # окно вебки низкое и широкое: берём меньше по высоте, чтобы лицо не стало мелким
    zh = min(face * (2.2 if wide else 3.4) / H, 1.0)  # высота окна долей кадра
    size = f"'min(iw,ih*{zh:.4f}*{1080 / h:.4f})':'ih*{zh:.4f}'"

    def pos(axis):
        full, out, val = ("iw", "out_w", lambda bx: (bx[0] + bx[2] / 2) / W) if axis == "x" else \
                         ("ih", "out_h", lambda bx: (bx[1] + bx[3] * (.55 if wide else .7)) / H)
        parts = []
        for k, (t, i) in enumerate(cuts):
            end = cuts[k + 1][0] if k + 1 < len(cuts) else 1e6
            parts.append(f"gte(t,{t:.2f})*lt(t,{end:.2f})*{val(boxes[i]):.4f}")
        return f"'min(max({full}*({'+'.join(parts)})-{out}/2,0),{full}-{out})'"
    return f"crop={size}:{pos('x')}:{pos('y')},scale=1080:{h}"

"""Генератор залипалок: свои «залипательные» анимации для нижней части кадра (1080×612, по кругу).

Рисуем OpenCV, кадры отдаём ffmpeg в mp4. Звука нет: в клип идёт звук игры.
"""
import colorsys
import os
import threading
import math
import random
import subprocess

import cv2
import numpy as np

from .core import NO_WINDOW, ffmpeg_exe

W, H, FPS = 1080, 612, 30
CX, CY = W // 2, H // 2
STYLES = {"rings": "Побег из колец", "balls": "Шарики в круге"}


def _col(h, v=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1, 0.75, v)
    return int(b * 255), int(g * 255), int(r * 255)


def _glow(img):
    return cv2.addWeighted(img, 1.0, cv2.GaussianBlur(cv2.resize(img, (W // 4, H // 4)), (0, 0), 3)
                           .repeat(4, 0).repeat(4, 1)[:H, :W], 0.8, 0)


def _rings(rng, n_frames):
    """Шарик с гравитацией ищет щель во вращающихся кольцах и вылетает наружу; кольцо за ним пропадает."""
    def fresh():
        rs = [70 + 38 * i for i in range(6)]
        return rs, [rng.uniform(0, 6.28) for _ in rs], [(1 if i % 2 else -1) * rng.uniform(0.6, 1.3) for i in range(6)]
    rs, ph, sp = fresh()
    idx, p, v, hue = 0, np.array([0.0, 20.0]), np.array([rng.uniform(-80, 80), 0.0]), rng.random()
    t, gap, thick, br = 0.0, 0.5, 5, 9
    for _ in range(n_frames):
        for _ in range(6):
            dt = 1 / FPS / 6
            t += dt
            v[1] += 520 * dt
            p = p + v * dt
            if idx < len(rs):
                d = float(np.hypot(*p)) + 1e-6
                a = (math.atan2(p[1], p[0]) - (ph[idx] + sp[idx] * t) + math.pi) % (2 * math.pi) - math.pi
                inside_gap = abs(a) < gap
                if d + br >= rs[idx] - thick and not inside_gap and d < rs[idx]:
                    n = p / d
                    v -= 2 * np.dot(v, n) * n
                    v *= 1.03
                    p = n * (rs[idx] - thick - br)
                    hue += 0.02
                elif d - br > rs[idx] + thick:
                    idx += 1  # вылетел через щель, кольцо исчезает
                    v *= 0.5
            elif np.hypot(*p) > 330:
                rs, ph, sp = fresh()
                idx, p, v = 0, np.array([0.0, 0.0]), np.array([rng.uniform(-80, 80), 0.0])
            sp_ = np.hypot(*v)
            if sp_ > 700:
                v *= 700 / sp_
        img = np.zeros((H, W, 3), np.uint8)
        for i in range(idx, len(rs)):
            c = _col(hue + i * 0.07)
            a0 = math.degrees(ph[i] + sp[i] * t)
            cv2.ellipse(img, (CX, CY), (rs[i], rs[i]), 0, a0 + math.degrees(gap), a0 + 360 - math.degrees(gap),
                        c, thick, cv2.LINE_AA)
        cv2.circle(img, (int(CX + p[0]), int(CY + p[1])), br, (255, 255, 255), -1, cv2.LINE_AA)
        yield _glow(img)


def _balls(rng, n_frames):
    """Шарики летают в круге, на каждый удар о стенку появляется новый."""
    R, br = 270, 8
    balls = [[np.array([0.0, 0.0]), np.array([rng.uniform(-300, 300), rng.uniform(-300, 300)]), 0.0]]
    trail = np.zeros((H, W, 3), np.uint8)
    for f in range(n_frames):
        new = []
        for b in balls:
            b[0] = b[0] + b[1] / FPS
            d = float(np.hypot(*b[0]))
            if d + br >= R:
                n = b[0] / d
                b[1] = b[1] - 2 * np.dot(b[1], n) * n
                b[0] = n * (R - br)
                b[2] += 0.03
                if len(balls) + len(new) < 70:
                    ang = rng.uniform(0, 6.28)
                    new.append([b[0].copy(), 280 * np.array([math.cos(ang), math.sin(ang)]), b[2] + 0.1])
        balls += new
        trail = (trail * 0.6).astype(np.uint8)
        for b in balls:
            cv2.circle(trail, (int(CX + b[0][0]), int(CY + b[0][1])), br, _col(b[2]), -1, cv2.LINE_AA)
        img = trail.copy()
        cv2.circle(img, (CX, CY), R + 3, (200, 200, 200), 2, cv2.LINE_AA)
        yield _glow(img)


def generate(style, out, seconds=45, seed=None):
    if style not in STYLES:
        raise ValueError("Стиль: " + ", ".join(STYLES))
    rng = random.Random(seed)
    gen = {"rings": _rings, "balls": _balls}[style](rng, int(seconds * FPS))
    p = subprocess.Popen([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                          "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                          "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-y", out],
                         stdin=subprocess.PIPE, **NO_WINDOW)
    for fr in gen:
        p.stdin.write(fr.tobytes())
    p.stdin.close()
    if p.wait():
        raise RuntimeError("ffmpeg не смог собрать залипалку")
    return out


_PARTICLES = threading.Lock()


def particles_file(kind):
    with _PARTICLES:  # два клипа режутся одновременно
        return _particles(kind)


def default_file():
    """Залипалка на случай, когда своя не выбрана: рисуется один раз."""
    out = os.path.join(os.path.expanduser("~"), ".klipper_filler_default.mp4")
    with _PARTICLES:
        if not os.path.exists(out):
            generate("rings", out + ".part.mp4", 30, seed=7)
            os.replace(out + ".part.mp4", out)
    return out


def _particles(kind):
    if kind not in ("snow", "sparks", "embers"):
        raise ValueError("Частицы: snow, sparks или embers")
    """Зацикленный ролик 1080×1920 на чёрном фоне: снег или искры. Кладётся поверх экраном (чёрное не видно)."""
    out = os.path.join(os.path.expanduser("~"), f".klipper_particles_{kind}.mp4")
    if os.path.exists(out):
        return out
    rng = np.random.default_rng(7)
    n = 160
    x, y = rng.uniform(0, 1080, n), rng.uniform(0, 1920, n)
    r = rng.uniform(1.5, 5, n)
    vy = rng.uniform(80, 200, n) * (1 if kind == "snow" else -1.6 if kind == "sparks" else -0.6)   # снег падает, искры быстро и огоньки медленно летят вверх
    vx = rng.uniform(-30, 30, n)
    sec = 8  # (1920+400)/vy не обязательно целое: зацикливание по краю экрана, шов почти не виден

    def frames():
        nonlocal x, y
        for _ in range(sec * 30):
            x = (x + vx / 30 + 10 * np.sin(y / 120)) % 1080
            y = (y + vy / 30) % 1920
            img = np.zeros((1920, 1080, 3), np.uint8)
            for i in range(n):
                c = (255, 255, 255) if kind == "snow" else (60, 170, 255) if kind == "sparks" else (40, 120, 255)
                cv2.circle(img, (int(x[i]), int(y[i])), int(r[i]), c, -1, cv2.LINE_AA)
            yield cv2.GaussianBlur(img, (0, 0), 1.2)
    p = subprocess.Popen([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                          "-s", "1080x1920", "-r", "30", "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                          "-crf", "22", "-pix_fmt", "yuv420p", "-y", out + ".tmp.mp4"], stdin=subprocess.PIPE, **NO_WINDOW)
    for fr in frames():
        p.stdin.write(fr.tobytes())
    p.stdin.close()
    if p.wait():
        raise RuntimeError("не удалось создать ролик частиц")
    os.replace(out + ".tmp.mp4", out)  # недописанный файл не должен остаться в кэше
    return out

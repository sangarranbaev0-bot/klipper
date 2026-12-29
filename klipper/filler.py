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
STYLES = {"rings": "Побег из колец", "balls": "Шарики в круге", "runner": "Бегун по дорожкам",
          "parkour": "Паркур по блокам", "plinko": "Шарики через гвоздики", "tower": "Башня из блоков"}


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


def _runner(rng, n_frames):
    """Кубик бежит по трём дорожкам и уходит от препятствий, собирая монеты."""
    hy, y0 = 150, 520  # горизонт и место бегуна
    def pos(lane, z):  # z: 0 у бегуна, 1 на горизонте
        k = 1 / (1 + 4 * z)
        return CX + lane * 260 * k, hy + (y0 - hy) * k, k
    things, x, lane, hue = [], 0.0, 0, rng.random()
    for f in range(n_frames):
        if f % 14 == 0:  # в каждом ряду одна дорожка свободна от препятствий
            free = rng.choice((-1, 0, 1))
            things += [[l, 1.6, "coin" if l == free else "box"] for l in (-1, 0, 1) if l == free or rng.random() < .6]
        for t in things:
            t[1] -= 0.75 / FPS
        near = [t for t in things if t[2] == "coin" and t[1] > -0.02]
        if near:
            lane = min(near, key=lambda t: t[1])[0]
        x += (lane - x) * 0.25
        things = [t for t in things if t[1] > -0.1 and not (t[2] == "coin" and t[1] < 0.02)]
        img = np.full((H, W, 3), (40, 20, 15), np.uint8)
        cv2.fillConvexPoly(img, np.array([(CX - 60, hy), (CX + 60, hy), (CX + 520, H), (CX - 520, H)]), (60, 45, 40))
        for i in range(12):
            z = ((i * 0.15 - f * 0.75 / FPS) % 1.8)
            for l in (-0.5, 0.5):
                px, py, k = pos(l, z)
                cv2.line(img, (int(px), int(py)), (int(px), int(py + 40 * k * k)), (220, 220, 220), max(1, int(8 * k)), cv2.LINE_AA)
        for l, z, kind in sorted(things, key=lambda t: -t[1]):
            px, py, k = pos(l, z)
            if kind == "coin":
                cv2.circle(img, (int(px), int(py - 50 * k)), max(2, int(34 * k)), (0, 200, 255), -1, cv2.LINE_AA)
            else:
                cv2.rectangle(img, (int(px - 90 * k), int(py - 150 * k)), (int(px + 90 * k), int(py)), _col(hue + l * .1), -1)
        px, py, _ = pos(x, 0)
        jump = abs(math.sin(f * 0.35)) * 14
        cv2.rectangle(img, (int(px - 45), int(py - 120 - jump)), (int(px + 45), int(py - 30 - jump)), (240, 240, 240), -1)
        for side in (-1, 1):
            cv2.line(img, (int(px + side * 22), int(py - 30 - jump)), (int(px + side * (22 + 14 * math.sin(f * .7 * side))), int(py)), (240, 240, 240), 16, cv2.LINE_AA)
        yield img


def _parkour(rng, n_frames):
    """Кубик прыгает по блокам, камера едет за ним."""
    JUMP = 22  # кадров на прыжок
    blocks = [(200.0, 420.0, rng.random())]
    def more():
        x, y, _ = blocks[-1]
        blocks.append((x + rng.uniform(190, 280), min(500, max(260, y + rng.uniform(-90, 90))), rng.random()))
    for _ in range(8):
        more()
    for f in range(n_frames):
        i, k = divmod(f, JUMP)
        while len(blocks) < i + 9:
            more()
        (x1, y1, _), (x2, y2, _) = blocks[i], blocks[i + 1]
        k /= JUMP
        px, py = x1 + (x2 - x1) * k, y1 + (y2 - y1) * k - math.sin(math.pi * k) * 140
        cam = px - 330
        img = np.full((H, W, 3), (235, 200, 140), np.uint8)
        for n in range(6):  # облака
            cv2.ellipse(img, (int((n * 260 - cam * 0.2) % (W + 200)) - 100, 70 + (n * 53) % 130), (90, 30), 0, 0, 360, (255, 245, 235), -1, cv2.LINE_AA)
        for x, y, h in blocks[max(0, i - 3):i + 9]:
            a, b = int(x - cam - 60), int(x - cam + 60)
            cv2.rectangle(img, (a, int(y)), (b, H), (50, 80, 130), -1)
            cv2.rectangle(img, (a, int(y)), (b, int(y) + 28), _col(0.25 + h * 0.15, 0.85), -1)
            cv2.rectangle(img, (a, int(y)), (b, H), (30, 45, 70), 3)
        c = (int(px - cam), int(py - 34))
        cv2.fillConvexPoly(img, cv2.boxPoints((c, (60, 60), 360 * k)).astype(np.int32), (60, 60, 240), cv2.LINE_AA)
        yield img


def _plinko(rng, n_frames):
    """Шарики сыплются через ряды гвоздиков."""
    pins = np.array([(90 + c * 100 + (r % 2) * 50, 130 + r * 75) for r in range(6) for c in range(10 - r % 2)], float)
    balls, hue = [], rng.random()
    for f in range(n_frames):
        if f % 5 == 0:
            balls.append([np.array([CX + rng.uniform(-60, 60), -10.0]), np.array([rng.uniform(-40, 40), 0.0]), hue + f / 600])
        img = np.full((H, W, 3), (30, 15, 20), np.uint8)
        for p in pins:
            cv2.circle(img, (int(p[0]), int(p[1])), 9, (210, 210, 210), -1, cv2.LINE_AA)
        for b in balls:
            for _ in range(3):
                b[1][1] += 900 / FPS / 3
                b[0] += b[1] / FPS / 3
                d = b[0] - pins
                dist = np.hypot(d[:, 0], d[:, 1])
                j = int(dist.argmin())
                if dist[j] < 25:
                    n = d[j] / (dist[j] + 1e-6)
                    b[1] = (b[1] - 2 * min(0.0, np.dot(b[1], n)) * n) * 0.65 + [rng.uniform(-20, 20), 0]
                    b[0] = pins[j] + n * 25
                if not 16 < b[0][0] < W - 16:
                    b[1][0] *= -0.8
                    b[0][0] = min(W - 16, max(16, b[0][0]))
            cv2.circle(img, (int(b[0][0]), int(b[0][1])), 16, _col(b[2]), -1, cv2.LINE_AA)
        balls = [b for b in balls if b[0][1] < H + 20]
        yield _glow(img)


def _tower(rng, n_frames):
    """Блок ездит из стороны в сторону и падает на башню, лишнее отрезается."""
    TALL, FALL = 46, 26
    stack, hue = [(CX - 200.0, 400.0)], rng.random()
    x, w, t = 0.0, 400.0, 0
    drop = rng.randint(20, 40)
    for _ in range(n_frames):
        t += 1
        px, pw = stack[-1]
        if t < drop:  # едет и в момент падения оказывается почти ровно над башней
            x = px + math.sin((t - drop) * 0.12) * 260 + off if t > 1 else x
        if t == 1:
            off = rng.uniform(-28, 28)
            x = px + math.sin((t - drop) * 0.12) * 260 + off
        if t >= drop:
            left, right = max(x, px), min(x + w, px + pw)
            stack.append((left, right - left))
            w, t, drop = right - left, 0, rng.randint(20, 40)
            if w < 120:
                stack, w = [(CX - 200.0, 400.0)], 400.0
        img = np.full((H, W, 3), (45, 25, 25), np.uint8)
        seen = stack[-9:]
        base = H - TALL * len(seen)
        for n, (bx, bw) in enumerate(reversed(seen)):
            top = base + n * TALL
            cv2.rectangle(img, (int(bx), top), (int(bx + bw), top + TALL - 3), _col(hue + (len(stack) - n) * 0.04), -1)
        if t:
            cv2.rectangle(img, (int(x), base - FALL - TALL), (int(x + w), base - FALL - 3), _col(hue + (len(stack) + 1) * 0.04), -1)
        yield img


def generate(style, out, seconds=45, seed=None):
    if style not in STYLES:
        raise ValueError("Стиль: " + ", ".join(STYLES))
    rng = random.Random(seed)
    gen = {"rings": _rings, "balls": _balls, "runner": _runner, "parkour": _parkour, "plinko": _plinko, "tower": _tower}[style](rng, int(seconds * FPS))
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

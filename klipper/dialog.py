"""Раскладка «Диалог»: кадр 9:16 переключается на камеру того, кто говорит.
Говорящего узнаём по движению рта, пока в записи есть звук."""
import subprocess

import numpy as np

from . import core

W, H, FPS = 960, 540, 8
STEP = 4        # решение раз в полсекунды (4 кадра)
HOLD = 4        # не переключаемся чаще, чем раз в 2 с
EASE = 0.35     # за столько секунд камера плавно переезжает на новое место
BREATH = 0.06   # медленный наезд и отъезд внутри плана, чтобы кадр не стоял мёртво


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
    side = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
    groups, n = [], 0
    for img in _frames(src, a, dur, 2):
        n += 1
        found = list(det.detectMultiScale(img, 1.1, 6, minSize=(28, 28)))
        found += list(side.detectMultiScale(img, 1.1, 6, minSize=(28, 28)))
        found += [(W - x - w, y, w, h) for x, y, w, h in side.detectMultiScale(img[:, ::-1], 1.1, 6, minSize=(28, 28))]
        hit = set()
        for x, y, w, h in found:
            for g in groups:
                gx, gy, gw, gh = g[-1]
                if abs(x + w / 2 - gx - gw / 2) < gw * .8 and abs(y + h / 2 - gy - gh / 2) < gh * .8:
                    if id(g) not in hit:  # одно лицо, найденное двумя детекторами, считаем один раз
                        g.append((x, y, w, h))
                        hit.add(id(g))
                    break
            else:
                groups.append([(x, y, w, h)])
                hit.add(id(groups[-1]))
    keep = sorted((g for g in groups if len(g) >= max(2, n * .2)), key=len, reverse=True)[:4]
    return sorted(tuple(int(v) for v in np.median(np.array(g), axis=0)) for g in keep)


def motion_curve(src, a, dur):
    """Сколько меняется картинка, по кадрам (FPS в секунду). Для вырезки пауз."""
    prev, out = None, []
    for img in _frames(src, a, dur, FPS):
        img = img[::4, ::4].astype(np.int16)
        out.append(0.0 if prev is None else float(np.abs(img - prev).mean()))
        prev = img
    return np.array(out)


def analyze(src, a, dur, boxes, sound):
    """Один проход по видео, каждые полсекунды: насколько шевелится рот каждого и где в кадре источник звука.
    sound: громкость по кадрам (FPS в секунду). Источник: то, что движется в такт звуку, годится для масок и предметов.
    Возвращает (scores [шаги × люди], [(x, y, w, h) или None])."""
    import cv2
    prev, psmall, rows, spots, hist = None, None, [], [], []
    for n, img in enumerate(_frames(src, a, dur, FPS)):
        img = img.astype(np.int16)
        small = cv2.resize(img, (96, 54), interpolation=cv2.INTER_AREA).astype(np.float32)
        row, diff = [0.0] * len(boxes), np.zeros_like(small)
        if prev is not None:
            d, diff = np.abs(img - prev), np.abs(small - psmall)
            for i, (x, y, w, h) in enumerate(boxes):  # движение всей головы вычитается (по области глаз)
                mouth = d[y + h * 62 // 100:y + h * 95 // 100, x + w // 4:x + w * 3 // 4]
                eyes = d[y + h // 5:y + h // 2, x + w // 8:x + w * 7 // 8]
                row[i] = max(0.0, float(mouth.mean() - .6 * eyes.mean()))
        prev, psmall = img, small
        rows.append(row)
        hist = (hist + [(diff, float(sound[n]) if n < len(sound) else 0.0)])[-16:]  # последние 2 с
        if (n + 1) % STEP:
            continue
        move = np.mean([d_ for d_, _ in hist[-STEP:]], axis=0)
        m = cv2.blur(np.maximum(move - np.median(move), 0), (11, 11))  # общий сдвиг камеры не в счёт
        _, peak, _, (x, y) = cv2.minMaxLoc(m)
        if peak <= max(3.0, 3 * float(m.mean())):
            spots.append(None)
            continue
        e = np.array([v for _, v in hist])
        if len(e) >= 8 and e.std() > .15 * e.mean() + 1e-6:  # звук меняется: ищем, что движется вместе с ним
            stack = np.stack([d_ for d_, _ in hist])
            stack = stack - stack.mean(axis=0)
            e = e - e.mean()
            corr = np.tensordot(e, stack, 1) / (np.sqrt((stack ** 2).sum(axis=0) * (e ** 2).sum()) + 1e-6)
            _, _, _, (x, y) = cv2.minMaxLoc(m * (.15 + cv2.blur(np.maximum(corr, 0), (7, 7))))
        spots.append((x * 10 - 60, y * 10 - 60, 120, 120))
    k = len(rows) // STEP
    scores = np.array(rows[:k * STEP]).reshape(k, STEP, len(boxes)).mean(axis=1) if k else np.zeros((0, len(boxes)))
    return scores, spots


def far(p, q):
    return abs(p[0] + p[2] / 2 - q[0] - q[2] / 2) > W * .15 or abs(p[1] + p[3] / 2 - q[1] - q[3] / 2) > H * .2


def steady(spots):
    """Движение без лица берём, только если оно держится на месте три проверки: взмах руки не уводит камеру."""
    return [s if s and 0 < i < len(spots) - 1 and all(n and not far(s, n) for n in (spots[i - 1], spots[i + 1])) else None
            for i, s in enumerate(spots)]


def shots(targets):
    """targets: куда смотреть каждые полсекунды (рамка или None). Возвращает (рамки, [(начало в секундах, номер)]).
    Переключаемся, только когда новое место держится две проверки подряд; в остальное время камера стоит."""
    first = next((t for t in targets if t), None)
    if not first:
        return [], []
    boxes, cuts, cur, last = [first], [(0.0, 0)], first, 0
    for i, t in enumerate(targets):
        nxt = targets[i + 1] if i + 1 < len(targets) else None  # одна последняя проверка не повод переключаться
        if t and nxt and i - last >= HOLD and far(t, cur) and not far(t, nxt):
            j = next((j for j, box in enumerate(boxes) if not far(t, box)), None)
            if j is None:
                j = len(boxes)
                boxes.append(t)
            cur, last = boxes[j], i
            cuts.append((i * STEP / FPS, j))
    return boxes, cuts


def plan(src, a, b):
    """Куда и когда смотрит кадр: сначала говорящее лицо, иначе место, где что-то происходит."""
    dur = b - a
    people = faces(src, a, dur)
    x = core.extras.decode(src, a, dur)
    sound = np.array([np.sqrt(np.mean(c * c)) if c.size else 0.0 for c in np.array_split(x, max(1, int(dur * FPS)))])
    scores, spots = analyze(src, a, dur, people, sound)
    n = len(spots)
    rms = sound[:n * STEP].reshape(n, -1).mean(axis=1) if n and sound.size >= n * STEP else np.ones(n)
    loud = rms > max(float(rms.mean()) * .5, 1e-3) if n else []
    if people:
        spots = steady(spots)
    targets = []
    for i in range(n):
        talk = int(scores[i].argmax()) if people else 0
        targets.append(people[talk] if people and loud[i] and scores[i][talk] > .5 else spots[i])
    boxes, cuts = shots(targets)
    if not boxes and people:
        return people[:1], [(0.0, 0)]
    return boxes, cuts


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
        parts = [f"{val(boxes[cuts[0][1]]):.4f}"]
        for (_, p), (t, i) in zip(cuts, cuts[1:]):  # плавный переезд: добавляем разницу мест по кривой разгона
            u = f"clip((t-{t:.2f})/{EASE},0,1)"
            parts.append(f"{val(boxes[i]) - val(boxes[p]):+.4f}*gte(t,{t:.2f})*{u}*{u}*(3-2*{u})")
        return f"'min(max({full}*({''.join(parts)})-{out}/2,0),{full}-{out})'"
    ends = [t for t, _ in cuts[1:]] + [1e6]
    z = f"(1+{BREATH}*(" + "+".join(f"gte(t,{t:.2f})*lt(t,{e:.2f})*abs(mod((t-{t:.2f})/6+1,2)-1)" for (t, _), e in zip(cuts, ends)) + "))"
    return (f"crop={size}:{pos('x')}:{pos('y')},scale=1080:{h},"
            f"scale=w='trunc(1080*{z}/2)*2':h='trunc({h}*{z}/2)*2':eval=frame,crop=1080:{h}:'540*({z}-1)':'{h / 2:.0f}*({z}-1)'")

"""Быстрая загрузка: файл режется на куски, которые качаются параллельно (Range). Только стандартная библиотека.
Если сервер не отдаёт диапазоны или размер неизвестен, качаем одним потоком."""
import os
import threading
import time
import urllib.request

PARTS = 6


def _open(url, headers, check):
    r = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30)
    if check and not check(r.geturl()):
        r.close()
        raise RuntimeError("Неожиданный адрес загрузки: " + r.geturl())
    return r


def download(url, dest, cb, check=None, parts=PARTS):
    """cb(скачано_байт, всего_байт). check(url) -> bool для проверки адреса после редиректов."""
    with _open(url, {"Range": "bytes=0-0"}, check) as r:
        final = r.geturl()
        cr = r.headers.get("Content-Range", "")
        total = int(cr.split("/")[-1]) if r.status == 206 and "/" in cr and cr.split("/")[-1].isdigit() else 0
        if r.status != 206:
            total = 0
    if total < (8 << 20):
        return _single(final, dest, cb, check)
    with open(dest, "wb") as f:
        f.truncate(total)
    done, lock, err = [0], threading.Lock(), []
    step = -(-total // parts)

    def work(a, b):
        got, last = a, None
        for _ in range(6):  # обрыв: докачиваем кусок с того же места
            try:
                with _open(final, {"Range": f"bytes={got}-{b}"}, check) as r, open(dest, "r+b") as f:
                    if r.status != 206:
                        raise RuntimeError("Сервер не отдал диапазон")
                    f.seek(got)
                    while True:
                        ch = r.read(1 << 20)
                        if not ch:
                            break
                        f.write(ch)
                        got += len(ch)
                        with lock:
                            done[0] += len(ch)
                            cb(done[0], total)
                if got > b:
                    return
            except Exception as e:
                last = e
                time.sleep(1)
        err.append(last or RuntimeError("Кусок не скачался"))

    ts = [threading.Thread(target=work, args=(i * step, min(total, (i + 1) * step) - 1), daemon=True) for i in range(parts)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    if err or done[0] < total:
        raise RuntimeError("Загрузка оборвалась: " + (str(err[0]) if err else f"{done[0] >> 20} из {total >> 20} МБ"))


def _single(url, dest, cb, check):
    with _open(url, {}, check) as r, open(dest, "wb") as f:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while True:
            ch = r.read(1 << 20)
            if not ch:
                break
            f.write(ch)
            got += len(ch)
            cb(got, total)

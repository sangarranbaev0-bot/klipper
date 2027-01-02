"""Улучшение качества готового клипа нейросетью Real-ESRGAN (ncnn, считает на видеокарте через Vulkan).
Кадр крупного клипа уменьшается вдвое, нейросеть увеличивает его вчетверо и убирает шум и артефакты, затем он ужимается до исходного размера."""
import os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).parent
MODEL = "realesr-general-x4v3"
CHUNK = 48  # кадров за раз: увеличенные в 4 раза кадры большие, весь клип на диске не держим


def tool():
    p = HERE / "bin" / ("realesrgan-ncnn-vulkan" + (".exe" if sys.platform == "win32" else ""))
    return [str(p)] if p.exists() else None


def run(ffmpeg, src, dst, progress, cmd=None, encode=None, **popen):
    """src → dst с тем же размером, частотой кадров и звуком. encode(args) — запуск ffmpeg с кодировщиком программы."""
    cmd = cmd or tool()
    if not cmd:
        raise ValueError("Улучшение качества пока есть только в установленной программе на Windows")

    def ff(args):
        r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, **popen)
        if r.returncode:
            raise RuntimeError("Не удалось обработать видео: " + r.stderr.decode("utf8", "replace")[-300:])
        return r

    info = subprocess.run([ffmpeg, "-hide_banner", "-i", str(src)], capture_output=True, **popen).stderr.decode("utf8", "replace")
    size = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", info)
    fps = re.search(r"([\d.]+) fps", info)
    if not size or not fps:
        raise RuntimeError("Не удалось прочитать клип")
    w, h, fps = int(size[1]), int(size[2]), fps[1]
    with tempfile.TemporaryDirectory(dir=os.path.dirname(str(dst)), prefix=".enhance-", ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        for d in ("low", "in", "out"):
            (tmp / d).mkdir()
        k = 2 if min(w, h) >= 900 else 1  # в маленьком ролике уменьшенный вдвое мелкий текст превращается в кашу
        ff(["-i", str(src), "-an", "-vf", f"fps={fps},scale={w // k // 2 * 2}:{h // k // 2 * 2}", "-q:v", "2", str(tmp / "low" / "%06d.jpg")])
        frames = sorted((tmp / "low").iterdir())
        parts = []
        for start in range(0, len(frames), CHUNK):
            progress(start / len(frames))
            batch = frames[start:start + CHUNK]
            for i, f in enumerate(batch):
                f.replace(tmp / "in" / f"{i:06d}.jpg")
            r = subprocess.run([*cmd, "-i", str(tmp / "in"), "-o", str(tmp / "out"), "-m", str(HERE / "models" / "enhance"),
                                "-n", MODEL, "-s", "4", "-f", "jpg"], capture_output=True, **popen)
            done = len(list((tmp / "out").glob("*.jpg")))
            if r.returncode or done != len(batch):
                raise RuntimeError("Нейросеть не запустилась. Нужна видеокарта с поддержкой Vulkan и свежий драйвер")
            part = tmp / f"part{len(parts):04d}.mp4"
            args = ["-framerate", fps, "-i", str(tmp / "out" / "%06d.jpg"), "-vf", f"scale={w}:{h}:flags=lanczos",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-y", str(part)]
            if encode:
                if encode(args).returncode:
                    raise RuntimeError("Не удалось собрать видео")
            else:
                ff(args)
            parts.append(part)
            for f in [*(tmp / "in").iterdir(), *(tmp / "out").iterdir()]:
                f.unlink()
        (tmp / "list.txt").write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf8")
        ff(["-f", "concat", "-safe", "0", "-i", str(tmp / "list.txt"), "-i", str(src), "-map", "0:v", "-map", "1:a?",
            "-c", "copy", "-movflags", "+faststart", str(tmp / "full.mp4")])
        os.replace(tmp / "full.mp4", dst)  # клип заменяется только готовым файлом
    progress(1.0)

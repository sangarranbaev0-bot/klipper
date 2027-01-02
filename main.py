"""Запуск: python main.py  — откроется окно (pywebview) или вкладка браузера."""
import os, socket, sys, threading, time, webbrowser
from pathlib import Path

try:  # проверять сайты по сертификатам самой системы, как браузер (антивирусы подставляют свои)
    import truststore
    truststore.inject_into_ssl()  # до импорта сетевых библиотек
except Exception:
    pass  # старая система без поддержки: остаются сертификаты Python

from klipper import delta, server, tray

LOCK_PORT = 47652
PORT_FILE = Path.home() / ".klipper_port"


def take_lock():
    """Занимает сокет-замок; None, если уже запущен другой экземпляр."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", LOCK_PORT))
        s.listen(1)
        return s
    except OSError:
        s.close()
        return None


class Api:
    def pick_file(self):
        import webview
        r = webview.windows[0].create_file_dialog(
            webview.OPEN_DIALOG, file_types=("Видео (*.mp4;*.mkv;*.mov;*.avi;*.webm;*.ts)",))
        return r[0] if r else ""

    def pick_media(self, kind="video"):
        """Файл для музыки (audio) или вступления/концовки (video)."""
        import webview
        t = {"audio": "Аудио (*.mp3;*.wav;*.m4a;*.aac;*.ogg;*.flac)", "video": "Видео (*.mp4;*.mkv;*.mov;*.avi;*.webm)",
             "image": "Картинка (*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp)",
             "banner": "Видео или картинка (*.mp4;*.mov;*.webm;*.mkv;*.png;*.jpg;*.jpeg;*.webp)"}
        r = webview.windows[0].create_file_dialog(webview.OPEN_DIALOG, file_types=(t.get(kind, t["video"]),))
        return r[0] if r else ""

    def pick_videos(self):
        """Несколько готовых клипов сразу: им добавят оформление."""
        import webview
        r = webview.windows[0].create_file_dialog(webview.OPEN_DIALOG, allow_multiple=True,
                                                  file_types=("Видео (*.mp4;*.mkv;*.mov;*.avi;*.webm)",))
        return list(r or [])

    def pick_json(self):
        """Файл доступа Google (client_secret.json)."""
        import webview
        r = webview.windows[0].create_file_dialog(webview.OPEN_DIALOG, file_types=("Файл доступа Google (*.json)",))
        return r[0] if r else ""

    def save_as(self, name):
        """Окно «Сохранить как» для готового клипа."""
        import webview
        r = webview.windows[0].create_file_dialog(webview.SAVE_DIALOG, save_filename=name, file_types=("Видео (*.mp4)",))
        return (r if isinstance(r, str) else r[0]) if r else ""

    def pick_folder(self):
        import webview
        r = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG)
        return r[0] if r else ""


def selftest():
    """Проверка собранной программы в CI: распознавание речи и поиск лиц работают без убранных библиотек."""
    try:
        import subprocess
        import numpy as np
        from faster_whisper import WhisperModel
        from klipper import core
        m = WhisperModel(core.bundled_model("small"), device="cpu", compute_type="int8")
        list(m.transcribe(np.zeros(32000, np.float32), vad_filter=True, language="ru")[0])
        list(m.transcribe(np.zeros(16000, np.float32), language="ru")[0])
        core.face_boxes(np.zeros((360, 640), np.uint8), 40)
        from yt_dlp.utils._jsruntime import QuickJsRuntime
        from yt_dlp_ejs.yt import solver
        assert solver.core() and solver.lib()
        from klipper import adfind
        adfind._read(np.zeros((adfind.H, adfind.W, 3), np.uint8))
        from klipper import enhance
        if os.name == "nt":  # на сборочной машине нет видеокарты: проверяем, что всё на месте
            assert enhance.tool() and (enhance.HERE / "models" / "enhance" / (enhance.MODEL + ".bin")).is_file()
        assert QuickJsRuntime(path=core.js_runtimes()["quickjs"]["path"]).info.supported
        if os.name == "nt":  # скрипт переноса на другой диск должен разбираться настоящим PowerShell
            from klipper import move
            ps = Path("move_check.ps1").resolve()
            ps.write_text(move.script("C:\\O'Neil\\Klipper", "D:\\Klipper", 7), encoding="utf-8-sig")
            cmd = "[void][scriptblock]::Create((Get-Content -Raw -Encoding UTF8 '" + str(ps).replace("'", "''") + "'))"
            r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, creationflags=0x08000000)
            ps.unlink()
            assert r.returncode == 0 and not r.stderr, r.stderr
        os._exit(0)
    except BaseException:
        import traceback
        Path("selftest.log").write_text(traceback.format_exc(), "utf8")
        os._exit(1)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    lock = take_lock()
    if "--after-update" in sys.argv:
        for _ in range(75):  # старая копия закрывается: ждём, пока отпустит замок
            if lock is not None:
                break
            time.sleep(0.2)
            lock = take_lock()
    if lock is None:
        if os.name == "nt":  # первый экземпляр покажет своё окно (в том числе из трея)
            try:
                socket.create_connection(("127.0.0.1", LOCK_PORT), 2).close()
                sys.exit(0)
            except OSError:
                pass
        try:
            old = PORT_FILE.read_text("utf8").strip()
            if old.startswith("http://127.0.0.1:"):
                webbrowser.open(old)
                sys.exit(0)
        except OSError:
            pass  # файла нет или устарел — запускаем новый
    if getattr(sys, "frozen", False):
        delta.cleanup(Path(sys.executable).parent)
    srv, url = server.serve()
    threading.Thread(target=server.scheduler, daemon=True).start()  # публикации по времени
    try:
        PORT_FILE.write_text(url, "utf8")
    except OSError:
        pass
    try:
        import webview
        window = webview.create_window("Клиппер", url, width=1180, height=800, min_size=(900, 640),
                                       background_color="#0E0F13", js_api=Api())
        tray.attach(window, lock)
        webview.start()
    except Exception:  # pywebview нет или нет WebView — открываем в браузере
        webbrowser.open(url)
        print("Клиппер открыт в браузере:", url, "(Ctrl+C — выход)")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            sys.exit(0)

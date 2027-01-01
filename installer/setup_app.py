"""Свой установщик Клиппера для Windows: окно на pywebview, внутри архив с программой.
Шаги: распаковка, ярлыки и запись об удалении, по желанию ИИ (Ollama и модель). Всё, что внутри, не докачивается."""
import re
import os, shutil, subprocess, sys, threading, time, zipfile
from pathlib import Path

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
sys.path.insert(0, str(HERE.parent)) if not getattr(sys, "frozen", False) else None
NAME = "Клиппер"
UNINST_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Klipper"


LOG = os.path.join(os.environ.get("TEMP", "."), "klipper-setup.log")


def log(m):
    try:
        with open(LOG, "a", encoding="utf8") as f:
            f.write(time.strftime("%H:%M:%S ") + m + "\n")
    except OSError:
        pass


class Act:
    """Живая строка «что качается/пишется»: объём, скорость и сколько секунд нет движения."""

    def __init__(self):
        self.d = {"label": "", "mb": 0, "tot": 0, "speed": 0.0}
        self.t = self.t0 = time.time()
        self.b0 = 0

    def set(self, label, done, total):
        now = time.time()
        if done != self.b0:  # байты реально идут
            if now - self.t0 >= 1:
                self.d["speed"] = round((done - self.b0) / (now - self.t0) / 1048576, 1) if done > self.b0 else 0.0
                self.t0, self.b0 = now, done
            self.t = now
        self.d.update(label=label, mb=done >> 20, tot=total >> 20)

    def snap(self):
        return dict(self.d, idle=int(time.time() - self.t))


def ai_pct(f, start):
    """Этап ИИ занимает остаток шкалы после start; 100% только когда всё готово."""
    return int((start + min(f, 1.0) * (0.99 - start)) * 100)


def target_dir():
    try:  # программу могли перенести на другой диск: обновляем там, где она стоит
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINST_KEY) as k:
            moved = Path(winreg.QueryValueEx(k, "InstallLocation")[0])
        if moved.name == "Klipper" and installed(moved):
            return moved
    except (ImportError, OSError):
        pass
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "Klipper"


def installed(app):
    """Программа уже ставилась. uninstall.ps1 переживает сорвавшееся обновление, а Klipper.exe нет."""
    return (app / "Klipper.exe").exists() or (app / "uninstall.ps1").exists()


def safe_extract(zpath, dest, cb, act=None):
    """Распаковка с долей готовности; пути вне папки назначения отвергаются."""
    dest = Path(dest).resolve()
    with zipfile.ZipFile(zpath) as z:
        infos = sorted(z.infolist(), key=lambda i: i.filename == "Klipper.exe")  # exe последним: полуустановленная программа не запустится
        total = sum(i.file_size for i in infos) or 1
        done = 0
        for i in infos:
            p = (dest / i.filename).resolve()
            if dest != p and dest not in p.parents:
                raise RuntimeError("Архив установщика повреждён")
            if i.is_dir():
                p.mkdir(parents=True, exist_ok=True)
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src, open(p, "wb") as out:
                while True:  # прогресс по кускам: большие файлы (модель речи) не должны выглядеть зависшими
                    ch = src.read(1 << 20)
                    if not ch:
                        break
                    out.write(ch)
                    done += len(ch)
                    if act:
                        act.set("Записываю: " + i.filename.split("/")[-1], done, total)
                    cb(min(done / total, 1.0))


def q(p):
    """Путь в одинарных кавычках PowerShell: апостроф удваивается."""
    return str(p).replace("'", "''")


def _ps(cmd):
    subprocess.run(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", cmd], timeout=60,
                   creationflags=0x08000000, check=False)


def stop_cmd(app):
    """Закрывает всё, что запущено из папки программы: зависший ffmpeg держит свой файл, и обновление падает."""
    return ("Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith('" + q(app) + "\\', 'OrdinalIgnoreCase') }"
            " | Stop-Process -Force; Start-Sleep -Milliseconds 700")


def shortcuts_and_registry(app, version):
    exe = app / "Klipper.exe"
    desk = r"[Environment]::GetFolderPath('Desktop')"
    menu = r"[Environment]::GetFolderPath('Programs')"
    mk = ("$w=New-Object -ComObject WScript.Shell;"
          f"foreach($d in @({desk},{menu})){{$l=$w.CreateShortcut((Join-Path $d '{NAME}.lnk'));"
          f"$l.TargetPath='{q(exe)}';$l.WorkingDirectory='{q(app)}';$l.IconLocation='{q(exe)}';$l.Save()}}")
    _ps(mk)
    # удаление: скрипт убирает ярлыки, запись и папку; настройки и клипы в домашней папке остаются
    (app / "uninstall.ps1").write_text(
        "$ErrorActionPreference='SilentlyContinue'\n"
        f"foreach($d in @({desk},{menu})){{Remove-Item (Join-Path $d '{NAME}.lnk') -Force}}\n"
        f"Remove-Item 'HKCU:\\{UNINST_KEY}' -Recurse -Force\n"
        f"{stop_cmd(app)}\n"
        "Get-Process Klipper | Stop-Process -Force\nStart-Sleep 1\n"
        f"Remove-Item -LiteralPath '{q(app)}' -Recurse -Force\n", encoding="utf-8-sig")
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINST_KEY) as k:
        for n, v in (("DisplayName", NAME), ("DisplayVersion", version), ("Publisher", NAME), ("InstallLocation", str(app)),
                     ("DisplayIcon", str(exe)),
                     ("UninstallString", f'powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{app / "uninstall.ps1"}"')):
            winreg.SetValueEx(k, n, 0, winreg.REG_SZ, v)


def old_inno():
    """Старая установка через Inno Setup: тихо удаляем, чтобы не было двух копий и двух записей."""
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Uninstall") as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    n = winreg.EnumKey(k, i)
                    if not n.endswith("_is1"):
                        continue
                    with winreg.OpenKey(k, n) as sk:
                        try:
                            name = winreg.QueryValueEx(sk, "DisplayName")[0]
                            cmd = winreg.QueryValueEx(sk, "UninstallString")[0].strip('"')
                        except OSError:
                            continue
                    if name in ("Клиппер", "Klipper") and cmd.lower().endswith("unins000.exe") and os.path.exists(cmd):
                        subprocess.run([cmd, "/VERYSILENT", "/NORESTART"], timeout=120, creationflags=0x08000000)
    except Exception:
        pass


class Api:
    def __init__(self):
        self._act = Act()
        self._st = {"phase": "welcome", "pct": 0, "text": "", "step": 0, "err": "", "ai_note": ""}
        self._app = target_dir()
        self._win = None

    def info(self):
        try:
            from klipper import VERSION
        except Exception:
            VERSION = ""
        return {"version": VERSION, "dir": str(self._app), "update": installed(self._app)}

    def jslog(self, m):
        log("js: " + str(m)[:300])

    def progress(self):
        return dict(self._st, act=self._act.snap())

    def install(self, ai):
        if self._st["phase"] == "work":
            return
        self._act = Act()
        self._st.update(phase="work", pct=0, err="")
        threading.Thread(target=self._run, args=(bool(ai),), daemon=True).start()

    def _run(self, ai):
        st = self._st
        upd = installed(self._app)  # обновление: только файлы, без ярлыков на экране и без ИИ
        ai = ai and not upd
        w_unpack = 0.2 if ai else 0.95  # с ИИ основное время: 4 ГБ из интернета
        try:
            st.update(step=0, text="Закрываю запущенный Клиппер…")
            log("старая установка")
            st.update(text="Проверяю старую версию…")
            old_inno()
            subprocess.run(["taskkill", "/F", "/IM", "Klipper.exe"], capture_output=True, creationflags=0x08000000)
            for _ in range(25):  # ждём, пока процесс отпустит файлы
                if b"Klipper.exe" not in subprocess.run(["tasklist", "/FI", "IMAGENAME eq Klipper.exe"], capture_output=True,
                                                        creationflags=0x08000000).stdout:
                    break
                time.sleep(0.2)
            _ps(stop_cmd(self._app))
            (self._app / "Klipper.exe").unlink(missing_ok=True)  # пока ставится, ярлык не должен запускать обломки
            if (self._app / "_internal").exists():
                st.update(text="Убираю старые файлы…")
                shutil.rmtree(self._app / "_internal", ignore_errors=True)  # старые библиотеки не должны оставаться
            log("распаковка")
            st.update(text="Распаковываю программу (антивирус может замедлить)…")
            safe_extract(HERE / "payload.zip", self._app,
                         lambda f: st.update(pct=int(f * w_unpack * 100), text=f"Распаковываю программу: {int(f * 100)}%"),
                         self._act)
            log("ярлыки")
            st.update(step=1, text="Создаю ярлыки…", pct=int((w_unpack + 0.02) * 100))
            from klipper import VERSION
            shortcuts_and_registry(self._app, VERSION)
            if ai:
                log("ИИ")
                st.update(step=2, text="Проверяю ИИ…")
                from klipper import aisetup
                try:
                    def ai_cb(f, t):
                        m = re.search(r"(\d+) из (\d+) МБ", t)
                        if m:  # «Скачиваю … X из Y МБ» → в живую строку
                            self._act.set(t.split(":")[0], int(m[1]) << 20, int(m[2]) << 20)
                        st.update(pct=ai_pct(f, w_unpack + 0.02), text=t)
                    aisetup.install_all(ai_cb)
                except Exception as e:  # программа ставится и без ИИ
                    st["ai_note"] = "ИИ не установился: " + str(e) + ". Его можно поставить позже в программе."
            st.update(step=3, pct=100, text="Готово", phase="done")
        except Exception as e:
            log("ошибка: " + repr(e))
            st.update(phase="error", err=f"{e} (подробности: {LOG})")

    def launch(self):
        subprocess.Popen([str(self._app / "Klipper.exe")], cwd=str(self._app), creationflags=0x00000008 | 0x00000200,
                         close_fds=True, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        self.close()

    def close(self):
        if self._win:
            self._win.destroy()

    def minimize(self):
        if self._win:
            self._win.minimize()


def main():
    try:
        import pyi_splash
        pyi_splash.close()
    except Exception:
        pass
    try:
        import webview
    except Exception as e:
        return _fatal("Не удалось запустить окно установки: " + str(e))
    log(f"запуск установщика, frozen={getattr(sys, 'frozen', False)}, dir={HERE}")
    api = Api()
    api._win = webview.create_window(NAME, url=str(HERE / "setup.html"), js_api=api, width=860, height=520,
                                    frameless=True, easy_drag=False, resizable=False, background_color="#0B0D12")
    try:
        webview.start(_watchdog, api)
    except Exception as e:
        _fatal("Не удалось открыть окно установки. Установите Microsoft Edge WebView2 Runtime и запустите установщик снова.\n" + str(e))


def _watchdog(api):
    """Если страница не запустила установку за 8 секунд (сломан JS или мост), запускаем из Python."""
    time.sleep(8)
    if api._st["phase"] == "welcome":
        log("страница не запустила установку, запускаю из Python")
        api.install(True)
        while api._st["phase"] == "work":
            time.sleep(1)
        if api._st["phase"] == "done":
            time.sleep(10)
            api.launch()


def _fatal(msg):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, NAME, 0x10)
    except Exception:
        print(msg)


if __name__ == "__main__":
    main()

"""Перенос установленной программы в другую папку (Windows). Настройки и клипы лежат в домашней папке и не трогаются."""
import os, subprocess, sys, tempfile
from pathlib import Path

UNINST = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Klipper"
RUN = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"


def destination(old, folder):
    """Куда переносим: <выбранная папка>/Klipper. Удалять потом можно только свою установку, и только в пустое место."""
    old = Path(old).resolve()
    if not (old / "uninstall.ps1").exists() or old.name != "Klipper":
        raise ValueError("Перенести можно только программу, поставленную установщиком")
    if not folder or not Path(folder).is_dir():
        raise ValueError("Выбери папку")
    new = Path(folder).resolve()
    new = new if new.name == "Klipper" else new / "Klipper"
    if new == old or old in new.parents:
        raise ValueError("Это та же папка, где программа стоит сейчас")
    if new.exists() and any(new.iterdir()):
        raise ValueError(f"Папка {new} не пустая")
    return new


def script(old, new, pid):
    q = lambda p: str(p).replace("'", "''")
    return f"""$old='{q(old)}'; $new='{q(new)}'
Wait-Process -Id {int(pid)} -Timeout 30 -ErrorAction SilentlyContinue
Get-Process | Where-Object {{ $_.Path -and $_.Path.StartsWith("$old\\", 'OrdinalIgnoreCase') }} | Stop-Process -Force
Start-Sleep 1
robocopy $old $new /E /R:2 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) {{ Start-Process "$old\\Klipper.exe"; exit 1 }}
$u="$new\\uninstall.ps1"
(Get-Content -Raw -Encoding UTF8 $u).Replace('{q(q(old))}','{q(q(new))}') | Set-Content -Encoding UTF8 $u
Set-ItemProperty '{UNINST}' InstallLocation $new
Set-ItemProperty '{UNINST}' DisplayIcon "$new\\Klipper.exe"
Set-ItemProperty '{UNINST}' UninstallString "powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$u`""
if (Get-ItemProperty '{RUN}' -Name Klipper -ErrorAction SilentlyContinue) {{ Set-ItemProperty '{RUN}' Klipper "`"$new\\Klipper.exe`"" }}
$w=New-Object -ComObject WScript.Shell
foreach($d in @([Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('Programs'))) {{
  $l=$w.CreateShortcut((Join-Path $d 'Клиппер.lnk')); $l.TargetPath="$new\\Klipper.exe"; $l.WorkingDirectory=$new; $l.IconLocation="$new\\Klipper.exe"; $l.Save() }}
Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue
Start-Process "$new\\Klipper.exe"
"""


def start(folder):
    """Готовит перенос; сама программа после этого должна закрыться."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        raise ValueError("Перенос работает только в установленной программе на Windows")
    old = Path(sys.executable).resolve().parent
    new = destination(old, folder)
    new.mkdir(parents=True, exist_ok=True)  # сразу видно, если писать туда нельзя
    ps = os.path.join(tempfile.mkdtemp(), "move.ps1")
    Path(ps).write_text(script(old, new, os.getpid()), encoding="utf-8-sig")
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", ps],
                     cwd=os.path.dirname(ps), close_fds=True, creationflags=0x08000000,
                     env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    return str(new)

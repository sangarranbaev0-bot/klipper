"""Windows: крестик прячет окно в трей (если включено в настройках), повторный запуск возвращает его."""
import os
import threading

from . import server

_state = {"icon": None, "quit": False}


def _icon(window):
    import pystray
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (64, 64), "#FF6A3D")
    ImageDraw.Draw(img).polygon([(22, 16), (22, 48), (50, 32)], fill="white")

    def leave():
        _state["quit"] = True
        _state["icon"].stop()
        window.destroy()

    icon = pystray.Icon("klipper", img, "Клиппер", pystray.Menu(
        pystray.MenuItem("Открыть", lambda: window.show(), default=True), pystray.MenuItem("Выйти", lambda: leave())))
    icon.run_detached()
    return icon


def on_closing(window):
    """False — окно не закрываем, а прячем. Значок не создался: закрываемся как обычно, чтобы не пропасть без следа."""
    if _state["quit"] or not server.load_settings().get("tray"):
        return True
    try:
        _state["icon"] = _state["icon"] or _icon(window)
    except Exception:
        return True
    window.hide()
    return False


def attach(window, lock):
    if os.name != "nt":
        return
    window.events.closing += lambda: on_closing(window)

    def listen():  # второй запуск стучится в сокет-замок: показываем спрятанное окно
        while True:
            try:
                lock.accept()[0].close()
                window.show()
            except OSError:
                return
    threading.Thread(target=listen, daemon=True).start()

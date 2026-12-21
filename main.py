"""Запуск: python main.py  — откроется окно (pywebview) или вкладка браузера."""
import sys, time, webbrowser
from klipper import server

srv, url = server.serve()
try:
    import webview
    webview.create_window("Клиппер", url, width=1180, height=800)
    webview.start()
except Exception:  # pywebview нет или нет WebView — открываем в браузере
    webbrowser.open(url)
    print("Клиппер открыт в браузере:", url, "(Ctrl+C — выход)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        sys.exit(0)

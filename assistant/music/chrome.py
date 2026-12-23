import subprocess
import time

import win32gui
import win32con
import win32api
from .utils import port_open, chrome_using_profile


def ensure_chrome(cfg: dict) -> None:
    port = cfg.get("debug_port", 9222)
    if port_open(port):
        return

    profile = cfg["chrome_profile"]
    if chrome_using_profile(profile):
        raise RuntimeError(
            f"Chrome уже запущен с профилем '{profile}', но без порта отладки {port}.\n"
            f"Закрой все окна Chrome, использующие этот профиль, и запусти снова."
        )

    start_url = cfg.get("vk_url", "https://vk.com/music")
    subprocess.Popen([
        cfg["chrome_path"],
        f"--user-data-dir={profile}",
        f"--remote-debugging-port={port}",
        "--autoplay-policy=no-user-gesture-required",
        "--no-first-run",
        "--start-minimized",
        #"--start-minimized",  # запуск свёрнутым
        #"--no-focus-on-launch",  # не забирать фокус при старте/навигации
        #"--no-focus-window",  # скрытый флаг против активации окна
        #"--no-focus-on-init",  # не фокусироваться при инициализации
        #"--window-position=-32000,-32000",  # окно за пределами экрана (16-битные координаты)
        #"--disable-features=AutomaticTabFocus",  # отключить автопереключение вкладок
        start_url,
    ])

    for _ in range(30):
        if port_open(port):
            return
        time.sleep(0.5)

    raise RuntimeError(
        f"Chrome не поднялся с портом отладки {port} за 15 сек. "
        f"Проверь, что профиль '{profile}' не занят другим окном Chrome."
    )


def _find_chrome_window():
    """Возвращает hwnd основного окна Chrome (класс Chrome_WidgetWin_1)."""
    results = []

    def enum_handler(hwnd, _):
        if win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1":
            title = win32gui.GetWindowText(hwnd)
            visible = win32gui.IsWindowVisible(hwnd)
            results.append((hwnd, title, visible))

    win32gui.EnumWindows(enum_handler, None)
    if not results:
        return None

    # Приоритет: видимое окно с заголовком (VK Music, плейлист и т.п.)
    for hwnd, title, visible in results:
        if visible and title:
            return hwnd
    # Иначе — любое с заголовком (в т.ч. уведённое за экран)
    for hwnd, title, _ in results:
        if title:
            return hwnd
    return results[0][0]


def show_chrome_window(x=100, y=80, width=1400, height=900):
    """Возвращает окно Chrome на экран и активирует.

    Возвращает (ok: bool, msg: str).
    """
    hwnd = _find_chrome_window()
    if not hwnd:
        return False, "Окно Chrome не найдено"

    # Если свёрнуто — разворачиваем
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

    # Перемещаем в видимую область и показываем
    win32gui.SetWindowPos(
        hwnd, win32con.HWND_TOP,
        x, y, width, height,
        win32con.SWP_SHOWWINDOW
    )

    # Активируем. На Windows 10+ без фокуса вызов может не сработать —
    # это ограничение ОС, а не бага.
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception as e:
        # Иногда помогает "мигание" — но проще просто сообщить пользователю
        print(f"[debug] SetForegroundWindow: {e}")

    return True, "Окно Chrome показано"


def hide_chrome_window():
    """Уводит окно Chrome за пределы экрана (не закрывает)."""
    hwnd = _find_chrome_window()
    if not hwnd:
        return False, "Окно Chrome не найдено"

    win32gui.SetWindowPos(
        hwnd, 0,
        -32000, -32000, 0, 0,
        win32con.SWP_NOSIZE | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE
    )
    return True, "Окно Chrome скрыто"


def is_chrome_visible():
    """True, если окно Chrome в видимой области."""
    hwnd = _find_chrome_window()
    if not hwnd:
        return None
    x, _, _, _ = win32gui.GetWindowRect(hwnd)
    return x > -10000
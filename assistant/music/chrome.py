import subprocess
import time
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
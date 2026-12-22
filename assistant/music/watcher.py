import threading
import time
from playwright.sync_api import sync_playwright
from .utils import port_open, dismiss_dialogs
from .chrome import ensure_chrome


def start_watcher(cfg: dict) -> None:
    def loop():
        pw = sync_playwright().start()
        browser = None
        last_dialog = 0.0
        last_launch = 0.0
        port = cfg.get("debug_port", 9222)

        try:
            while True:
                try:
                    if browser is None or not browser.is_connected():
                        if not port_open(port):
                            now = time.time()
                            if now - last_launch > 10:
                                print("[watcher] Порт закрыт — поднимаю Chrome...")
                                try:
                                    ensure_chrome(cfg)
                                except Exception as e:
                                    print(f"[watcher] Chrome не поднят: {str(e).splitlines()[0]}")
                                last_launch = now
                            time.sleep(2)
                            continue

                        print("[watcher] Подключаюсь к Chrome...")
                        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")

                    pages = browser.contexts[0].pages if browser.contexts else []
                    page = next((p for p in pages if "vk." in p.url and "/music" in p.url), None)

                    if page:
                        now = time.time()
                        if now - last_dialog > 30:
                            dismiss_dialogs(page)
                            last_dialog = now
                        if cfg.get("mute_ads"):
                            ad = page.locator("text=Реклама").count() > 0
                            page.evaluate(
                                f"() => document.querySelectorAll('audio').forEach(a => a.muted = {str(ad).lower()})")

                except Exception as e:
                    print(f"[watcher] {str(e).splitlines()[0]}")
                    try:
                        if browser: browser.close()
                    except Exception:
                        pass
                    browser = None
                    time.sleep(2)
                    continue
                time.sleep(3)
        finally:
            try:
                if browser: browser.close()
            except Exception:
                pass
            pw.stop()

    threading.Thread(target=loop, daemon=True).start()
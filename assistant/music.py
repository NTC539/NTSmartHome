import re
import socket
import subprocess
import threading
import time

import keyboard

PLAY_SELECTORS = [
    '.audio_row__play_btn',
    'button:has-text("Слушать")',
    'button[aria-label*="оспроизвед"]',
    'button[aria-label*="ыграть"]',
    'button[aria-label*="Слушать"]',
    'button[title*="оспроизвед"]',
    '[class*="audio"] [class*="play"]',
    '[class*="AudioPlayer"] button',
    '[class*="Player"] [class*="play"]',
    'button.play_btn',
]
TITLE_SELECTORS = [
    '.top_audio_player_title',
    '[class*="AudioPlayer"] [class*="title"]',
]


def _port_open(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


def ensure_chrome(cfg):
    port = cfg.get("debug_port", 9222)
    if _port_open(port):
        return
    subprocess.Popen([
        cfg["chrome_path"],
        f"--user-data-dir={cfg['chrome_profile']}",
        f"--remote-debugging-port={port}",
        "--autoplay-policy=no-user-gesture-required",
        "--no-first-run", "https://vk.com/music",
    ])
    for _ in range(30):
        if _port_open(port):
            return
        time.sleep(0.5)
    raise RuntimeError("Chrome не поднялся с портом отладки")


def dismiss_dialogs(page):
    for txt in ("Продолжить прослушивание", "Продолжить"):
        try:
            btn = page.get_by_role("button", name=re.compile(txt, re.I)).first
            if btn.count() and btn.is_visible():
                btn.click(timeout=1500)
        except Exception:
            pass


class HybridPlayer:
    def __init__(self, cfg):
        self.cfg = cfg
        self._pw = self._browser = self._page = None

    # ---------- служебное ----------
    def _send_key(self, key, times=1):
        for _ in range(int(times)):
            keyboard.send(key)

    def _get_page(self, create=False):
        """Страница vk.com. create=False: не запускать Chrome, вернуть None."""
        if self._page:
            return self._page
        if not create and not _port_open(self.cfg.get("debug_port", 9222)):
            return None
        if create:
            ensure_chrome(self.cfg)
        from playwright.sync_api import sync_playwright
        if self._pw is None:
            self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(
            f"http://127.0.0.1:{self.cfg.get('debug_port', 9222)}")
        ctx = self._browser.contexts[0]
        self._page = next((p for p in ctx.pages if "vk.com" in p.url), None)
        if self._page is None and create:
            self._page = ctx.new_page()
        return self._page

    def _audio_state(self, page):
        return page.evaluate("""() => {
            const a = Array.from(document.querySelectorAll('audio')).find(x => x.src) || null;
            return a ? {has: true, paused: a.paused} : {has: false};
        }""")

    def _trusted_click(self, page, sel):
        loc = page.locator(sel).first
        if loc.count() and loc.is_visible():
            loc.click(timeout=1500)   # настоящий клик = user gesture
            return True
        return False

    def _role_click(self, page):
        btn = page.get_by_role(
            "button", name=re.compile("воспроизвести|слушать|play", re.I)).first
        if btn.count() and btn.is_visible():
            btn.click(timeout=1500)
            return True
        return False

    def _js_play(self, page):
        return page.evaluate("""async () => {
            const a = Array.from(document.querySelectorAll('audio')).find(x => x.src);
            if (!a) return false;
            try { await a.play(); return true; } catch (e) { return false; }
        }""")

    def _click_play(self, page):
        strategies = [("click:" + s, lambda s=s: self._trusted_click(page, s))
                      for s in PLAY_SELECTORS]
        strategies.append(("role", lambda: self._role_click(page)))
        strategies.append(("js-play", lambda: self._js_play(page)))
        tried = []
        for name, fn in strategies:
            try:
                if not fn():
                    continue
            except Exception:
                continue
            tried.append(name)
            for _ in range(6):                 # верификация: реально ли заиграло
                page.wait_for_timeout(400)
                st = self._audio_state(page)
                if st.get("has") and not st.get("paused"):
                    return True, name
        return False, ",".join(tried) or "ничего не нашлось"

    # ---------- транспорт (медиаклавиши) ----------
    def pause(self):    self._send_key("play/pause media"); return "Пауза"
    def next(self):     self._send_key("next track");       return "Следующий трек"
    def prev(self):     self._send_key("previous track");   return "Предыдущий трек"
    def louder(self, step=3):  self._send_key("volume up", int(step or 3));   return "Громче"
    def quieter(self, step=3): self._send_key("volume down", int(step or 3)); return "Тише"
    def mute(self):     self._send_key("volume mute"); return "Звук выключен"
    def unmute(self):   self._send_key("volume mute"); return "Звук включен"

    def resume(self):
        page = self._get_page()
        if page:
            try:
                dismiss_dialogs(page)
            except Exception:
                pass
        self._send_key("play/pause media")
        return "Играю"

    # ---------- требует Chrome ----------
    def play_playlist(self, url, name):
        page = self._get_page(create=True)
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        if "login" in page.url or page.locator('input[type="password"]').count():
            return ("В этом профиле Chrome нет входа в VK — "
                    "залогиньтесь один раз в его окне")
        dismiss_dialogs(page)
        ok, info = self._click_play(page)
        if ok:
            return f"Включаю: {name}"
        return (f"Не удалось запустить {name} (пробовала: {info}). "
                f"Проверьте: вход в VK в окне ассистента "
                f"и флаг autoplay в chrome://version")

    def status(self):
        page = self._get_page()
        if not page:
            return ("Chrome не запущен — скажите «включи плейлист …» "
                    "или запустите start_chrome.bat")
        for sel in TITLE_SELECTORS:
            try:
                loc = page.locator(sel).first
                if loc.count():
                    t = loc.inner_text().strip()
                    if t:
                        return f"Сейчас играет: {t}"
            except Exception:
                pass
        return "Не удалось прочитать трек"


def start_watcher(cfg):
    def loop():
        from playwright.sync_api import sync_playwright
        while True:
            try:
                with sync_playwright() as pw:
                    b = pw.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{cfg.get('debug_port', 9222)}")
                    page = next((p for p in b.contexts[0].pages
                                 if "vk.com/music" in p.url), None)
                    if page:
                        dismiss_dialogs(page)
                        if cfg.get("mute_ads"):
                            ad = page.locator("text=Реклама").count() > 0
                            page.evaluate(
                                "() => document.querySelectorAll('audio')"
                                f".forEach(a => a.muted = {str(ad).lower()})")
            except Exception:
                pass
            time.sleep(3)
    threading.Thread(target=loop, daemon=True).start()


def register_music(router, player, playlists):
    def resolve(name):
        name = name.strip()
        if name.startswith("http"):
            return name, name
        url = playlists.get(name)
        if not url:
            raise ValueError(f"плейлист '{name}' не найден в config.json")
        return url, name

    router.register(r"(?:включи|поставь|запусти) плейлист (?P<name>.+)",
                    lambda name: player.play_playlist(*resolve(name)))
    router.register(r"^(пауза|стоп|останови музыку)$", lambda: player.pause())
    router.register(r"^(продолжи|играй|включи музыку|поставь музыку)$", lambda: player.resume())
    router.register(r"^(дальше|следующий трек|следующая)$", lambda: player.next())
    router.register(r"^(назад|предыдущий трек|предыдущая)$", lambda: player.prev())
    router.register(r"^громче(?: на (?P<step>\d+))?$", lambda step=3: player.louder(step))
    router.register(r"^тише(?: на (?P<step>\d+))?$", lambda step=3: player.quieter(step))
    router.register(r"^(выключи звук|без звука)$", lambda: player.mute())
    router.register(r"^(включи звук|верни звук)$", lambda: player.unmute())
    router.register(r"^(что играет|статус|какой трек)$", lambda: player.status())
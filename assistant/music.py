import json
import pathlib
import re
import socket
import subprocess
import threading
import time

import keyboard

DEFAULT_PLAY_SELECTORS = [
    # CTA "Слушать" — настоящая кнопка запуска плейлиста (vkuiButton, иконка play_24)
    'button.vkuiButton__host:has-text("Слушать")',
    'button.vkuiButton__host:has(svg.vkuiIcon--play_24):has-text("Слушать")',
    'button:has(svg.vkuiIcon--play_24):has-text("Слушать")',
    # shuffle-вариант
    'button:has-text("Слушать вперемешку")',
    # CTA "Воспроизвести" (на случай других страниц)
    'button.vkuiButton__host:has-text("Воспроизвести")',
]

DEFAULT_TITLE_SELECTORS = [
    '.top_audio_player_title',
    '.audio_row.current .audio_row__title',
    '.audio_row.playing .audio_row__title',
    '[class*="AudioPlayer"] [class*="title"]',
]


def _port_open(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


def _chrome_using_profile(profile_path: str) -> bool:
    """Грубая проверка: есть ли процесс chrome.exe с данным --user-data-dir."""
    try:
        ps = (
            "Get-CimInstance Win32_Process -Filter \"name='chrome.exe'\" "
            "| Select-Object -ExpandProperty CommandLine"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=5,
            encoding="utf-8", errors="replace"
        )
        return profile_path.lower() in (result.stdout or "").lower()
    except Exception:
        return False


def ensure_chrome(cfg):
    port = cfg.get("debug_port", 9222)
    if _port_open(port):
        return

    profile = cfg["chrome_profile"]
    if _chrome_using_profile(profile):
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
        if _port_open(port):
            return
        time.sleep(0.5)
    raise RuntimeError(
        f"Chrome не поднялся с портом отладки {port} за 15 сек. "
        f"Проверь, что профиль '{profile}' не занят другим окном Chrome."
    )


def dismiss_dialogs(page):
    for txt in ("Продолжить прослушивание", "Продолжить"):
        try:
            btn = page.get_by_role("button", name=re.compile(txt, re.I)).first
            if btn.count() and btn.is_visible():
                btn.click(timeout=1500)
        except Exception:
            pass


class HybridPlayer:
    VK_URL = re.compile(r"https?://(www\.)?vk\.(com|ru|me)/")

    def __init__(self, cfg):
        self.cfg = cfg
        self._pw = self._browser = self._page = None
        self._play_selectors = cfg.get("play_selectors") or DEFAULT_PLAY_SELECTORS
        self._title_selectors = cfg.get("title_selectors") or DEFAULT_TITLE_SELECTORS

    def _send_key(self, key, times=1):
        for _ in range(int(times)):
            keyboard.send(key)

    def _get_page(self, create=False):
        if self._page and not self._page.is_closed():
            return self._page
        if not create and not _port_open(self.cfg.get("debug_port", 9222)):
            return None
        if create:
            ensure_chrome(self.cfg)
        from playwright.sync_api import sync_playwright
        if self._pw is None:
            self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.connect_over_cdp(
                f"http://127.0.0.1:{self.cfg.get('debug_port', 9222)}")
        except Exception:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(
                f"http://127.0.0.1:{self.cfg.get('debug_port', 9222)}")
        ctx = self._browser.contexts[0]
        self._page = next((p for p in ctx.pages if self.VK_URL.search(p.url)), None)
        if self._page is None and create:
            self._page = ctx.new_page()
        return self._page

    def _wait_hydrated(self, page, timeout=25000):
        """Ждём гидратацию SPA. Вторая стадия необязательна — просто лог."""
        try:
            page.wait_for_function(
                """() => document.querySelectorAll('[data-vkit-skeleton]').length === 0""",
                timeout=timeout
            )
            print("[debug] Скелетоны исчезли")
        except Exception as e:
            print(f"[debug] Таймаут ожидания скелетонов: {e}")

        marker = (
            'button:has-text("Слушать"), '
            'button:has-text("Воспроизвести"), '
            'button[aria-label="Воспроизвести"], '
            'button[aria-label="Слушать"], '
            '[data-testid="audio_player_play"], '
            '.audio_row__play_btn, '
            '[class*="audio_row"], '
            '[data-testid*="audio_row"], '
            'audio'
        )
        try:
            page.locator(marker).first.wait_for(state="visible", timeout=8000)
            print("[debug] Контент плеера появился")
        except Exception:
            print("[debug] Маркеры плеера не найдены за 8с — продолжаю")

    def _is_playing(self, page):
        """Состояние по DOM (кнопка 'Пауза'). Мета — из mediaSession."""
        meta = None
        try:
            ms = page.evaluate("""() => {
                const m = navigator.mediaSession && navigator.mediaSession.metadata;
                if (!m) return null;
                return {title: m.title || '', artist: m.artist || ''};
            }""")
            if ms and (ms.get("title") or ms.get("artist")):
                meta = ms
        except Exception:
            pass

        try:
            playing = page.evaluate("""() =>
                Array.from(document.querySelectorAll('button')).some(b => {
                    const t = (b.textContent || '').trim();
                    return t === 'Пауза' || t === 'Приостановить';
                })
            """)
            return bool(playing), meta
        except Exception:
            return False, meta

    def _is_toggle_player_button(self, loc) -> bool:
        """True для toggle-кнопок верхнего плеера (play/pause текущей очереди)."""
        try:
            cls = loc.evaluate("b => b.className || ''")
            return ("vkit-UiSpgz" in cls) or ("vkit-5RxndQ" in cls)
        except Exception:
            return False

    def _is_pause_button(self, loc) -> bool:
        """True, если кнопка сейчас в состоянии паузы — её нельзя жать для старта плейлиста."""
        try:
            info = loc.evaluate("""b => {
                const a = (b.getAttribute('aria-label') || '').toLowerCase();
                const t = (b.textContent || '').trim().toLowerCase();
                return {aria: a, text: t};
            }""")
            a, t = info.get("aria", ""), info.get("text", "")
            return ("пауз" in a or "приостанов" in a or
                    "пауз" in t or "приостанов" in t or "pause" in a)
        except Exception:
            return False

    def _confirm_queue_replace(self, page):
        """Если VK показал диалог «Заменить очередь?» — соглашаемся."""
        for txt in ("Заменить", "Начать воспроизведение", "Включить", "Да"):
            try:
                btn = page.get_by_role("button", name=re.compile(f"^{txt}$", re.I)).first
                if btn.count() and btn.is_visible():
                    btn.click(timeout=1500)
                    page.wait_for_timeout(200)
                    return
            except Exception:
                pass

    def _wait_queue_switch(self, page, before_np, before_playing, timeout_s=8):
        """Ждём реальной смены очереди. Возвращает (успех, описание)."""
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            page.wait_for_timeout(500)
            playing, _ = self._is_playing(page)
            if playing and not before_playing:
                return True, "старт с паузы"
        after_np = now_playing() or ""
        if after_np and after_np != before_np:
            return True, f"трек: {after_np}"
        if before_playing and after_np == before_np:
            return False, f"трек не сменился ({after_np})"
        if not after_np:
            return False, "плеер молчит (SMTC пуст)"
        return False, "нет эффекта"

    def _js_play(self, page):
        try:
            return page.evaluate("""() => {
                const a = Array.from(document.querySelectorAll('audio')).find(x => x.src);
                if (!a) return false;
                a.play();
                return true;
            }""")
        except Exception:
            return False

    def _click_play(self, page):
        before_np = now_playing() or ""
        before_playing, _ = self._is_playing(page)
        print(f"[debug] До клика: playing={before_playing}, np={before_np!r}")

        # 0. Если CTA плейлиста уже "Пауза" и очередь играет — этот плейлист активен
        for sel in ('[data-testid="MusicPlaylistPage"] button[aria-label="Пауза"]',
                    'button:has-text("Пауза")'):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible() and self._is_pause_button(loc) and before_playing:
                    print(f"[debug] Плейлист уже активен и играет ({sel})")
                    return True, f"already-active:{sel}"
            except Exception:
                pass

        # 1. Клик по первой строке трека — надёжнее всего переключает очередь
        for sel in ('[class*="audio_row"]', '[data-testid*="audio_row"]', '[class*="AudioRow"]'):
            try:
                row = page.locator(sel).first
                if row.count() and row.is_visible():
                    print(f"[debug] Клик по строке: {sel}")
                    row.click(timeout=2000)
                    self._confirm_queue_replace(page)
                    ok, info = self._wait_queue_switch(page, before_np, before_playing)
                    if ok:
                        print(f"[debug] Играет: {info}")
                        return True, f"row:{sel}"
                    print(f"[debug] Строка не сработала: {info}")
            except Exception as e:
                print(f"[debug] Ошибка {sel}: {e}")

        # 2. CTA "Слушать" — НЕ toggle верхнего плеера
        for sel in self._play_selectors:
            try:
                loc = page.locator(sel).first
                if not (loc.count() and loc.is_visible()):
                    continue
                if self._is_toggle_player_button(loc):
                    print(f"[debug] {sel} → toggle верхнего плеера, пропускаю")
                    continue
                if self._is_pause_button(loc):
                    print(f"[debug] {sel} → pause, пропускаю")
                    continue
                print(f"[debug] Нажимаю: {sel}")
                loc.click(timeout=3000)
                self._confirm_queue_replace(page)
                ok, info = self._wait_queue_switch(page, before_np, before_playing)
                if ok:
                    print(f"[debug] Играет: {info}")
                    return True, f"cta:{sel}"
                print(f"[debug] CTA без эффекта: {info}")
            except Exception as e:
                print(f"[debug] Ошибка {sel}: {e}")

        # js_play-фолбэк убран намеренно: он дёргает audio.play() у текущего audio-элемента,
        # т.е. продолжает предыдущую очередь, а не запускает новую.
        return False, "не нашёл рабочую кнопку Слушать"

    # ---------- транспорт ----------
    def pause(self):
        page = self._get_page()
        if page:
            playing, _ = self._is_playing(page)
            if not playing:
                return "Уже на паузе"
            for sel in (
                    'button[class*="vkit-5RxndQ"]:has-text("Пауза")',
                    'button:has-text("Пауза")',
                    'button:has-text("Приостановить")',
            ):
                try:
                    loc = page.locator(sel).first
                    if loc.count() and loc.is_visible():
                        print(f"[debug] pause: клик {sel}")
                        loc.click(timeout=3000)
                        page.wait_for_timeout(400)
                        if not self._is_playing(page)[0]:
                            return "Пауза"
                except Exception as e:
                    print(f"[debug] pause: {sel} → {e}")
        self._send_key("play/pause media")
        return "Пауза"

    def resume(self):
        page = self._get_page()
        if page:
            try:
                dismiss_dialogs(page)
            except Exception:
                pass
            playing, _ = self._is_playing(page)
            if playing:
                return "Уже играет"
            for sel in (
                    'button[class*="vkit-5RxndQ"]:has-text("Воспроизвести")',
                    'button:has-text("Воспроизвести")',
                    'button[aria-label="Воспроизвести"]',
            ):
                try:
                    loc = page.locator(sel).first
                    if loc.count() and loc.is_visible():
                        print(f"[debug] resume: клик {sel}")
                        loc.click(timeout=3000)
                        page.wait_for_timeout(400)
                        if self._is_playing(page)[0]:
                            return "Играю"
                except Exception as e:
                    print(f"[debug] resume: {sel} → {e}")
        self._send_key("play/pause media")
        return "Играю"

    def next(self):
        self._send_key("next track")
        return "Следующий трек"

    def prev(self):
        self._send_key("previous track")
        return "Предыдущий трек"

    def _set_system_volume(self, delta_pct):
        """delta_pct: +N — громче на N%, -N — тише. Возвращает True при успехе."""
        # 1. pycaw — точный контроль громкости Windows
        try:
            from pycaw.pycaw import AudioUtilities
            vol = AudioUtilities.GetSpeakers().EndpointVolume
            cur = vol.GetMasterVolumeLevelScalar()
            new = max(0.0, min(1.0, cur + delta_pct / 100.0))
            vol.SetMasterVolumeLevelScalar(new, None)
            print(f"[debug] pycaw: громкость {cur:.2f} → {new:.2f}")
            return True
        except ImportError:
            print("[debug] pycaw не установлен, пробую keyboard")
        except Exception as e:
            print(f"[debug] pycaw ошибка: {e}")

        # 2. keyboard — медиа-клавиша, 2% за нажатие
        key = "volume up" if delta_pct > 0 else "volume down"
        presses = max(1, abs(int(delta_pct)) // 2)
        try:
            keyboard.send(key, presses)
            print(f"[debug] keyboard: {key} × {presses} (≈{presses * 2}%)")
            return True
        except Exception as e:
            print(f"[debug] keyboard ошибка: {e}")
            return False

    def _find_volume_slider(self, page):
        """Находит именно слайдер громкости (не перемотку)."""
        for sel in (
                '[role="slider"][aria-valuemax="1"]',
                '[role="slider"][aria-valuemin="0"][aria-valuemax="1"]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                pass
        return None

    def _open_volume_popover(self, page):
        """Открывает поповер громкости (hover/клик по динамику)."""
        for sel in (
                'button[aria-label*="Выключить звук"]',
                'button[aria-label*="Включить звук"]',
                'button[aria-label*="Звук"]',
                'button[class*="vkit-LebtUz"]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    print(f"[debug] volume popover: hover {sel}")
                    loc.hover()
                    page.wait_for_timeout(500)
                    if self._find_volume_slider(page) is None:
                        loc.click()
                        page.wait_for_timeout(500)
                    return True
            except Exception as e:
                print(f"[debug] volume popover {sel}: {e}")
        return False

    def _get_vk_volume(self, page):
        """Текущая громкость VK (0..100) или None."""
        sl = self._find_volume_slider(page)
        if sl is None:
            self._open_volume_popover(page)
            sl = self._find_volume_slider(page)
        if sl is None:
            return None
        try:
            val = sl.get_attribute("aria-valuenow")
            return int(val) if val is not None else None
        except Exception:
            return None

    def _set_vk_volume(self, page, target):
        """Установить громкость VK (0..100) через клик/drag по слайдеру громкости."""
        slider = self._find_volume_slider(page)
        if slider is None:
            self._open_volume_popover(page)
            slider = self._find_volume_slider(page)
        if slider is None:
            print("[debug] VK volume slider не найден")
            return False

        try:
            box = slider.bounding_box()
            if not box or box["width"] <= 0:
                return False
            cur = self._get_vk_volume(page) or 0
            fraction = max(0.0, min(1.0, target / 100.0))
            target_x = box["x"] + box["width"] * fraction
            target_y = box["y"] + box["height"] / 2

            page.mouse.click(target_x, target_y)
            page.wait_for_timeout(250)
            new_val = self._get_vk_volume(page)
            if new_val is not None and abs(new_val - target) <= 5:
                print(f"[debug] VK volume: {cur} → {new_val} (клик)")
                return True

            cur_frac = cur / 100.0
            start_x = box["x"] + box["width"] * cur_frac
            page.mouse.move(start_x, target_y)
            page.mouse.down()
            page.mouse.move(target_x, target_y, steps=6)
            page.mouse.up()
            page.wait_for_timeout(250)
            new_val = self._get_vk_volume(page)
            print(f"[debug] VK volume: {cur} → {new_val} (drag)")
            return new_val is not None and abs(new_val - target) <= 5
        except Exception as e:
            print(f"[debug] VK volume ошибка: {e}")
            return False

    def _change_volume_js(self, sign, step):
        """Fallback: изменение audio.volume в браузере. Возвращает True, только если реально изменил."""
        page = self._get_page()
        if not page:
            return False
        try:
            result = page.evaluate(f"""() => {{
                const audios = Array.from(document.querySelectorAll('audio'));
                if (!audios.length) return {{ok: false, reason: 'no audio elements'}};
                let changed = 0;
                for (const a of audios) {{
                    const oldV = a.volume;
                    const newV = Math.max(0, Math.min(1, oldV + ({sign} * {step}) * 0.05));
                    if (newV !== oldV) {{ a.volume = newV; changed++; }}
                }}
                return {{ok: changed > 0, count: audios.length, changed}};
            }}""")
            print(f"[debug] JS volume: {result}")
            return bool(result and result.get("ok"))
        except Exception as e:
            print(f"[debug] JS volume ошибка: {e}")
            return False

    def louder(self, step=3):
        step = int(step or 3)
        delta = step * 5
        page = self._get_page()
        if page:
            cur = self._get_vk_volume(page)
            if cur is not None:
                target = min(100, cur + delta)
                if self._set_vk_volume(page, target):
                    return f"Громче ({target}%)"
        if self._set_system_volume(+delta):
            return f"Громче на {delta}%"
        return "Не удалось увеличить громкость"

    def quieter(self, step=3):
        step = int(step or 3)
        delta = step * 5
        page = self._get_page()
        if page:
            cur = self._get_vk_volume(page)
            if cur is not None:
                target = max(0, cur - delta)
                if self._set_vk_volume(page, target):
                    return f"Тише ({target}%)"
        if self._set_system_volume(-delta):
            return f"Тише на {delta}%"
        return "Не удалось уменьшить громкость"

    def mute(self):
        page = self._get_page()
        if page:
            try:
                page.evaluate("() => { const a = document.querySelector('audio'); if (a) a.muted = true; }")
                return "Звук выключен"
            except Exception:
                pass
        self._send_key("volume mute")
        return "Звук выключен"

    def unmute(self):
        page = self._get_page()
        if page:
            try:
                page.evaluate("() => { const a = document.querySelector('audio'); if (a) a.muted = false; }")
                return "Звук включен"
            except Exception:
                pass
        self._send_key("volume mute")
        return "Звук включен"

    # ---------- навигация ----------
    def _get_user_id(self):
        """Достаёт owner_id пользователя из плейлистов в config.json."""
        if self.cfg.get("user_id"):
            return str(self.cfg["user_id"]).lstrip("-")
        for url in (self.cfg.get("playlists") or {}).values():
            m = re.search(r"/playlist/(-?\d+)_\d+", str(url))
            if m:
                uid = m.group(1)
                if not uid.startswith("-"):  # отбрасываем сообщества
                    return uid
        return None

    def _library_url(self):
        """URL общей библиотеки пользователя (вкладка 'Моя музыка')."""
        base = self.cfg.get("vk_url", "https://vk.com/music").rstrip("/")
        domain = base.split("/music")[0] if "/music" in base else base

        if self.cfg.get("library_url"):
            return self.cfg["library_url"]

        uid = self._get_user_id()
        if uid:
            return f"{domain}/audios{uid}?section=all"

        # fallback — но это и есть «Недавно прослушанные»/«Для вас»
        return f"{domain}/audios?section=all"

    def _open_library(self, page):
        """Открывает страницу общей библиотеки пользователя и ждёт загрузки."""
        url = self._library_url()
        print(f"[debug] Открываю библиотеку: {url}")
        page.goto(url, wait_until="domcontentloaded")

        if "login" in page.url or page.locator('input[type="password"]').count():
            return False, "В этом профиле Chrome нет входа в VK — залогиньтесь один раз"

        try:
            page.wait_for_function(
                "() => document.querySelectorAll('[data-vkit-skeleton]').length === 0",
                timeout=15000
            )
            print("[debug] Скелетоны исчезли")
        except Exception as e:
            print(f"[debug] Скелетоны: {e}")
        page.wait_for_timeout(2000)
        return True, "ok"

    def play_library_from_first(self):
        """Включает библиотеку с первого трека (не recent)."""
        page = self._get_page(create=True)
        ok, msg = self._open_library(page)
        if not ok:
            return msg

        before_np = now_playing() or ""
        before_playing, _ = self._is_playing(page)

        try:
            # На странице два набора треков:
            #   1) recent — в горизонтальном скролле, с классом vkui-inline-size
            #   2) библиотека — вертикальный список, БЕЗ vkui-inline-size
            all_count = page.locator('[data-audio-id]').count()
            library_tracks = page.locator(
                '[data-audio-id]:not([class*="vkui-inline-size"])'
            )
            lib_count = library_tracks.count()
            print(f"[debug] Всего треков: {all_count}, из них в библиотеке: {lib_count}")

            if lib_count == 0:
                return "Не нашёл треков библиотеки (только recent)"

            first_row = library_tracks.first

            try:
                first_row.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
            except Exception:
                pass
            try:
                first_row.hover()
                page.wait_for_timeout(300)
            except Exception:
                pass

            play_btn = first_row.locator(
                '[role="button"][aria-label="Начать прослушивание"]'
            ).first
            if not play_btn.count():
                play_btn = first_row.locator('[aria-label="Начать прослушивание"]').first
            if not play_btn.count():
                return "Не нашёл кнопку play у первого трека библиотеки"

            print("[debug] Клик по play первого трека библиотеки")
            play_btn.click(timeout=3000, force=True)
            self._confirm_queue_replace(page)
            ok2, info = self._wait_queue_switch(page, before_np, before_playing)
            if ok2:
                return f"Играю библиотеку: {info}"
            return f"Кликнул, но не заиграло ({info})"
        except Exception as e:
            return f"Ошибка запуска библиотеки: {e}"

    def play_library_shuffle(self):
        """Перемешивает и запускает всю библиотеку пользователя."""
        page = self._get_page(create=True)
        ok, msg = self._open_library(page)
        if not ok:
            return msg

        before_np = now_playing() or ""
        before_playing, _ = self._is_playing(page)

        for sel in (
                '[role="button"]:has(svg.vkuiIcon--shuffle_outline_28)',
                '[role="button"]:has-text("Перемешать все")',
                'div[role="button"]:has-text("Перемешать")',
        ):
            try:
                loc = page.locator(sel).first
                if not (loc.count() and loc.is_visible()):
                    continue
                print(f"[debug] Перемешать все: {sel}")
                loc.click(timeout=3000)
                self._confirm_queue_replace(page)
                ok2, info = self._wait_queue_switch(page, before_np, before_playing)
                if ok2:
                    return f"Перемешиваю: {info}"
                print(f"[debug] shuffle без эффекта: {info}")
            except Exception as e:
                print(f"[debug] {sel}: {e}")

        return "Не нашёл кнопку 'Перемешать все'"

    def play_playlist(self, url, name):
        page = self._get_page(create=True)
        print(f"[debug] Открываю {url}")
        page.goto(url, wait_until="domcontentloaded")

        if "login" in page.url or page.locator('input[type="password"]').count():
            return ("В этом профиле Chrome нет входа в VK — "
                    "залогиньтесь один раз в его окне")

        self._wait_hydrated(page)
        dismiss_dialogs(page)
        ok, info = self._click_play(page)

        if ok:
            return f"Включаю: {name}"

        try:
            debug_info = page.evaluate("""() => {
                const skeletons = document.querySelectorAll('[data-vkit-skeleton]').length;
                const audioRows = document.querySelectorAll('[class*="audio_row"], [data-testid*="audio_row"]').length;
                const audios = document.querySelectorAll('audio').length;
                const buttons = Array.from(document.querySelectorAll('button'))
                    .slice(0, 20)
                    .map(b => (b.getAttribute('aria-label') || b.textContent || '').trim().slice(0, 30));
                return {skeletons, audioRows, audios, buttons, url: location.href};
            }""")
            print(f"[debug] Диагностика: {debug_info}")
            return (f"Не удалось запустить {name} ({info}). "
                    f"Скелетонов: {debug_info['skeletons']}, "
                    f"аудио-строк: {debug_info['audioRows']}, "
                    f"audio-элементов: {debug_info['audios']}. "
                    f"URL: {debug_info['url']}")
        except Exception:
            return f"Не удалось запустить {name} (попытка: {info})"

    def status(self):
        page = self._get_page()
        if page:
            try:
                playing, meta = self._is_playing(page)
                if meta and (meta.get("title") or meta.get("artist")):
                    t, a = meta.get("title", ""), meta.get("artist", "")
                    suffix = "" if playing else " (на паузе)"
                    line = f"Сейчас играет: {t} — {a}".strip(" —:")
                    return line + suffix
            except Exception:
                pass
        np = now_playing()
        if np:
            return f"Сейчас играет: {np}"
        return "Ничего не играет или не удалось прочитать трек"

    # ---------- shuffle ----------
    def _find_shuffle_button(self, page):
        """Ищем видимую кнопку 'Слушать вперемешку' с data-testactive."""
        # 1. filter по тексту + data-testactive — самый надёжный
        try:
            loc = page.locator('button[data-testactive]').filter(has_text="Слушать вперемешку")
            n = loc.count()
            for i in range(n):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        print(f"[debug] shuffle: matched filter+text idx {i}/{n}")
                        return el
                except Exception:
                    continue
        except Exception as e:
            print(f"[debug] shuffle filter err: {e}")

        # 2. Fallback: видимая кнопка с data-testactive и shuffle-иконкой
        try:
            loc = page.locator('button[data-testactive]')
            n = loc.count()
            for i in range(n):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    if el.locator('svg[class*="shuffle"]').count() > 0:
                        print(f"[debug] shuffle: matched svg idx {i}/{n}")
                        return el
                except Exception:
                    continue
        except Exception as e:
            print(f"[debug] shuffle iter err: {e}")

        print("[debug] shuffle: not found")
        return None

    def _find_repeat_button(self, page):
        """Ищем видимую кнопку с data-teststate (она уникальна для repeat)."""
        try:
            loc = page.locator('button[data-teststate]')
            n = loc.count()
            for i in range(n):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        print(f"[debug] repeat: matched idx {i}/{n}")
                        return el
                except Exception:
                    continue
        except Exception as e:
            print(f"[debug] repeat iter err: {e}")

        # Fallback: видимая кнопка с repeat-иконкой
        try:
            loc = page.locator('button')
            n = loc.count()
            for i in range(n):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    if el.locator('svg[class*="repeat"]').count() > 0:
                        print(f"[debug] repeat: matched svg idx {i}/{n}")
                        return el
                except Exception:
                    continue
        except Exception as e:
            print(f"[debug] repeat fallback err: {e}")

        print("[debug] repeat: not found")
        return None

    def _get_shuffle_state(self, loc):
        try:
            val = loc.get_attribute("data-testactive")
            print(f"[debug] shuffle: data-testactive={val!r}")
            if val is None:
                return None
            v = val.strip().lower()
            if v == "true":
                return "on"
            if v == "false":
                return "off"
            return None
        except Exception:
            return None

    def _shuffle_click(self, loc):
        try:
            loc.evaluate("""b => {
                const opts = {bubbles: true, cancelable: true, view: window};
                b.dispatchEvent(new PointerEvent('pointerdown', opts));
                b.dispatchEvent(new MouseEvent('mousedown', opts));
                b.dispatchEvent(new PointerEvent('pointerup', opts));
                b.dispatchEvent(new MouseEvent('mouseup', opts));
                b.dispatchEvent(new MouseEvent('click', opts));
            }""")
            return True
        except Exception as e:
            print(f"[debug] shuffle click err: {e}")
            return False

    def shuffle_on(self):
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        loc = self._find_shuffle_button(page)
        if loc is None:
            return "Кнопка шафла не найдена"

        cur = self._get_shuffle_state(loc)
        print(f"[debug] shuffle state before: {cur}")

        if cur == "off":
            if not self._shuffle_click(loc):
                return "Не удалось нажать шафл"
            page.wait_for_timeout(300)
            return "Шафл включён"

        if cur == "on":
            print("[debug] shuffle уже вкл — пересоздаю (выкл → вкл)")
            if not self._shuffle_click(loc):
                return "Не удалось выключить шафл"
            page.wait_for_timeout(400)
            if not self._shuffle_click(loc):
                return "Не удалось включить шафл"
            page.wait_for_timeout(300)
            return "Шафл пересоздан"

        return "Не удалось определить состояние шафла"

    def shuffle_off(self):
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        loc = self._find_shuffle_button(page)
        if loc is None:
            return "Кнопка шафла не найдена"

        cur = self._get_shuffle_state(loc)
        print(f"[debug] shuffle state before: {cur}")

        if cur == "on":
            if not self._shuffle_click(loc):
                return "Не удалось выключить шафл"
            page.wait_for_timeout(300)
            return "Шафл выключен"

        if cur == "off":
            return "Шафл уже выключен"

        return "Не удалось определить состояние шафла"

    # ---------- repeat ----------

    def _debug_dump_player_buttons(self, page, label=""):
        try:
            info = page.evaluate(r"""() => {
                return Array.from(document.querySelectorAll('button, [role="button"]'))
                    .filter(b => b.offsetParent)
                    .map(b => ({
                        text: (b.textContent || '').trim().slice(0, 30),
                        testactive: b.getAttribute('data-testactive'),
                        teststate: b.getAttribute('data-teststate'),
                        icon: Array.from(b.querySelectorAll('svg'))
                            .map(s => s.getAttribute('class') || '')
                            .join(' ').slice(0, 140)
                    }))
                    .filter(b =>
                        b.testactive !== null || b.teststate !== null ||
                        /shuffle|repeat/i.test(b.icon) ||
                        /перемеш|повтор|мешив/i.test(b.text)
                    )
                    .slice(0, 20);
            }""")
            print(f"[debug] {label} dump:")
            for b in info:
                print(f"  text={b['text']!r} testactive={b['testactive']} "
                      f"teststate={b['teststate']} icon={b['icon'][:90]!r}")
        except Exception as e:
            print(f"[debug] {label} dump err: {e}")

    def _get_repeat_state(self, loc):
        """'off' | 'queue' | 'track' | None (значения data-teststate: None/queue/audio)."""
        try:
            val = loc.get_attribute("data-teststate")
            # Атрибут может отсутствовать, быть пустым или "none" — всё это выключенный повтор
            if val is None or val.strip() == "" or val.lower() in ("none", "off"):
                return "off"
            v = val.strip().lower()
            if v == "queue":
                return "queue"
            if v == "audio":
                return "track"
            print(f"[debug] repeat: неизвестное data-teststate={val!r}")
            return "off"
        except Exception as e:
            print(f"[debug] repeat state err: {e}")
            return None

    def _repeat_click(self, loc):
        try:
            loc.click(timeout=3000)
            return True
        except Exception as e:
            print(f"[debug] repeat click err: {e}")
            return False

    def repeat(self, target):
        """target: 'off' | 'queue' | 'track'. Циклично кликает до нужного."""
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        loc = self._find_repeat_button(page)
        if loc is None:
            return "Кнопка повтора не найдена"

        cur = self._get_repeat_state(loc)
        if cur == target:
            return f"Повтор уже: {self._repeat_label(target)}"

        for _ in range(4):
            if not self._repeat_click(loc):
                break
            page.wait_for_timeout(300)
            cur = self._get_repeat_state(loc)
            if cur == target:
                return f"Повтор: {self._repeat_label(target)}"

        return f"Не удалось переключить повтор в '{target}' (сейчас: {cur})"

    def _repeat_label(self, s):
        return {"off": "выключен", "queue": "очередь", "track": "трек"}.get(s, s)


PLAYLISTS_CACHE = "playlists_cache.json"

def fetch_playlists(page, cfg, cache_path=PLAYLISTS_CACHE):
    """Собирает плейлисты со страницы «Все плейлисты» и сохраняет в JSON."""
    import json, pathlib

    base = cfg.get("vk_url", "https://vk.com/music").rstrip("/")
    domain = base.split("/music")[0] if "/music" in base else base
    url = f"{domain}/audios?section=all&block=my_playlists"

    print(f"[debug] Открываю список плейлистов: {url}")
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)

    # Прокручиваем вниз, чтобы догрузились карточки (ленивая загрузка)
    prev_count = 0
    for _ in range(8):
        page.mouse.wheel(0, 2000)
        page.wait_for_timeout(800)
        cur = page.locator('[data-id]').count()
        if cur == prev_count:
            break
        prev_count = cur

    # Извлекаем карточки плейлистов.
    # raw-строка, чтобы Python не съел \n и прочие escape-последовательности.
    cards = page.evaluate(r"""() => {
        const result = [];
        const seen = new Set();

        document.querySelectorAll('[data-id]').forEach(el => {
            const id = el.getAttribute('data-id') || '';
            if (!/^\d+_\d+$/.test(id)) return;
            if (seen.has(id)) return;

            // Название плейлиста — элемент с typography accent (напр. "Мой 2026")
            let title = '';
            const titleEl = el.querySelector('[class*="vkuiTypography__accent"]');
            if (titleEl) {
                title = (titleEl.textContent || '').trim();
            }
            // Fallback: кнопка с aria-label="Открыть"
            if (!title) {
                const openBtn = el.querySelector('[role="button"][aria-label="Открыть"]');
                if (openBtn) title = (openBtn.textContent || '').trim();
            }

            if (!title || title.length > 200) return;
            seen.add(id);
            result.push({id, title});
        });

        return result;
    }""")

    if not cards:
        # Диагностика: что вообще нашлось с data-id
        debug = page.evaluate(r"""() => {
            return Array.from(document.querySelectorAll('[data-id]'))
                .slice(0, 10)
                .map(el => ({
                    id: el.getAttribute('data-id'),
                    text: (el.textContent || '').trim().slice(0, 80)
                }));
        }""")
        print(f"[debug] Карточек не найдено. data-id примеры: {debug}")
        return {}

    playlists = {}
    for c in cards:
        pid, title = c["id"], c["title"]
        url_pl = f"{domain}/music/playlist/{pid}"
        playlists[title] = url_pl

    cache_file = pathlib.Path(cache_path)
    cache_file.write_text(
        json.dumps(playlists, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    print(f"[debug] Сохранено {len(playlists)} плейлистов: {list(playlists.keys())[:10]}")
    return playlists



def start_watcher(cfg):
    def loop():
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = None
        last_dialog = 0.0
        last_launch = 0.0
        port = cfg.get("debug_port", 9222)

        try:
            while True:
                try:
                    # 1. Если не подключены — пробуем поднять Chrome (не чаще раза в 10с)
                    if browser is None or not browser.is_connected():
                        if not _port_open(port):
                            now = time.time()
                            if now - last_launch > 10:
                                print("[watcher] Порт закрыт — поднимаю Chrome...")
                                try:
                                    ensure_chrome(cfg)
                                except Exception as e:
                                    msg = str(e).splitlines()[0]
                                    print(f"[watcher] Chrome не поднят: {msg}")
                                last_launch = now
                            time.sleep(2)
                            continue

                        print("[watcher] Подключаюсь к Chrome...")
                        browser = pw.chromium.connect_over_cdp(
                            f"http://127.0.0.1:{port}")
                        print("[watcher] Подключение установлено")

                    # 2. Обычная работа
                    pages = browser.contexts[0].pages if browser.contexts else []
                    page = next((p for p in pages
                                 if "vk." in p.url and "/music" in p.url), None)
                    if page:
                        now = time.time()
                        if now - last_dialog > 30:
                            dismiss_dialogs(page)
                            last_dialog = now
                        if cfg.get("mute_ads"):
                            ad = page.locator("text=Реклама").count() > 0
                            page.evaluate(
                                "() => document.querySelectorAll('audio')"
                                f".forEach(a => a.muted = {str(ad).lower()})")

                except Exception as e:
                    # Только первая строка — без портянки Call log
                    msg = str(e).splitlines()[0]
                    print(f"[watcher] {msg}")
                    try:
                        if browser:
                            browser.close()
                    except Exception:
                        pass
                    browser = None
                    time.sleep(2)
                    continue

                time.sleep(3)
        finally:
            try:
                if browser:
                    browser.close()
            except Exception:
                pass
            pw.stop()

    threading.Thread(target=loop, daemon=True).start()


def now_playing():
    """Текущий трек через Windows Media Session (PowerShell + SMTC)."""
    ps_script = r'''
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    Function Await($WinRtTask, $ResultType) {
        $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
        $netTask = $asTask.Invoke($null, @($WinRtTask))
        $netTask.Wait(-1) | Out-Null
        $netTask.Result
    }
    [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
    [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
    $manager = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
    $session = $manager.GetCurrentSession()
    if ($session) {
        $props = Await ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
        "$($props.Title)`t$($props.Artist)"
    }
    '''
    try:
        result = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', ps_script],
            capture_output=True,
            text=True,
            timeout=5,
            encoding='utf-8',
            errors='replace'
        )
        if result.returncode == 0 and result.stdout.strip():
            parts = result.stdout.strip().split('\t')
            if len(parts) >= 2 and parts[0]:
                return f"{parts[0]} — {parts[1]}".strip(" —")
            elif parts[0]:
                return parts[0]
    except Exception:
        pass
    return None


def register_music_actions(registry, player, playlists):
    import json, pathlib

    cache_path = pathlib.Path(PLAYLISTS_CACHE)

    def refresh_playlists():
        page = player._get_page(create=True)
        if not page:
            return "Не удалось открыть страницу VK"
        try:
            fetch_playlists(page, player.cfg)
            return "Список плейлистов обновлён"
        except Exception as e:
            return f"Ошибка обновления плейлистов: {e}"



    def _load_cache():
        if cache_path.exists():
            try:
                return json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def play_playlist(name):
        name = name.strip()
        if name.startswith("http"):
            url = name
        else:
            # 1. Сначала ищем в config.json
            url = playlists.get(name)
            if not url:
                # 2. Затем в кэше
                cache = _load_cache()
                url = cache.get(name)
            if not url:
                # 3. Пробуем нечёткий поиск по кэшу
                cache = _load_cache()
                for k, v in cache.items():
                    if name.lower() in k.lower():
                        url = v
                        print(f"[debug] Найдено по частичному совпадению: '{k}'")
                        break
            if not url:
                return (f"Плейлист '{name}' не найден ни в config.json, "
                        f"ни в кэше. Скажи 'обнови плейлисты'.")
        return player.play_playlist(url, name)

    def status():
        np = now_playing()
        if np:
            return f"Сейчас играет: {np}"
        return player.status()

    registry.register("music.play_playlist", play_playlist)
    registry.register("music.pause", player.pause)
    registry.register("music.resume", player.resume)
    registry.register("music.next", player.next)
    registry.register("music.prev", player.prev)
    registry.register("music.louder", lambda step="3": player.louder(step))
    registry.register("music.quieter", lambda step="3": player.quieter(step))
    registry.register("music.mute", player.mute)
    registry.register("music.unmute", player.unmute)
    registry.register("music.status", status)
    registry.register("music.refresh_playlists", refresh_playlists)
    registry.register("music.play_library", player.play_library_from_first)
    registry.register("music.play_library_shuffle", player.play_library_shuffle)
    registry.register("music.shuffle_on", player.shuffle_on)
    registry.register("music.shuffle_off", player.shuffle_off)
    registry.register("music.repeat_off", lambda: player.repeat("off"))
    registry.register("music.repeat_queue", lambda: player.repeat("queue"))
    registry.register("music.repeat_track", lambda: player.repeat("track"))
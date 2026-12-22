import re
import time
import keyboard
from playwright.sync_api import sync_playwright
from .constants import DEFAULT_PLAY_SELECTORS, DEFAULT_TITLE_SELECTORS
from .utils import port_open, dismiss_dialogs, now_playing
from .chrome import ensure_chrome


class HybridPlayer:
    VK_URL = re.compile(r"https?://(www\.)?vk\.(com|ru|me)/")

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._pw = self._browser = self._page = None
        self._play_selectors = cfg.get("play_selectors") or DEFAULT_PLAY_SELECTORS
        self._title_selectors = cfg.get("title_selectors") or DEFAULT_TITLE_SELECTORS

    # --- Core & Page Management ---
    def _send_key(self, key: str, times: int = 1) -> None:
        for _ in range(int(times)):
            keyboard.send(key)

    def _get_page(self, create: bool = False):
        if self._page and not self._page.is_closed():
            return self._page
        if not create and not port_open(self.cfg.get("debug_port", 9222)):
            return None
        if create:
            ensure_chrome(self.cfg)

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

    def _wait_hydrated(self, page, timeout: int = 25000) -> None:
        try:
            page.wait_for_function(
                "() => document.querySelectorAll('[data-vkit-skeleton]').length === 0",
                timeout=timeout
            )
            print("[debug] Скелетоны исчезли")
        except Exception as e:
            print(f"[debug] Таймаут ожидания скелетонов: {e}")

        marker = 'button:has-text("Слушать"), button:has-text("Воспроизвести"), [class*="audio_row"], audio'
        try:
            page.locator(marker).first.wait_for(state="visible", timeout=8000)
            print("[debug] Контент плеера появился")
        except Exception:
            print("[debug] Маркеры плеера не найдены за 8с — продолжаю")

    # --- State Checks ---
    def _is_playing(self, page):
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
        try:
            cls = loc.evaluate("b => b.className || ''")
            return ("vkit-UiSpgz" in cls) or ("vkit-5RxndQ" in cls)
        except Exception:
            return False

    def _is_pause_button(self, loc) -> bool:
        try:
            info = loc.evaluate("""b => {
                const a = (b.getAttribute('aria-label') || '').toLowerCase();
                const t = (b.textContent || '').trim().toLowerCase();
                return {aria: a, text: t};
            }""")
            a, t = info.get("aria", ""), info.get("text", "")
            return ("пауз" in a or "приостанов" in a or "пауз" in t or "приостанов" in t or "pause" in a)
        except Exception:
            return False

    def _confirm_queue_replace(self, page) -> None:
        for txt in ("Заменить", "Начать воспроизведение", "Включить", "Да"):
            try:
                btn = page.get_by_role("button", name=re.compile(f"^{txt}$", re.I)).first
                if btn.count() and btn.is_visible():
                    btn.click(timeout=1500)
                    page.wait_for_timeout(200)
                    return
            except Exception:
                pass

    def _wait_queue_switch(self, page, before_np: str, before_playing: bool, timeout_s: int = 8):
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

    # --- Transport ---
    def _click_play(self, page):
        before_np = now_playing() or ""
        before_playing, _ = self._is_playing(page)
        print(f"[debug] До клика: playing={before_playing}, np={before_np!r}")

        for sel in ('[data-testid="MusicPlaylistPage"] button[aria-label="Пауза"]', 'button:has-text("Пауза")'):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible() and self._is_pause_button(loc) and before_playing:
                    return True, f"already-active:{sel}"
            except Exception:
                pass

        for sel in ('[class*="audio_row"]', '[data-testid*="audio_row"]', '[class*="AudioRow"]'):
            try:
                row = page.locator(sel).first
                if row.count() and row.is_visible():
                    row.click(timeout=2000)
                    self._confirm_queue_replace(page)
                    ok, info = self._wait_queue_switch(page, before_np, before_playing)
                    if ok:
                        return True, f"row:{sel}"
            except Exception:
                pass

        for sel in self._play_selectors:
            try:
                loc = page.locator(sel).first
                if not (loc.count() and loc.is_visible()):
                    continue
                if self._is_toggle_player_button(loc) or self._is_pause_button(loc):
                    continue
                loc.click(timeout=3000)
                self._confirm_queue_replace(page)
                ok, info = self._wait_queue_switch(page, before_np, before_playing)
                if ok:
                    return True, f"cta:{sel}"
            except Exception:
                pass
        return False, "не нашёл рабочую кнопку Слушать"

    def pause(self) -> str:
        page = self._get_page()
        if page:
            playing, _ = self._is_playing(page)
            if not playing:
                return "Уже на паузе"
            for sel in ('button[class*="vkit-5RxndQ"]:has-text("Пауза")', 'button:has-text("Пауза")'):
                try:
                    loc = page.locator(sel).first
                    if loc.count() and loc.is_visible():
                        loc.click(timeout=3000)
                        page.wait_for_timeout(400)
                        if not self._is_playing(page)[0]:
                            return "Пауза"
                except Exception:
                    pass
        self._send_key("play/pause media")
        return "Пауза"

    def resume(self) -> str:
        page = self._get_page()
        if page:
            try:
                dismiss_dialogs(page)
            except Exception:
                pass
            playing, _ = self._is_playing(page)
            if playing:
                return "Уже играет"
            for sel in ('button:has-text("Воспроизвести")', 'button[aria-label="Воспроизвести"]'):
                try:
                    loc = page.locator(sel).first
                    if loc.count() and loc.is_visible():
                        loc.click(timeout=3000)
                        page.wait_for_timeout(400)
                        if self._is_playing(page)[0]:
                            return "Играю"
                except Exception:
                    pass
        self._send_key("play/pause media")
        return "Играю"

    def next(self) -> str:
        self._send_key("next track")
        return "Следующий трек"

    def prev(self) -> str:
        self._send_key("previous track")
        return "Предыдущий трек"

    # --- Volume ---
    def _set_system_volume(self, delta_pct: float) -> bool:
        try:
            from pycaw.pycaw import AudioUtilities
            vol = AudioUtilities.GetSpeakers().EndpointVolume
            cur = vol.GetMasterVolumeLevelScalar()
            new = max(0.0, min(1.0, cur + delta_pct / 100.0))
            vol.SetMasterVolumeLevelScalar(new, None)
            return True
        except Exception:
            key = "volume up" if delta_pct > 0 else "volume down"
            presses = max(1, abs(int(delta_pct)) // 2)
            try:
                keyboard.send(key, presses)
                return True
            except Exception:
                return False

    def _find_volume_slider(self, page):
        for sel in ('[role="slider"][aria-valuemax="1"]', '[role="slider"][aria-valuemin="0"][aria-valuemax="1"]'):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                pass
        return None

    def _open_volume_popover(self, page) -> bool:
        for sel in ('button[aria-label*="Выключить звук"]', 'button[aria-label*="Звук"]'):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    loc.hover()
                    page.wait_for_timeout(500)
                    if self._find_volume_slider(page) is None:
                        loc.click()
                        page.wait_for_timeout(500)
                    return True
            except Exception:
                pass
        return False

    def _get_vk_volume(self, page) -> int | None:
        sl = self._find_volume_slider(page) or (self._open_volume_popover(page) and self._find_volume_slider(page))
        if sl is None:
            return None
        try:
            val = sl.get_attribute("aria-valuenow")
            return int(val) if val is not None else None
        except Exception:
            return None

    def _set_vk_volume(self, page, target: int) -> bool:
        slider = self._find_volume_slider(page)
        if slider is None:
            self._open_volume_popover(page)
            slider = self._find_volume_slider(page)
        if slider is None:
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
            return True
        except Exception:
            return False

    def louder(self, step: int = 3) -> str:
        delta = int(step or 3) * 5
        page = self._get_page()
        if page:
            cur = self._get_vk_volume(page)
            if cur is not None and self._set_vk_volume(page, min(100, cur + delta)):
                return f"Громче ({min(100, cur + delta)}%)"
        if self._set_system_volume(+delta):
            return f"Громче на {delta}%"
        return "Не удалось увеличить громкость"

    def quieter(self, step: int = 3) -> str:
        delta = int(step or 3) * 5
        page = self._get_page()
        if page:
            cur = self._get_vk_volume(page)
            if cur is not None and self._set_vk_volume(page, max(0, cur - delta)):
                return f"Тише ({max(0, cur - delta)}%)"
        if self._set_system_volume(-delta):
            return f"Тише на {delta}%"
        return "Не удалось уменьшить громкость"

    def mute(self) -> str:
        page = self._get_page()
        if page:
            try:
                page.evaluate("() => { const a = document.querySelector('audio'); if (a) a.muted = true; }")
                return "Звук выключен"
            except Exception:
                pass
        self._send_key("volume mute")
        return "Звук выключен"

    def unmute(self) -> str:
        page = self._get_page()
        if page:
            try:
                page.evaluate("() => { const a = document.querySelector('audio'); if (a) a.muted = false; }")
                return "Звук включен"
            except Exception:
                pass
        self._send_key("volume mute")
        return "Звук включен"

    # --- Navigation ---
    def _get_user_id(self) -> str | None:
        if self.cfg.get("user_id"):
            return str(self.cfg["user_id"]).lstrip("-")
        for url in (self.cfg.get("playlists") or {}).values():
            m = re.search(r"/playlist/(-?\d+)_\d+", str(url))
            if m and not m.group(1).startswith("-"):
                return m.group(1)
        return None

    def _library_url(self) -> str:
        base = self.cfg.get("vk_url", "https://vk.com/music").rstrip("/")
        domain = base.split("/music")[0] if "/music" in base else base
        if self.cfg.get("library_url"):
            return self.cfg["library_url"]
        uid = self._get_user_id()
        return f"{domain}/audios{uid}?section=all" if uid else f"{domain}/audios?section=all"

    def _open_library(self, page) -> tuple[bool, str]:
        url = self._library_url()
        page.goto(url, wait_until="domcontentloaded")
        if "login" in page.url or page.locator('input[type="password"]').count():
            return False, "В этом профиле Chrome нет входа в VK — залогиньтесь один раз"
        try:
            page.wait_for_function("() => document.querySelectorAll('[data-vkit-skeleton]').length === 0",
                                   timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(2000)
        return True, "ok"

    def play_library_from_first(self) -> str:
        page = self._get_page(create=True)
        ok, msg = self._open_library(page)
        if not ok:
            return msg

        before_np = now_playing() or ""
        before_playing, _ = self._is_playing(page)

        try:
            library_tracks = page.locator('[data-audio-id]:not([class*="vkui-inline-size"])')
            if library_tracks.count() == 0:
                return "Не нашёл треков библиотеки (только recent)"

            first_row = library_tracks.first
            first_row.scroll_into_view_if_needed()
            page.wait_for_timeout(300)

            play_btn = first_row.locator('[role="button"][aria-label="Начать прослушивание"]').first or \
                       first_row.locator('[aria-label="Начать прослушивание"]').first
            if not play_btn.count():
                return "Не нашёл кнопку play у первого трека библиотеки"

            play_btn.click(timeout=3000, force=True)
            self._confirm_queue_replace(page)
            ok2, info = self._wait_queue_switch(page, before_np, before_playing)
            return f"Играю библиотеку: {info}" if ok2 else f"Кликнул, но не заиграло ({info})"
        except Exception as e:
            return f"Ошибка запуска библиотеки: {e}"

    def play_library_shuffle(self) -> str:
        page = self._get_page(create=True)
        ok, msg = self._open_library(page)
        if not ok:
            return msg

        before_np = now_playing() or ""
        before_playing, _ = self._is_playing(page)

        for sel in ('[role="button"]:has(svg.vkuiIcon--shuffle_outline_28)',
                    '[role="button"]:has-text("Перемешать все")'):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    loc.click(timeout=3000)
                    self._confirm_queue_replace(page)
                    ok2, info = self._wait_queue_switch(page, before_np, before_playing)
                    if ok2:
                        return f"Перемешиваю: {info}"
            except Exception:
                pass
        return "Не нашёл кнопку 'Перемешать все'"

    def play_playlist(self, url, name):
        """Открывает плейлист в новой вкладке, не прерывая текущую музыку."""
        # Убеждаемся, что есть подключение к браузеру
        old_page = self._get_page(create=True)
        if not old_page:
            return "Нет соединения с Chrome"

        # Если открытой VK-вкладки нет — работаем как раньше, без фоновой подготовки
        has_old = self._browser is not None and self._page is not None and not self._page.is_closed()

        ctx = self._browser.contexts[0]
        print(f"[debug] Создаю новую вкладку для {url}")
        new_page = ctx.new_page()

        # Возвращаем фокус на старую — музыка должна продолжать играть
        if has_old:
            try:
                old_page.bring_to_front()
            except Exception:
                pass

        try:
            new_page.goto(url, wait_until="domcontentloaded")
        except Exception as e:
            new_page.close()
            return f"Не удалось открыть {url}: {e}"

        if "login" in new_page.url or new_page.locator('input[type="password"]').count():
            new_page.close()
            return ("В этом профиле Chrome нет входа в VK — "
                    "залогиньтесь один раз в его окне")

        print("[debug] Жду гидратацию новой вкладки")
        self._wait_hydrated(new_page)
        dismiss_dialogs(new_page)

        # Ищем и кликаем CTA «Слушать» через JS (не требует фокуса)
        clicked = new_page.evaluate(r"""() => {
            const buttons = Array.from(document.querySelectorAll('button'));
            for (const b of buttons) {
                const cls = b.className || '';
                const text = (b.textContent || '').trim();
                // Пропускаем toggle верхнего плеера
                if (cls.includes('vkit-5RxndQ')) continue;
                if (cls.includes('vkit-UiSpgz') && text === 'Слушать') continue;
                // CTA «Слушать» в vkuiButton с иконкой play_*
                if (text === 'Слушать' && cls.includes('vkuiButton__host')) {
                    const icon = b.querySelector('svg');
                    const iconCls = icon ? (icon.getAttribute('class') || '') : '';
                    if (iconCls.includes('play')) {
                        b.click();
                        return 'cta';
                    }
                }
            }
            // Fallback: CTA «Воспроизвести»
            for (const b of buttons) {
                const text = (b.textContent || '').trim();
                const cls = b.className || '';
                if (text === 'Воспроизвести' && cls.includes('vkuiButton__host')) {
                    b.click();
                    return 'cta_vospr';
                }
            }
            return 'not_found';
        }""")

        if clicked == 'not_found':
            new_page.close()
            return f"Не нашёл кнопку 'Слушать' для {name}"

        print(f"[debug] Клик по CTA ({clicked}), жду переключение")

        # Даём VK время остановить старую вкладку через синхронизацию
        new_page.wait_for_timeout(800)

        # Если старая всё ещё играет — останавливаем явно
        if has_old and not old_page.is_closed():
            try:
                old_playing, _ = self._is_playing(old_page)
                if old_playing:
                    print("[debug] Старая вкладка всё ещё играет — останавливаю явно")
                    old_page.evaluate(r"""() => {
                        document.querySelectorAll('audio').forEach(a => a.pause());
                    }""")
            except Exception:
                pass
            try:
                old_page.close()
            except Exception:
                pass

        # Обновляем ссылку на активную страницу
        self._page = new_page
        return f"Включаю: {name}"

    def status(self) -> str:
        page = self._get_page()
        if page:
            try:
                playing, meta = self._is_playing(page)
                if meta and (meta.get("title") or meta.get("artist")):
                    t, a = meta.get("title", ""), meta.get("artist", "")
                    suffix = "" if playing else " (на паузе)"
                    return f"Сейчас играет: {t} — {a}".strip(" —:") + suffix
            except Exception:
                pass
        np = now_playing()
        return f"Сейчас играет: {np}" if np else "Ничего не играет или не удалось прочитать трек"

    # --- Shuffle & Repeat ---
    def _find_shuffle_button(self, page):
        try:
            loc = page.locator('button[data-testactive]').filter(has_text="Слушать вперемешку")
            for i in range(loc.count()):
                if loc.nth(i).is_visible():
                    return loc.nth(i)
        except Exception:
            pass
        return None

    def _get_shuffle_state(self, loc) -> str | None:
        try:
            val = loc.get_attribute("data-testactive")
            if val is None: return None
            v = val.strip().lower()
            return "on" if v == "true" else ("off" if v == "false" else None)
        except Exception:
            return None

    def _shuffle_click(self, loc) -> bool:
        try:
            loc.evaluate("""b => {
                const opts = {bubbles: true, cancelable: true, view: window};
                b.dispatchEvent(new PointerEvent('pointerdown', opts));
                b.dispatchEvent(new MouseEvent('click', opts));
            }""")
            return True
        except Exception:
            return False

    def shuffle_on(self) -> str:
        page = self._get_page()
        if not page: return "Нет соединения с Chrome"
        loc = self._find_shuffle_button(page)
        if not loc: return "Кнопка шафла не найдена"

        cur = self._get_shuffle_state(loc)
        if cur == "off":
            if self._shuffle_click(loc): return "Шафл включён"
        elif cur == "on":
            if self._shuffle_click(loc):
                page.wait_for_timeout(400)
                if self._shuffle_click(loc): return "Шафл пересоздан"
        return "Не удалось изменить состояние шафла"

    def shuffle_off(self) -> str:
        page = self._get_page()
        if not page: return "Нет соединения с Chrome"
        loc = self._find_shuffle_button(page)
        if not loc: return "Кнопка шафла не найдена"

        cur = self._get_shuffle_state(loc)
        if cur == "on" and self._shuffle_click(loc):
            return "Шафл выключен"
        return "Шафл уже выключен" if cur == "off" else "Не удалось изменить состояние шафла"

    def _find_repeat_button(self, page):
        try:
            loc = page.locator('button[data-teststate]')
            for i in range(loc.count()):
                if loc.nth(i).is_visible():
                    return loc.nth(i)
        except Exception:
            pass
        return None

    def _get_repeat_state(self, loc) -> str:
        try:
            val = loc.get_attribute("data-teststate")
            if val is None or val.strip().lower() in ("", "none", "off"): return "off"
            v = val.strip().lower()
            return "queue" if v == "queue" else ("track" if v == "audio" else "off")
        except Exception:
            return "off"

    def repeat(self, target: str) -> str:
        page = self._get_page()
        if not page: return "Нет соединения с Chrome"
        loc = self._find_repeat_button(page)
        if not loc: return "Кнопка повтора не найдена"

        cur = self._get_repeat_state(loc)
        if cur == target:
            return f"Повтор уже: {self._repeat_label(target)}"

        for _ in range(4):
            try:
                loc.click(timeout=3000)
                page.wait_for_timeout(300)
                cur = self._get_repeat_state(loc)
                if cur == target:
                    return f"Повтор: {self._repeat_label(target)}"
            except Exception:
                break
        return f"Не удалось переключить повтор в '{target}' (сейчас: {cur})"

    def _repeat_label(self, s: str) -> str:
        return {"off": "выключен", "queue": "очередь", "track": "трек"}.get(s, s)
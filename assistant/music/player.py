import re
import time
import keyboard
from playwright.sync_api import sync_playwright
from .constants import DEFAULT_PLAY_SELECTORS, DEFAULT_TITLE_SELECTORS
from .utils import port_open, dismiss_dialogs, now_playing
from .chrome import ensure_chrome
from .parser import normalize, match_score  # парсерная нормализация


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

    def _player_root(self, page):
        for sel in (
                '[role="button"][aria-label="Аудиоплеер"]',
                '[aria-label="Аудиоплеер"]',
                'div[class*="AudioPlayer"]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count():
                    return loc
            except Exception:
                pass
        return None

    def _ensure_player_page(self):
        """Возвращает вкладку, где реально есть плеер."""
        page = self._get_page(create=False)
        if page and self._player_root(page):
            return page

        # Ищем среди всех VK-вкладок
        if self._browser:
            for p in self._browser.contexts[0].pages:
                try:
                    if self.VK_URL.search(p.url) and self._player_root(p):
                        self._page = p
                        print(f"[debug] переключился на вкладку с плеером: {p.url}")
                        return p
                except Exception:
                    pass

        # Нет плеера нигде — открываем music
        page = self._get_page(create=True)
        if page:
            try:
                page.goto(self.cfg.get("vk_url", "https://vk.com/music"),
                          wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
            except Exception:
                pass
        return page

    # --- State Checks ---
    def _is_playing(self, page):
        try:
            playing = page.evaluate(r"""() => {
                const aria = '[aria-label="Пауза"], [aria-label="Приостановить"], ' +
                             '[aria-label*="Пауза"], [aria-label*="Приостановить"]';
                if (document.querySelector(aria)) return true;
                return Array.from(document.querySelectorAll('button, [role="button"]'))
                    .some(b => {
                        const t = (b.textContent || '').trim();
                        return t === 'Пауза' || t === 'Приостановить';
                    });
            }""")
            if playing:
                return True, None
            # фолбэк — MediaSession
            ms = page.evaluate("""() => {
                const s = navigator.mediaSession;
                return s ? s.playbackState : null;
            }""")
            return (ms == "playing"), None
        except Exception:
            return False, None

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

    def _wait_not_playing(self, page, timeout_s=2.0):
        """Ждём, пока DOM перестанет показывать кнопку 'Пауза'/'Приостановить'."""
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if not self._is_playing(page)[0]:
                return True
            page.wait_for_timeout(250)
        return False

    def pause(self) -> str:
        page = self._ensure_player_page()
        if page:
            playing, _ = self._is_playing(page)
            if not playing:
                return "Уже на паузе"

            for sel in (
                    '[aria-label="Пауза"]',
                    '[aria-label="Приостановить"]',
                    '[aria-label*="Пауза"]',
                    '[aria-label*="Приостановить"]',
                    'button:has-text("Пауза")',
                    '[role="button"]:has-text("Пауза")',
                    'button:has-text("Приостановить")',
            ):
                try:
                    loc = page.locator(sel).first
                    if loc.count() and loc.is_visible():
                        loc.evaluate("b => b.click()")
                        page.wait_for_timeout(400)
                        if not self._is_playing(page)[0]:
                            print(f"[debug] pause: clicked {sel}")
                            return "Пауза"
                except Exception as e:
                    print(f"[debug] pause {sel}: {e}")

        self._send_key("play/pause media")
        return "Пауза (media key)"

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
        """Ищем именно слайдер громкости, а не перемотки.

        У громкости уникальный класс vkit-tDzabr и aria-valuenow 0..100 (целое).
        У перемотки aria-valuenow — дробное (секунды/проценты).
        """
        candidates = (
            '[role="slider"].vkit-tDzabr',
            '[role="slider"][class*="tDzabr"]',
            '[role="slider"][aria-valuemax="1"]',  # фолбэк — фильтруем по значению
        )
        for sel in candidates:
            try:
                locs = page.locator(sel)
                n = locs.count()
            except Exception:
                continue
            for i in range(n):
                el = locs.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    val = el.get_attribute("aria-valuenow")
                    if val is None:
                        continue
                    f = float(val)
                    # отсекаем прогресс-слайдеры: значение должно быть 0..100 и целым
                    if 0 <= f <= 100 and abs(f - round(f)) < 0.01:
                        return el
                except Exception:
                    continue
        return None

    def _open_volume_popover(self, page) -> bool:
        for sel in (
                '[aria-label*="Выключить звук"]',
                '[aria-label*="Включить звук"]',
                '[aria-label*="Звук"]',
                'button[aria-label*="звук"]',
                '[role="button"][aria-label*="звук"]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    loc.hover()
                    page.wait_for_timeout(600)
                    if self._find_volume_slider(page) is not None:
                        return True
                    page.wait_for_timeout(400)
                    if self._find_volume_slider(page) is not None:
                        return True
            except Exception:
                pass
        return False

    def _get_vk_volume(self, page):
        sl = self._find_volume_slider(page)
        if sl is None:
            self._open_volume_popover(page)
            sl = self._find_volume_slider(page)
        if sl is None:
            return None
        try:
            val = sl.get_attribute("aria-valuenow")
            return int(round(float(val))) if val is not None else None
        except Exception:
            return None

    def _set_vk_volume(self, page, target: int) -> bool:
        slider = self._find_volume_slider(page)
        if slider is None:
            self._open_volume_popover(page)
            slider = self._find_volume_slider(page)
        if slider is None:
            print("[debug] volume: слайдер громкости не найден")
            return False

        try:
            box = slider.bounding_box()
            if not box or box["width"] <= 0:
                print("[debug] volume: bounding_box пустой")
                return False

            cur = self._get_vk_volume(page)
            if cur is None:
                cur = 0
            fraction = max(0.0, min(1.0, target / 100.0))
            target_x = box["x"] + box["width"] * fraction
            target_y = box["y"] + box["height"] / 2

            # 1) Клик мышью в точку
            page.mouse.click(target_x, target_y)
            page.wait_for_timeout(250)
            new_val = self._get_vk_volume(page)
            if new_val is not None and abs(new_val - target) <= 5:
                print(f"[debug] volume: {cur} → {new_val} (mouse click)")
                return True

            # 2) Drag от текущей позиции к целевой
            cur_frac = max(0.0, min(1.0, cur / 100.0))
            start_x = box["x"] + box["width"] * cur_frac
            page.mouse.move(start_x, target_y)
            page.mouse.down()
            page.mouse.move(target_x, target_y, steps=8)
            page.mouse.up()
            page.wait_for_timeout(250)
            new_val = self._get_vk_volume(page)
            if new_val is not None and abs(new_val - target) <= 5:
                print(f"[debug] volume: {cur} → {new_val} (drag)")
                return True

            # 3) JS-dispatch pointer events прямо на слайдере
            try:
                slider.evaluate(r"""(el, targetFrac) => {
                    const r = el.getBoundingClientRect();
                    const x = r.left + r.width * targetFrac;
                    const y = r.top + r.height / 2;
                    const opts = {bubbles: true, cancelable: true, view: window,
                                  clientX: x, clientY: y, button: 0};
                    el.dispatchEvent(new PointerEvent('pointerdown', opts));
                    el.dispatchEvent(new MouseEvent('mousedown', opts));
                    el.dispatchEvent(new PointerEvent('pointermove', opts));
                    el.dispatchEvent(new MouseEvent('mousemove', opts));
                    el.dispatchEvent(new PointerEvent('pointerup', opts));
                    el.dispatchEvent(new MouseEvent('mouseup', opts));
                    el.dispatchEvent(new MouseEvent('click', opts));
                }""", fraction)
                page.wait_for_timeout(250)
                new_val = self._get_vk_volume(page)
                if new_val is not None and abs(new_val - target) <= 5:
                    print(f"[debug] volume: {cur} → {new_val} (pointer events)")
                    return True
            except Exception as e:
                print(f"[debug] volume pointer events err: {e}")

            final = self._get_vk_volume(page)
            print(f"[debug] volume: не сдвинулся (было {cur}, хотел {target}, "
                  f"стало {final})")
            return False
        except Exception as e:
            print(f"[debug] volume err: {e}")
            return False

    def louder(self, step: int = 3) -> str:
        delta = int(step or 3) * 5
        page = self._ensure_player_page()
        if page:
            cur = self._get_vk_volume(page)
            if cur is not None:
                target = min(100, cur + delta)
                if self._set_vk_volume(page, target):
                    return f"Громче ({target}%)"
        if self._set_system_volume(+delta):
            return f"Громче на {delta}% (система)"
        return "Не удалось увеличить громкость"

    def quieter(self, step: int = 3) -> str:
        delta = int(step or 3) * 5
        page = self._ensure_player_page()
        if page:
            cur = self._get_vk_volume(page)
            if cur is not None:
                target = max(0, cur - delta)
                if self._set_vk_volume(page, target):
                    return f"Тише ({target}%)"
        if self._set_system_volume(-delta):
            return f"Тише на {delta}% (система)"
        return "Не удалось уменьшить громкость"


    # ---------- очередь воспроизведения ----------

    def _queue_is_open(self, page):
        """True/False/None — состояние очереди (aria-expanded на кнопке плеера)."""
        try:
            btn = page.locator('[role="button"][aria-label="Аудиоплеер"]').first
            if not btn.count():
                return None
            val = btn.get_attribute("aria-expanded")
            if val is None:
                return False  # атрибут отсутствует = очередь закрыта
            return val.strip().lower() == "true"
        except Exception:
            return None

    def _queue_toggle_button(self, page):
        try:
            locs = page.locator('[role="button"][aria-label="Аудиоплеер"]')
            n = locs.count()
            for i in range(n):
                el = locs.nth(i)
                try:
                    if el.is_visible():
                        return el
                except Exception:
                    continue
            if n > 0:
                return locs.first
            return None
        except Exception as e:
            print(f"[debug] toggle_btn err: {e}")
            return None

    def queue_toggle(self):
        """Toggle очереди: открыть/закрыть."""
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        btn = self._queue_toggle_button(page)
        if btn is None or not btn.count():
            return "Кнопка плеера не найдена"
        try:
            btn.evaluate("b => b.click()")  # JS-клик — обходит оверлеи
        except Exception as e:
            return f"Ошибка клика по плееру: {e}"
        page.wait_for_timeout(400)
        state = self._queue_is_open(page)
        if state is None:
            return "Не удалось определить состояние очереди"
        return "Очередь открыта" if state else "Очередь закрыта"

    def queue_open(self):
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        if self._queue_ensure_ready(page):
            return "Очередь открыта"
        return "Не удалось открыть очередь"

    def queue_close(self):
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        state = self._queue_is_open(page)
        if state is False:
            return "Очередь уже закрыта"
        btn = self._queue_toggle_button(page)
        if btn is None or not btn.count():
            return "Кнопка плеера не найдена"
        btn.evaluate("b => b.click()")
        page.wait_for_timeout(500)
        if self._queue_is_open(page) is False:
            return "Очередь закрыта"
        return "Не удалось закрыть очередь"

    def _queue_popup(self, page):
        """Попап очереди — [role='dialog'] с [data-audio-id] внутри."""
        for sel in (
                '[role="dialog"]:has([data-audio-id])',
                '[class*="popout" i]:has([data-audio-id])',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                pass
        return None

    def _queue_collect_visible(self, page):
        """Треки очереди в текущем вьюпорте (внутри попапа)."""
        popup = self._queue_popup(page)
        if popup is None:
            return []
        try:
            return popup.evaluate(r"""(root) => {
                const tracks = Array.from(root.querySelectorAll('[data-audio-id]'));
                return tracks.map(el => {
                    const link = el.querySelector('a[href*="/audio-"]');
                    const title = link ? (link.textContent || '').trim() : '';
                    const artistLink = el.querySelector(
                        'a[href*="/artist/"], a[href*="performer"]'
                    );
                    const artist = artistLink
                        ? (artistLink.textContent || '').trim() : '';
                    const playBtn = el.querySelector(
                        '[aria-label="Начать прослушивание"]'
                    );
                    const pauseBtn = el.querySelector(
                        '[aria-label="Поставить на паузу"]'
                    );
                    return {
                        audioId: el.getAttribute('data-audio-id') || '',
                        title, artist,
                        isCurrent: !!pauseBtn,
                        hasPlay: !!playBtn
                    };
                });
            }""") or []
        except Exception as e:
            print(f"[debug] collect err: {e}")
            return []

    def _queue_scroll_down(self, page):
        popup = self._queue_popup(page)
        if popup is None:
            return False
        try:
            res = popup.evaluate(r"""(root) => {
                const tracks = Array.from(root.querySelectorAll('[data-audio-id]'));
                if (!tracks.length) return false;
                const last = tracks[tracks.length - 1];
                const before = last.getBoundingClientRect().top;
                last.scrollIntoView({block: 'end', behavior: 'instant'});
                const after = last.getBoundingClientRect().top;
                return Math.abs(after - before) > 5;
            }""")
            return bool(res)
        except Exception as e:
            print(f"[debug] scroll err: {e}")
            return False

    def _queue_scroll_to_top(self, page):
        popup = self._queue_popup(page)
        if popup is None:
            return
        try:
            popup.evaluate(r"""(root) => {
                const tracks = Array.from(root.querySelectorAll('[data-audio-id]'));
                if (tracks.length) {
                    tracks[0].scrollIntoView({block: 'start', behavior: 'instant'});
                }
            }""")
        except Exception as e:
            print(f"[debug] scroll_top err: {e}")

    def _queue_ensure_ready(self, page, timeout_s=12):
        if self._queue_popup(page) is not None:
            print("[debug] ensure_ready: popup ready")
            return True

        page.wait_for_timeout(400)
        if self._queue_popup(page) is not None:
            print("[debug] ensure_ready: popup ready after 400ms")
            return True

        state = self._queue_is_open(page)
        print(f"[debug] ensure_ready: state={state}, no popup")

        if state is True:
            print("[debug] ensure_ready: closed but no popup, reopening")
            self._queue_toggle_click(page)
            page.wait_for_timeout(600)

        print("[debug] ensure_ready: clicking toggle")
        self._queue_toggle_click(page)

        start = time.time()
        while time.time() - start < timeout_s:
            page.wait_for_timeout(500)
            if self._queue_popup(page) is not None:
                elapsed = int((time.time() - start) * 1000)
                print(f"[debug] ensure_ready: popup after {elapsed}ms")
                return True

        print(f"[debug] ensure_ready: timeout {timeout_s}s, no popup")
        return False

    def _queue_toggle_click(self, page):
        """Клик по кнопке плеера через dispatchEvent — обходит overlay и pointerdown."""
        btn = self._queue_toggle_button(page)
        if btn is None or not btn.count():
            print("[debug] toggle_click: button not found")
            return False

        try:
            # 1. Hover — некоторые попапы VK открываются на hover
            try:
                btn.hover(timeout=500)
                page.wait_for_timeout(200)
            except Exception:
                pass

            # 2. dispatchEvent — VK UI слушает pointer events
            btn.evaluate(r"""b => {
                const opts = {bubbles: true, cancelable: true, view: window, button: 0};
                b.dispatchEvent(new PointerEvent('pointerdown', opts));
                b.dispatchEvent(new MouseEvent('mousedown', opts));
                b.dispatchEvent(new PointerEvent('pointerup', opts));
                b.dispatchEvent(new MouseEvent('mouseup', opts));
                b.dispatchEvent(new MouseEvent('click', opts));
            }""")
            page.wait_for_timeout(400)

            new_state = self._queue_is_open(page)
            print(f"[debug] toggle_click: dispatchEvent → state={new_state}")
            return True
        except Exception as e:
            print(f"[debug] toggle_click err: {e}")
            return False

    def _queue_tracks(self, page):
        try:
            page.wait_for_selector('[role="dialog"] [data-audio-id]', timeout=2000)
        except Exception:
            pass

        self._queue_scroll_to_top(page)
        page.wait_for_timeout(400)

        seen = []
        seen_ids = set()
        stall = 0
        for _ in range(80):
            batch = self._queue_collect_visible(page)
            new_count = 0
            for t in batch:
                aid = t.get('audioId')
                if aid and aid not in seen_ids:
                    seen_ids.add(aid)
                    seen.append(t)
                    new_count += 1
            if new_count > 0:
                stall = 0
            else:
                stall += 1
            if not self._queue_scroll_down(page):
                break
            page.wait_for_timeout(700)
            if stall >= 2:
                break

        tracks = [
            {"index": i, "title": t["title"], "artist": t["artist"],
             "audioId": t.get("audioId", "")}
            for i, t in enumerate(seen)
        ]
        print(f"[debug] queue_tracks: found {len(tracks)} tracks")
        return tracks

    def _find_best_track(self, tracks, query):
        """Возвращает лучший трек по всему списку (не первого попавшегося)."""
        try:
            from assistant.matcher import match_score
        except ImportError:
            n = query.strip().lower()
            for t in tracks:
                if n in t['title'].lower() or n in t['artist'].lower():
                    return t
            return None

        best = None
        best_score = 0.0
        for t in tracks:
            for cand in (t['title'], t['artist'],
                         f"{t['title']} {t['artist']}".strip()):
                if not cand:
                    continue
                s = match_score(query, cand)
                if s > best_score:
                    best_score = s
                    best = t
        title = best['title'] if best else None
        print(f"[debug] queue match '{query}': best={title!r} score={best_score:.2f}")
        if best_score >= 0.55:
            return best
        return None

    def _current_track(self, page):
        """Текущий трек из navigator.mediaSession (быстрее чем SMTC)."""
        try:
            return page.evaluate(r"""() => {
                const m = navigator.mediaSession && navigator.mediaSession.metadata;
                if (!m) return null;
                const t = (m.title || '').trim();
                const a = (m.artist || '').trim();
                if (!t && !a) return null;
                return {title: t, artist: a};
            }""")
        except Exception:
            return None

    def _extract_track_number(self, text):
        """'3', 'третий', '3 трек', 'третий трек' → int. Иначе None."""
        s = str(text).strip()
        if s.isdigit():
            return int(s)
        try:

            norm = normalize(s)  # 'третий трек' → '3 трек'
            m = re.match(r"^(\d+)(?:\s|$)", norm)
            if m:
                return int(m.group(1))
        except Exception as e:
            print(f"[debug] extract number err: {e}")
        return None

    def _queue_click_play(self, page, audio_id):
        popup = self._queue_popup(page)
        if popup is None:
            return False
        try:
            row = popup.locator(f'[data-audio-id="{audio_id}"]').first
            if not row.count():
                print(f"[debug] queue_click_play: no row {audio_id}")
                return False
            play_btn = row.locator('[aria-label="Начать прослушивание"]').first
            if not play_btn.count():
                if row.locator('[aria-label="Поставить на паузу"]').count():
                    print("[debug] queue_click_play: already playing")
                    return True
                print(f"[debug] queue_click_play: no play btn for {audio_id}")
                return False
            play_btn.scroll_into_view_if_needed()
            page.wait_for_timeout(200)
            box = play_btn.bounding_box()
            if not box or box["width"] == 0:
                print("[debug] queue_click_play: play btn not visible")
                return False
            page.mouse.click(box["x"] + box["width"] / 2,
                             box["y"] + box["height"] / 2)
            print(f"[debug] queue_click_play: mouse click at "
                  f"({box['x']:.0f}, {box['y']:.0f})")
            return True
        except Exception as e:
            print(f"[debug] queue_click_play err: {e}")
            return False

    def _queue_play_by_index(self, page, audio_id, expected_title=None):
        before_ms = self._current_track(page)
        before_np = now_playing() or ""
        before_playing, _ = self._is_playing(page)
        print(f"[debug] queue_play_by_index({audio_id}): "
              f"before_ms={before_ms} before_np={before_np!r}")

        if not self._queue_click_play(page, audio_id):
            return False

        # Поллим до 8с — VK медленно грузит
        deadline = time.time() + 8
        while time.time() < deadline:
            page.wait_for_timeout(500)

            ms = self._current_track(page)
            if ms and ms != before_ms:
                print(f"[debug] after click: ms={ms}")
                return True

            np = now_playing() or ""
            if np and np != before_np:
                print(f"[debug] after click: np={np!r}")
                return True

            # Если ожидаемое название уже есть в MS — тоже успех
            if expected_title and ms:
                hay = f"{ms.get('title', '')} {ms.get('artist', '')}".lower()
                if expected_title.lower() in hay:
                    print(f"[debug] after click: ms matches expected")
                    return True

        after_ms = self._current_track(page)
        after_playing, _ = self._is_playing(page)
        print(f"[debug] timeout 8s: ms={after_ms}, playing={after_playing}")
        if after_playing and not before_playing:
            return True
        return False

    def queue_play(self, name_or_index):
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        if not self._queue_ensure_ready(page):
            return "Очередь не загрузилась"

        tracks = self._queue_tracks(page)
        if not tracks:
            return "Очередь пуста"

        n = self._extract_track_number(name_or_index)
        if n is not None:
            if n < 1 or n > len(tracks):
                return f"Трек №{n} не найден (в очереди {len(tracks)})"
            target = tracks[n - 1]
        else:
            target = self._find_best_track(tracks, name_or_index)
            if not target:
                return f"Трек '{name_or_index}' не найден в очереди"

        title = target['title'] or f"№{target['index'] + 1}"
        audio_id = target.get('audioId')
        if not audio_id:
            return f"Не удалось получить audio_id для '{title}'"

        # Прокрутить к треку и кликнуть
        self._queue_scroll_to_top(page)
        page.wait_for_timeout(300)

        for _ in range(80):
            batch = self._queue_collect_visible(page)
            found = next(
                (t for t in batch if t.get('audioId') == audio_id), None
            )
            if found:
                print(f"[debug] queue_play: click '{title}' (id={audio_id})")
                if self._queue_play_by_index(page, audio_id, expected_title=title):
                    return f"Играю из очереди: {title}"
                return f"Кликнул, но трек не сменился ({title})"
            if not self._queue_scroll_down(page):
                break
            page.wait_for_timeout(600)

        return f"Не удалось найти '{title}' во вьюпорте"

    def queue_remove(self, name_or_index):
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        if not self._queue_ensure_ready(page):
            return "Очередь не загрузилась"

        tracks = self._queue_tracks(page)
        if not tracks:
            return "Очередь пуста"

        n = self._extract_track_number(name_or_index)
        if n is not None:
            if n < 1 or n > len(tracks):
                return f"Трек №{n} не найден (в очереди {len(tracks)})"
            target = tracks[n - 1]
        else:
            target = self._find_best_track(tracks, name_or_index)
            if not target:
                return f"Трек '{name_or_index}' не найден в очереди"

        title = target['title'] or f"№{target['index'] + 1}"
        audio_id = target.get('audioId')
        if not audio_id:
            return f"Не удалось получить audio_id"

        self._queue_scroll_to_top(page)
        page.wait_for_timeout(300)

        for _ in range(80):
            batch = self._queue_collect_visible(page)
            if any(t.get('audioId') == audio_id for t in batch):
                if self._queue_remove_by_id(page, audio_id):
                    return f"Удалён из очереди: {title}"
                return f"Не удалось удалить '{title}'"
            if not self._queue_scroll_down(page):
                break
            page.wait_for_timeout(600)

        return f"Не удалось найти '{title}' для удаления"

    def _queue_remove_by_id(self, page, audio_id):
        popup = self._queue_popup(page)
        if popup is None:
            return False
        try:
            row = popup.locator(f'[data-audio-id="{audio_id}"]').first
            if not row.count():
                return False
            row.scroll_into_view_if_needed()
            page.wait_for_timeout(200)
            row.hover()
            page.wait_for_timeout(350)
            del_btn = row.locator('button:has-text("Удалить из очереди")').first
            if not del_btn.count():
                row.hover()
                page.wait_for_timeout(500)
                del_btn = row.locator('button:has-text("Удалить из очереди")').first
            if not del_btn.count():
                print(f"[debug] queue_remove: no delete btn for {audio_id}")
                return False
            del_btn.evaluate("b => b.click()")
            page.wait_for_timeout(300)
            return True
        except Exception as e:
            print(f"[debug] queue_remove err: {e}")
            return False

    def queue_list(self):
        """Список треков в очереди (для команды 'что в очереди')."""
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        if self._queue_is_open(page) is not True:
            self.queue_open()
            page.wait_for_timeout(300)
        tracks = self._queue_tracks(page)
        if not tracks:
            return "Очередь пуста"
        lines = []
        for t in tracks[:15]:
            name = f"{t['title']} — {t['artist']}".strip(" —") or "?"
            lines.append(f"{t['index'] + 1}. {name}")
        tail = f"\n… и ещё {len(tracks) - 15}" if len(tracks) > 15 else ""
        return "Очередь:\n" + "\n".join(lines) + tail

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
        old_page = self._get_page(create=True)
        if not old_page:
            return "Нет соединения с Chrome"

        has_old = (self._browser is not None and self._page is not None
                   and not self._page.is_closed())

        ctx = self._browser.contexts[0]
        print(f"[debug] Создаю новую вкладку для {url}")
        new_page = ctx.new_page()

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
            return "Нет входа в VK"

        self._wait_hydrated(new_page)
        dismiss_dialogs(new_page)

        clicked = new_page.evaluate(r"""() => {
            const buttons = Array.from(document.querySelectorAll('button'));
            for (const b of buttons) {
                const cls = b.className || '';
                const text = (b.textContent || '').trim();
                if (cls.includes('vkit-5RxndQ')) continue;
                if (cls.includes('vkit-UiSpgz') && text === 'Слушать') continue;
                if (text === 'Слушать' && cls.includes('vkuiButton__host')) {
                    const icon = b.querySelector('svg');
                    const iconCls = icon ? (icon.getAttribute('class') || '') : '';
                    if (iconCls.includes('play')) { b.click(); return 'cta'; }
                }
            }
            for (const b of buttons) {
                const text = (b.textContent || '').trim();
                const cls = b.className || '';
                if (text === 'Воспроизвести' && cls.includes('vkuiButton__host')) {
                    b.click(); return 'cta_vospr';
                }
            }
            return 'not_found';
        }""")

        if clicked == 'not_found':
            new_page.close()
            return f"Не нашёл кнопку 'Слушать' для {name}"

        print(f"[debug] Клик по CTA ({clicked}), жду старт")

        # ВАЖНО: убедиться, что new_page реально заиграл
        playing = False
        for i in range(12):  # до 6с
            new_page.wait_for_timeout(500)
            if self._is_playing(new_page)[0]:
                playing = True
                print(f"[debug] new_page заиграл через {(i + 1) * 500}ms")
                break

        if not playing:
            print("[debug] new_page НЕ заиграл — закрываю, старая вкладка остаётся")
            try:
                new_page.close()
            except Exception:
                pass
            return f"Не заиграло: {name}"

        # Old page: mute (без broadcast), потом закрыть
        if has_old and not old_page.is_closed():
            try:
                old_page.evaluate(r"""() => {
                    document.querySelectorAll('audio').forEach(a => a.muted = true);
                }""")
                print("[debug] old_page приглушён (без pause-broadcast)")
            except Exception:
                pass
            try:
                old_page.close()
                print("[debug] old_page закрыт")
            except Exception:
                pass

        # Вернуть фокус на new_page — иначе VK может рендерить плеер лениво
        try:
            new_page.bring_to_front()
            print("[debug] new_page на переднем плане")
        except Exception:
            pass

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
        root = self._player_root(page)
        base = root if root else page
        for sel in (
                '[data-teststate]',
                '[role="button"][aria-label*="Повтор"]',
                'button[aria-label*="Повтор"]',
                'button:has(svg[class*="repeat"])',
                '[role="button"]:has(svg[class*="repeat"])',
                'button:has-text("Повторять")',
                '[role="button"]:has-text("Повторять")',
        ):
            try:
                loc = base.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                pass
        return None

    def _find_shuffle_button(self, page):
        root = self._player_root(page)
        base = root if root else page
        for sel in (
                '[data-testactive]:has(svg[class*="shuffle"])',
                '[role="button"]:has(svg[class*="shuffle"])',
                'button:has(svg[class*="shuffle"])',
                'button:has-text("Слушать вперемешку")',
                'button:has-text("Перемешать")',
        ):
            try:
                loc = base.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc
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

    # ---------- поиск ----------

    def _search_input(self, page):
        for sel in (
                'input[placeholder="Поиск музыки"]',
                'input[role="combobox"][type="search"]',
                'input[type="search"]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                pass
        return None

    def _search_submit_button(self, page):
        for sel in (
                'button.vkuiSearch__findButton',
                'button:has-text("Найти")',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                pass
        return None

    def _search_perform(self, page, query, wait_s=3.0):
        inp = self._search_input(page)
        if inp is None:
            return False, "Поле поиска не найдено"

        try:
            # 1. Если в поле уже что-то есть — чистим штатной кнопкой VK
            cur = ""
            try:
                cur = inp.input_value()
            except Exception:
                pass
            if cur:
                print(f"[debug] search: clear old {cur!r}")
                clear_btn = page.locator(
                    'button:has-text("Очистить поиск")'
                ).first
                if clear_btn.count() and clear_btn.is_visible():
                    clear_btn.click()
                    page.wait_for_timeout(200)
                else:
                    inp.click()
                    page.keyboard.press("Control+A")
                    page.keyboard.press("Delete")
                    page.wait_for_timeout(150)

            # 2. Фокус и ПОСИМВОЛЬНЫЙ ввод — VK слушает keydown/keyup
            inp.click()
            page.wait_for_timeout(150)
            page.keyboard.type(query, delay=80)
            page.wait_for_timeout(500)

            # 3. Логируем реальное значение через repr — тут видно невидимые символы
            actual = inp.input_value()
            print(f"[debug] search: input value={actual!r} "
                  f"(expected={query!r}, "
                  f"len_actual={len(actual)} len_expected={len(query)})")

            # 4. Закрываем suggestions, чтобы клик «Найти» не перехватился
            try:
                inp.press("Escape")
                page.wait_for_timeout(200)
            except Exception:
                pass

            # 5. Сабмит
            submit = self._search_submit_button(page)
            if submit is not None:
                submit.click()
            else:
                inp.press("Enter")
            print(f"[debug] search: submitted '{query}'")
        except Exception as e:
            return False, f"Ошибка ввода запроса: {e}"

        page.wait_for_timeout(int(wait_s * 1000))
        try:
            page.wait_for_function(
                """() => {
                    const sections = document.querySelectorAll('section');
                    for (const s of sections) {
                        if (s.querySelectorAll('[data-audio-id]').length > 0) return true;
                    }
                    return false;
                }""",
                timeout=8000
            )
        except Exception:
            pass
        return True, "ok"

    def _search_sections(self, page):
        """Секции с треками: [{title, tracks: [{audioId, title, artist}]}]."""
        try:
            return page.evaluate(r"""() => {
                const out = [];
                for (const s of document.querySelectorAll('section')) {
                    const heading = s.querySelector('[role="heading"]');
                    let title = '';
                    if (heading) {
                        const t = heading.querySelector('[title]');
                        title = (t ? t.getAttribute('title') : heading.textContent || '')
                            .trim().slice(0, 80);
                    }
                    const tracks = Array.from(s.querySelectorAll('[data-audio-id]'));
                    if (!tracks.length) continue;
                    out.push({
                        title,
                        tracks: tracks.map(el => {
                            const link = el.querySelector('a[href*="/audio-"]');
                            const t = link ? (link.textContent || '').trim() : '';
                            const aLink = el.querySelector(
                                'a[href*="/artist/"], a[href*="performer"]'
                            );
                            const a = aLink ? (aLink.textContent || '').trim() : '';
                            return {
                                audioId: el.getAttribute('data-audio-id') || '',
                                title: t, artist: a
                            };
                        })
                    });
                }
                return out;
            }""") or []
        except Exception as e:
            print(f"[debug] search_sections err: {e}")
            return []

    def _search_ordered_tracks(self, sections):
        """Приоритет: сначала 'Мои', потом всё остальное."""
        user_tracks, other_tracks = [], []
        for s in sections:
            title = (s.get("title") or "").lower()
            tracks = s.get("tracks") or []
            if not tracks:
                continue
            is_user = any(k in title for k in (
                "мои треки", "моя музыка", "моих", "мои треки", "мои"
            ))
            if is_user:
                user_tracks.extend(tracks)
            else:
                other_tracks.extend(tracks)
        return user_tracks + other_tracks

    def _play_track_from_search(self, page, track):
        """Play-клик у трека из поиска (вне очереди)."""
        audio_id = track.get("audioId")
        if not audio_id:
            return False
        try:
            row = page.locator(f'[data-audio-id="{audio_id}"]').first
            if not row.count():
                return False
            play_btn = row.locator('[aria-label="Начать прослушивание"]').first
            if not play_btn.count():
                return False
            play_btn.scroll_into_view_if_needed()
            page.wait_for_timeout(200)
            box = play_btn.bounding_box()
            if not box or box["width"] == 0:
                return False
            page.mouse.click(box["x"] + box["width"] / 2,
                             box["y"] + box["height"] / 2)
            return True
        except Exception as e:
            print(f"[debug] play_track_from_search err: {e}")
            return False

    def _is_track_menu_text(self, text: str) -> bool:
        t = (text or "").lower()
        return ("воспроизвести следующ" in t
                or ("поделиться" in t and "не нравится" in t))

    def _open_track_menu(self, page, audio_id):
        try:
            # На всякий случай закрываем ранее открытые попапы
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(150)
            except Exception:
                pass

            row = page.locator(f'[data-audio-id="{audio_id}"]').first
            if not row.count():
                return False
            row.scroll_into_view_if_needed()
            page.wait_for_timeout(200)
            row.hover()
            page.wait_for_timeout(300)
            menu_btn = row.locator('button:has-text("Открыть меню")').first
            if not menu_btn.count():
                menu_btn = row.locator('button:has(svg[class*="more"])').first
            if not menu_btn.count():
                print("[debug] open_menu: кнопка меню не найдена")
                return False

            menu_btn.evaluate("b => b.click()")

            # Поллим: появился ли dialog с признаками меню трека
            for _ in range(20):  # до 3с
                page.wait_for_timeout(150)
                found_text = page.evaluate(r"""() => {
                    for (const d of document.querySelectorAll('[role="dialog"]')) {
                        const t = (d.textContent || '').toLowerCase();
                        if (t.includes('воспроизвести следующ') ||
                            (t.includes('поделиться') && t.includes('не нравится'))) {
                            return (d.textContent || '')
                                .replace(/\u00a0/g, ' ').trim().slice(0, 120);
                        }
                    }
                    return null;
                }""")
                if found_text:
                    print(f"[debug] open_menu: track menu found, text={found_text!r}")
                    return True

            # Диагностика при неудаче — покажет ВСЕ dialogs, что есть в DOM
            try:
                dialogs = page.evaluate(r"""() => {
                    return Array.from(document.querySelectorAll('[role="dialog"]'))
                        .map(d => ({
                            text: (d.textContent || '')
                                .replace(/\u00a0/g, ' ').trim().slice(0, 100),
                            children: d.querySelectorAll('*').length
                        }));
                }""")
                print(f"[debug] open_menu: track menu not found за 3с. "
                      f"Dialogs: {dialogs}")
            except Exception as e:
                print(f"[debug] open_menu diag err: {e}")
            return False
        except Exception as e:
            print(f"[debug] open_menu err: {e}")
            return False

    def _click_menu_item(self, page, label):
        """Клик по пункту меню трека — ищем самый точный элемент."""
        try:
            target = label.strip().lower()

            res = page.evaluate(r"""(target) => {
                // 1. Находим меню трека среди всех dialog
                let dlg = null;
                for (const d of document.querySelectorAll('[role="dialog"]')) {
                    const t = (d.textContent || '').toLowerCase();
                    if (t.includes('воспроизвести следующ') ||
                        (t.includes('поделиться') && t.includes('не нравится'))) {
                        dlg = d;
                        break;
                    }
                }
                if (!dlg) return {ok: false, reason: 'no_track_menu'};

                const els = Array.from(dlg.querySelectorAll('*'));
                const exact = [];       // textContent === target
                const startsWith = [];  // textContent начинается с target

                for (const el of els) {
                    const raw = (el.textContent || '').replace(/\u00a0/g, ' ').trim();
                    const t = raw.toLowerCase();
                    if (!t) continue;
                    if (t === target) {
                        exact.push(el);
                    } else if (t.startsWith(target) && raw.length <= target.length + 40) {
                        startsWith.push(el);
                    }
                }

                let match = null;

                // Приоритет 1: [role="menuitem"] с точным текстом
                const menuitems = exact.filter(el => el.getAttribute('role') === 'menuitem');
                if (menuitems.length) match = menuitems[0];

                // Приоритет 2: <button> с точным текстом
                if (!match) {
                    const buttons = exact.filter(el => el.tagName === 'BUTTON');
                    if (buttons.length) match = buttons[0];
                }

                // Приоритет 3: самый глубокий exact (меньше всего детей)
                if (!match && exact.length) {
                    match = exact.reduce((best, el) =>
                        el.querySelectorAll('*').length < best.querySelectorAll('*').length
                            ? el : best
                    );
                }

                // Приоритет 4: самый короткий из startsWith
                if (!match && startsWith.length) {
                    startsWith.sort((a, b) =>
                        (a.textContent || '').length - (b.textContent || '').length
                    );
                    match = startsWith[0];
                }

                if (!match) {
                    const items = [];
                    for (const el of els) {
                        const raw = (el.textContent || '').replace(/\u00a0/g, ' ').trim();
                        if (!raw || raw.length > 50) continue;
                        const childSame = Array.from(el.children).some(
                            c => ((c.textContent || '').replace(/\u00a0/g, ' ').trim().toLowerCase())
                                 === raw.toLowerCase()
                        );
                        if (childSame) continue;
                        items.push(raw);
                    }
                    return {ok: false, reason: 'no_match', menu: items.slice(0, 30)};
                }

                // Один клик — без дублирующих pointer events
                match.click();

                return {
                    ok: true,
                    text: (match.textContent || '').replace(/\u00a0/g, ' ').trim().slice(0, 60),
                    tag: match.tagName,
                    role: match.getAttribute('role') || '',
                    children: match.querySelectorAll('*').length
                };
            }""", target)

            if res and res.get("ok"):
                print(f"[debug] click_menu_item: click '{res.get('text')}' "
                      f"(<{res.get('tag')} role={res.get('role')!r} children={res.get('children')}>)")
                return True
            if res and res.get("reason") == "no_match":
                print(f"[debug] click_menu_item: нет '{target}'. "
                      f"В меню: {res.get('menu')}")
            else:
                print(f"[debug] click_menu_item: {res}")
            return False
        except Exception as e:
            print(f"[debug] click_menu_item err: {e}")
            return False

    def search_play_first(self, query):
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        ok, msg = self._search_perform(page, query)
        if not ok:
            return msg

        sections = self._search_sections(page)
        tracks = self._search_ordered_tracks(sections)
        if not tracks:
            return f"Поиск не дал результатов: '{query}'"

        first = tracks[0]
        title = first.get("title") or "?"
        print(f"[debug] search_play_first: '{query}' → '{title}'")

        before_ms = self._current_track(page)
        if not self._play_track_from_search(page, first):
            return f"Не удалось кликнуть play для '{title}'"

        deadline = time.time() + 8
        while time.time() < deadline:
            page.wait_for_timeout(500)
            ms = self._current_track(page)
            if ms and ms != before_ms:
                return f"Играю: {ms.get('title')} — {ms.get('artist')}"
        return f"Кликнул, но не сменилось ({title})"

    def search_play_next(self, query):
        page = self._get_page()
        if not page:
            return "Нет соединения с Chrome"
        ok, msg = self._search_perform(page, query)
        if not ok:
            return msg

        sections = self._search_sections(page)
        tracks = self._search_ordered_tracks(sections)
        if not tracks:
            return f"Поиск не дал результатов: '{query}'"

        first = tracks[0]
        title = first.get("title") or "?"
        audio_id = first.get("audioId")
        if not audio_id:
            return "Не удалось получить audio_id"

        if not self._open_track_menu(page, audio_id):
            return f"Не открылось меню для '{title}'"

        # В VK пункт называется «Воспроизвести следующей» (аудиозапись ж.р.)
        for label in (
                "воспроизвести следующей",
                "воспроизвести следующим",
                "следующей",
                "следующим треком",
                "добавить в очередь",
                "в очередь",
        ):
            if self._click_menu_item(page, label):
                return f"Добавлено следующим: {title}"

        return f"Не нашёл пункт для '{title}' (см. [debug] menu)"
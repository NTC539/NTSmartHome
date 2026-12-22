import json
import pathlib
import re
import socket
import subprocess
import threading
import time

import keyboard

PLAY_SELECTORS = [
    '[data-testid="MusicPlaylistPage"] button:has-text("Слушать")',
    '[data-testid="MusicPlaylistPage"] button[aria-label*="оспроизвед"]',
    '[data-testid="MusicPlaylistPage"] .vkit-mjbNYu button',
    '.audio_row__play_btn',
    'button:has-text("Слушать")',
    'button[aria-label*="оспроизвед"]',
    '[class*="audio_row"] button:first-of-type',
    '[class*="audio"] [class*="play"]',
]

TITLE_SELECTORS = [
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


def ensure_chrome(cfg):
    port = cfg.get("debug_port", 9222)
    if _port_open(port):
        return
    subprocess.Popen([
        cfg["chrome_path"],
        f"--user-data-dir={cfg['chrome_profile']}",
        f"--remote-debugging-port={port}",
        "--autoplay-policy=no-user-gesture-required",
        "--no-first-run", "https://vk.ru/music",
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
    VK_URL = re.compile(r"https?://(www\.)?vk\.(com|ru|me)/")

    def __init__(self, cfg):
        self.cfg = cfg
        self._pw = self._browser = self._page = None

    def _send_key(self, key, times=1):
        for _ in range(int(times)):
            keyboard.send(key)

    def _get_page(self, create=False):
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
        self._page = next((p for p in ctx.pages if self.VK_URL.search(p.url)), None)
        if self._page is None and create:
            self._page = ctx.new_page()
        return self._page

    def _wait_hydrated(self, page, timeout=25000):
        """Ждём, пока VK SPA отрендерит контент: скелетоны исчезают."""
        try:
            page.wait_for_function(
                """() => {
                    const skeletons = document.querySelectorAll('[data-vkit-skeleton]');
                    return skeletons.length === 0;
                }""",
                timeout=timeout
            )
            print("[debug] Скелетоны исчезли, контент загружен")
        except Exception as e:
            print(f"[debug] Таймаут ожидания скелетонов: {e}")
        # Дополнительная пауза для полной отрисовки
        page.wait_for_timeout(2000)

    def _audio_state(self, page):
        return page.evaluate("""() => {
            const a = Array.from(document.querySelectorAll('audio')).find(x => x.src) || null;
            return a ? {has: true, paused: a.paused} : {has: false};
        }""")

    def _click_play(self, page):
        for sel in PLAY_SELECTORS:
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    print(f"[debug] Нашёл кнопку: {sel}")
                    loc.click(timeout=3000)
                    for _ in range(10):
                        page.wait_for_timeout(500)
                        playing, meta = self._is_playing(page)
                        if playing:
                            name = f"{meta['title']} — {meta['artist']}".strip(" —") if meta else ""
                            print(f"[debug] Играет: {name or 'да'}")
                            return True, f"click:{sel}"
                    print("[debug] Кликнул, но плеер не подтверждает игру")
            except Exception as e:
                print(f"[debug] Ошибка с селектором {sel}: {e}")
                continue
        # JS-фолбэк
        try:
            if self._js_play(page):
                for _ in range(10):
                    page.wait_for_timeout(500)
                    playing, _ = self._is_playing(page)
                    if playing:
                        return True, "js"
        except Exception:
            pass
        return False, "ничего не найдено"


    # ---------- транспорт (медиаклавиши) ----------
    def pause(self):
        self._send_key("play/pause media"); return "Пауза"

    def next(self):
        self._send_key("next track");       return "Следующий трек"

    def prev(self):
        self._send_key("previous track");   return "Предыдущий трек"

    def louder(self, step=3):
        self._send_key("volume up", int(step or 3));   return "Громче"

    def quieter(self, step=3):
        self._send_key("volume down", int(step or 3)); return "Тише"

    def mute(self):
        self._send_key("volume mute"); return "Звук выключен"

    def unmute(self):
        self._send_key("volume mute"); return "Звук включен"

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
        print(f"[debug] Открываю {url}")
        page.goto(url, wait_until="domcontentloaded")

        if "login" in page.url or page.locator('input[type="password"]').count():
            return ("В этом профиле Chrome нет входа в VK — "
                    "залогиньтесь один раз в его окне")

        # Ждём гидратацию SPA
        self._wait_hydrated(page)

        dismiss_dialogs(page)
        ok, info = self._click_play(page)

        if ok:
            return f"Включаю: {name}"

        # Диагностическая информация
        try:
            debug_info = page.evaluate("""() => {
                const skeletons = document.querySelectorAll('[data-vkit-skeleton]').length;
                const audioRows = document.querySelectorAll('[class*="audio_row"]').length;
                const buttons = Array.from(document.querySelectorAll('button'))
                    .slice(0, 20)
                    .map(b => (b.textContent || '').trim().slice(0, 30));
                return {skeletons, audioRows, buttons};
            }""")
            print(f"[debug] Диагностика: {debug_info}")
            return (f"Не удалось запустить {name} ({info}). "
                    f"Скелетонов: {debug_info['skeletons']}, "
                    f"аудио-строк: {debug_info['audioRows']}. "
                    f"Кнопки: {', '.join(debug_info['buttons'][:5])}")
        except Exception:
            return f"Не удалось запустить {name} (попытка: {info})"

    def _is_playing(self, page):
        """Надёжный признак игры: Media Session (системный API) или кнопки паузы.
        Возвращает (играет: bool, meta: dict|None)."""
        try:
            # 1. Media Session — то же, что видит Windows; работает с любым плеером
            ms = page.evaluate("""() => {
                const m = navigator.mediaSession && navigator.mediaSession.metadata;
                if (!m) return null;
                return {title: m.title || '', artist: m.artist || '', album: m.album || ''};
            }""")
            if ms and (ms.get("title") or ms.get("artist")):
                return True, ms
            # 2. Фолбэк: кнопки паузы в DOM (видно по вашей диагностике)
            pause = page.evaluate("""() => {
                return Array.from(document.querySelectorAll('button')).some(b => {
                    const t = (b.textContent || '').trim();
                    const a = b.getAttribute('aria-label') || '';
                    return t === 'Пауза' || t === 'Приостановить' ||
                           a.includes('Пауза') || a.includes('Приостановить');
                });
            }""")
            return bool(pause), None
        except Exception:
            return False, None

    def status(self):
        # 1. Media Session из DOM — самый чистый источник
        page = self._get_page()
        if page:
            try:
                playing, meta = self._is_playing(page)
                if playing and meta:
                    t, a = meta.get("title", ""), meta.get("artist", "")
                    return f"Сейчас играет: {t} — {a}".strip(" —: ")
            except Exception:
                pass
        # 2. PowerShell SMTC — ловит треки и из других окон/плееров
        np = now_playing()
        if np:
            return f"Сейчас играет: {np}"
        return "Ничего не играет или не удалось прочитать трек"

        # Пробуем прочитать через JavaScript
        try:
            result = page.evaluate("""() => {
                // 1. Ищем текущий играющий трек
                const currentRow = document.querySelector('.audio_row.current, .audio_row.playing, [class*="audio_row"][class*="current"], [class*="audio_row"][class*="playing"]');
                if (currentRow) {
                    const titleEl = currentRow.querySelector('.audio_row__title, [class*="title"]');
                    const artistEl = currentRow.querySelector('.audio_row__artist, [class*="artist"]');
                    if (titleEl) {
                        const title = titleEl.textContent.trim();
                        const artist = artistEl ? artistEl.textContent.trim() : '';
                        return artist ? `${title} — ${artist}` : title;
                    }
                }

                // 2. Ищем в top player
                const topPlayer = document.querySelector('.top_audio_player_title, [class*="AudioPlayer"][class*="title"]');
                if (topPlayer) {
                    const text = topPlayer.textContent.trim();
                    if (text && text.length > 2) {
                        return text;
                    }
                }

                // 3. Ищем по aria-label кнопки паузы (значит что-то играет)
                const pauseBtn = Array.from(document.querySelectorAll('button')).find(
                    btn => {
                        const label = btn.getAttribute('aria-label') || '';
                        return label.includes('ауза') || label.includes('риостановить');
                    }
                );
                if (pauseBtn) {
                    return 'Что-то играет (название недоступно)';
                }

                return null;
            }""")
            if result:
                return f"Сейчас играет: {result}"
        except Exception:
            pass

        return "Ничего не играет или не удалось прочитать трек"


def start_watcher(cfg):
    def loop():
        from playwright.sync_api import sync_playwright
        while True:
            try:
                with sync_playwright() as pw:
                    b = pw.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{cfg.get('debug_port', 9222)}")
                    page = next((p for p in b.contexts[0].pages
                                 if "vk.ru/music" in p.url or "vk.com/music" in p.url), None)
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


def now_playing():
    """Получить информацию о текущем треке через PowerShell + Windows Media Session"""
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
    def play_playlist(name):
        name = name.strip()
        if name.startswith("http"):
            url = name
        else:
            url = playlists.get(name)
            if not url:
                return f"Плейлист '{name}' не найден в config.json"
        return player.play_playlist(url, name)

    def status():
        # Сначала пробуем системный метод (PowerShell + SMTC)
        np = now_playing()
        if np:
            return f"Сейчас играет: {np}"
        # Фолбэк на DOM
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
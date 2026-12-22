import pathlib
from .player import HybridPlayer
from .playlists import fetch_playlists, load_playlists_cache
from .constants import PLAYLISTS_CACHE
from .utils import now_playing
from .parser import find_best, exact_get
from typing import Optional

def register_music_actions(registry, player: HybridPlayer, playlists: dict):
    cache_path = pathlib.Path(PLAYLISTS_CACHE)

    def refresh_playlists() -> str:
        page = player._get_page(create=True)
        if not page:
            return "Не удалось открыть страницу VK"
        try:
            fetch_playlists(page, player.cfg)
            return "Список плейлистов обновлён"
        except Exception as e:
            return f"Ошибка обновления плейлистов: {e}"



    def resolve_playlist(name: str) -> tuple[Optional[str], Optional[str]]:
        """Возвращает (url, отображаемое_имя) или (None, None)."""
        name = name.strip()
        if not name:
            return None, None
        if name.startswith("http"):
            return name, name

        # 1. Точное совпадение в config.json
        url = exact_get(playlists, name)
        if url:
            return url, name

        cache = load_playlists_cache()

        # 2. Точное совпадение в кэше
        url = exact_get(cache, name)
        if url:
            return url, name

        # 3. Умный fuzzy-матч по кэшу
        matched, _ = find_best(name, cache.keys())
        if matched:
            return cache[matched], matched

        return None, None

    def play_playlist(name: str) -> str:
        url, matched = resolve_playlist(name)
        if not url:
            return (
                f"Плейлист '{name}' не найден ни в config.json, ни в кэше. "
                "Скажи 'обнови плейлисты'."
            )
        return player.play_playlist(url, matched or name)

    def status() -> str:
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
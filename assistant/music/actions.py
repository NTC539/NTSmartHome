import pathlib
from .player import HybridPlayer
from .playlists import fetch_playlists, load_playlists_cache
from .constants import PLAYLISTS_CACHE
from .utils import now_playing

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

    def play_playlist(name: str) -> str:
        name = name.strip()
        if name.startswith("http"):
            url = name
        else:
            url = playlists.get(name)
            if not url:
                cache = load_playlists_cache()
                url = cache.get(name)
            if not url:
                cache = load_playlists_cache()
                for k, v in cache.items():
                    if name.lower() in k.lower():
                        url = v
                        break
            if not url:
                return f"Плейлист '{name}' не найден ни в config.json, ни в кэше. Скажи 'обнови плейлисты'."
        return player.play_playlist(url, name)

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
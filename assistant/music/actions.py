import logging

from assistant.music.playlists import load_playlists_cache, fetch_playlists
from assistant.music.player import HybridPlayer
from assistant.music.parser import find_best, exact_get
from assistant.music.utils import now_playing

log = logging.getLogger(__name__)

def register_music_actions(registry, player: HybridPlayer, playlists: dict):
    def refresh_playlists() -> str:
        page = player._get_page(create=True)
        if not page:
            return "Не удалось открыть страницу VK"
        try:
            fetch_playlists(page, player.cfg)
            return "Список плейлистов обновлён"
        except Exception as e:
            return f"Ошибка обновления плейлистов: {e}"

    def resolve_playlist(name: str) -> tuple[str | None, str | None]:
        name = name.strip()
        if not name:
            return None, None
        if name.startswith("http"):
            return name, name

        cache = load_playlists_cache()
        pool = dict(cache)
        pool.update(playlists)          # config перекрывает кэш при коллизии

        url = exact_get(pool, name)
        if url:
            return url, name

        matched, score = find_best(name, pool.keys())
        if matched:
            log.debug("playlist fuzzy: %r -> %r (score=%.2f)", name, matched, score)
            return pool[matched], matched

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

    registry.register("music.play_playlist", lambda name="": play_playlist(name),
                      schema={"name": {"type": "str", "default": ""}})
    registry.register("music.pause", player.pause)
    registry.register("music.resume", player.resume)
    registry.register("music.next", player.next)
    registry.register("music.prev", player.prev)
    registry.register("music.louder", lambda step="3": player.louder(step),
                      schema={"step": {"type": "int", "default": 3}})
    registry.register("music.quieter", lambda step="3": player.quieter(step),
                      schema={"step": {"type": "int", "default": 3}})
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
    registry.register("music.queue_toggle", player.queue_toggle)
    registry.register("music.queue_open", player.queue_open)
    registry.register("music.queue_close", player.queue_close)
    registry.register("music.queue_play", lambda name="": player.queue_play(name),
                      schema={"name": {"type": "str", "default": ""}})
    registry.register("music.queue_remove", lambda name="": player.queue_remove(name),
                      schema={"name": {"type": "str", "default": ""}})
    registry.register("music.queue_list", player.queue_list)
    registry.register("music.search_play_first",
                      lambda query="": player.search_play_first(query),
                      schema={"query": {"type": "str", "default": ""}})
    registry.register("music.search_play_next",
                      lambda query="": player.search_play_next(query),
                      schema={"query": {"type": "str", "default": ""}})
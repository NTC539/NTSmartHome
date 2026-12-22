DEFAULT_PLAY_SELECTORS = [
    'button.vkuiButton__host:has-text("Слушать")',
    'button.vkuiButton__host:has(svg.vkuiIcon--play_24):has-text("Слушать")',
    'button:has(svg.vkuiIcon--play_24):has-text("Слушать")',
    'button:has-text("Слушать вперемешку")',
    'button.vkuiButton__host:has-text("Воспроизвести")',
]

DEFAULT_TITLE_SELECTORS = [
    '.top_audio_player_title',
    '.audio_row.current .audio_row__title',
    '.audio_row.playing .audio_row__title',
    '[class*="AudioPlayer"] [class*="title"]',
]

PLAYLISTS_CACHE = "playlists_cache.json"
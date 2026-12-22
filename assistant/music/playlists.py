import json
import pathlib
from .constants import PLAYLISTS_CACHE

def fetch_playlists(page, cfg: dict, cache_path: str = PLAYLISTS_CACHE) -> dict:
    base = cfg.get("vk_url", "https://vk.com/music").rstrip("/")
    domain = base.split("/music")[0] if "/music" in base else base
    url = f"{domain}/audios?section=all&block=my_playlists"

    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)

    prev_count = 0
    for _ in range(8):
        page.mouse.wheel(0, 2000)
        page.wait_for_timeout(800)
        cur = page.locator('[data-id]').count()
        if cur == prev_count:
            break
        prev_count = cur

    cards = page.evaluate(r"""() => {
        const result = [];
        const seen = new Set();
        document.querySelectorAll('[data-id]').forEach(el => {
            const id = el.getAttribute('data-id') || '';
            if (!/^\d+_\d+$/.test(id) || seen.has(id)) return;
            let title = '';
            const titleEl = el.querySelector('[class*="vkuiTypography__accent"]');
            if (titleEl) title = (titleEl.textContent || '').trim();
            if (!title) {
                const openBtn = el.querySelector('[role="button"][aria-label="Открыть"]');
                if (openBtn) title = (openBtn.textContent || '').trim();
            }
            if (title && title.length <= 200) {
                seen.add(id);
                result.push({id, title});
            }
        });
        return result;
    }""")

    if not cards:
        return {}

    playlists = {}
    for c in cards:
        playlists[c["title"]] = f"{domain}/music/playlist/{c['id']}"

    cache_file = pathlib.Path(cache_path)
    cache_file.write_text(json.dumps(playlists, ensure_ascii=False, indent=2), encoding="utf-8")
    return playlists

def load_playlists_cache(cache_path: str = PLAYLISTS_CACHE) -> dict:
    path = pathlib.Path(cache_path)
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}
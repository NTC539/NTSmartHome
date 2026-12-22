# main.py
import argparse, json, pathlib
from assistant.actions import ActionRegistry
from assistant.engine import CommandEngine
from assistant.music import (
    HybridPlayer, start_watcher, register_music_actions
)
from assistant.music.chrome import ensure_chrome
from assistant.ui import run_cli, run_gui

BASE = pathlib.Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["cli", "gui"], default="cli")
    args = ap.parse_args()
    cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8-sig"))

    # Поднимаем Chrome с отладочным портом, если ещё не запущен
    try:
        ensure_chrome(cfg)
        print(f"[main] Chrome готов (порт {cfg.get('debug_port', 9222)})")
    except Exception as e:
        print(f"[main] Не удалось запустить Chrome: {e}")
        # не выходим — остальное всё равно может работать (медиаклавиши и т.д.)

    player = HybridPlayer(cfg)
    if cfg.get("watcher", True):
        start_watcher(cfg)

    registry = ActionRegistry()
    register_music_actions(registry, player, cfg.get("playlists", {}))
    registry.register("say", lambda text="": text)

    engine = CommandEngine(registry)
    engine.load(BASE / "commands.json")

    (run_gui if args.source == "gui" else run_cli)(engine, cfg.get("buttons", []))


if __name__ == "__main__":
    main()
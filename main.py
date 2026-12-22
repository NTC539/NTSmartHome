import argparse
import json
import pathlib

from assistant.router import Router
from assistant.music import HybridPlayer, start_watcher, register_music
from assistant.ui import run_cli, run_gui

BASE = pathlib.Path(__file__).resolve().parent

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["cli", "gui"], default="cli")
    args = ap.parse_args()

    cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8-sig"))
    player = HybridPlayer(cfg)
    if cfg.get("watcher", True):
        # watcher стартует фоном; если Chrome нет — цикл просто тихо ждёт
        start_watcher(cfg)

    router = Router()
    register_music(router, player, cfg.get("playlists", {}))

    run = run_gui if args.source == "gui" else run_cli
    run(router, cfg.get("buttons", []))

if __name__ == "__main__":
    main()
import argparse
import json
import pathlib

from assistant.actions import ActionRegistry
from assistant.engine import CommandEngine

try:
    from assistant.light import LightManager, register_light_actions
except ImportError:
    from assistant.light.lights import LightManager, register_light_actions

try:
    from assistant.music import HybridPlayer, start_watcher, register_music_actions
except ImportError:
    from assistant.music import HybridPlayer, start_watcher, register_music_actions

from assistant.ui import run_cli, run_gui

BASE = pathlib.Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["cli", "gui", "web"], default="cli")
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()

    cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8-sig"))

    player = HybridPlayer(cfg)
    if cfg.get("watcher", True):
        start_watcher(cfg)

    registry = ActionRegistry()
    register_music_actions(registry, player, cfg.get("playlists", {}))
    registry.register("say", lambda text="": text)

    # ВАЖНО: именно экземпляр менеджера, а не модуль
    lights = LightManager(cfg.get("lights", {}), base=BASE)
    register_light_actions(registry, lights)

    engine = CommandEngine(registry)
    engine.load(BASE / "commands.json")

    if args.source == "web":
        import threading
        from assistant.web import AppContext, serve
        from assistant.web.web import MainThreadExecutor

        ctx = AppContext(cfg, engine, registry, lights,
                         player=player, rebuild_lights=None)
        ctx.executor = MainThreadExecutor()

        def rebuild_lights():
            nonlocal lights
            lights = LightManager(cfg.get("lights", {}), base=BASE)
            register_light_actions(registry, lights)
            ctx.lights = lights

        ctx.rebuild_lights = rebuild_lights

        threading.Thread(target=serve, args=(ctx, args.port),
                         daemon=True, name="web-server").start()
        print("Главный поток: исполнитель действий. Ctrl+C — выход.")
        try:
            ctx.executor.run_loop()
        except KeyboardInterrupt:
            pass
    else:
        (run_gui if args.source == "gui" else run_cli)(engine, cfg.get("buttons", []))


if __name__ == "__main__":
    main()
import contextlib
import io
import json
import pathlib
import queue
import threading
import traceback

from flask import Flask, jsonify, request

HERE = pathlib.Path(__file__).resolve().parent   # .../assistant/web
ROOT = HERE.parent.parent                        # .../NTSmartHome


class MainThreadExecutor:
    """Очередь заданий: веб-поток кладёт, главный поток исполняет.
    Даёт действиям те же условия, что и в CLI."""

    def __init__(self):
        self.q = queue.Queue()

    def submit(self, fn):
        ev = threading.Event()
        box = {}
        self.q.put((fn, box, ev))
        ev.wait()
        return box.get("result")

    def run_loop(self):
        while True:
            fn, box, ev = self.q.get()
            try:
                box["result"] = fn()
            except Exception as e:
                box["result"] = (None, f"Внутренняя ошибка исполнителя: {e!r}")
            finally:
                ev.set()


def _exec(ctx, fn):
    """Исполнить действие в главном потоке, поймав stdout и исключения."""
    def wrapped():
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                res = fn()
            return res, buf.getvalue()
        except Exception:
            return None, buf.getvalue() + traceback.format_exc(limit=4)

    if ctx.executor is not None:
        res, out = ctx.executor.submit(wrapped)
    else:
        res, out = wrapped()
    text = res if isinstance(res, str) else ("" if res is None else str(res))
    if out.strip():
        text = (text + "\n" if text else "") + out.rstrip()
    return text or "Готово"


class AppContext:
    def __init__(self, cfg, engine, registry, lights, player=None,
                 rebuild_lights=None):
        self.cfg = cfg
        self.engine = engine
        self.registry = registry
        self.lights = lights
        self.player = player
        self.rebuild_lights = rebuild_lights or (lambda: None)
        self.executor = None
        self.lock = threading.Lock()

    @property
    def commands_path(self): return ROOT / "commands.json"
    @property
    def config_path(self):   return ROOT / "config.json"
    @property
    def presets_path(self):
        p = getattr(self.lights, "presets_path", None)
        if p is not None:
            return p
        return ROOT / "light_presets.json"

    @staticmethod
    def read_json(p, default):
        try:
            return json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            return default

    @staticmethod
    def write_json(p, data):
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                     encoding="utf-8")


def create_app(ctx: AppContext):
    app = Flask(__name__, static_folder=str(HERE / "static"),
                static_url_path="/static")

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/state")
    def state():
        with ctx.lock:
            backends = {n: b.available() for n, b in ctx.lights.backends.items()}
        playlists = []
        if ctx.player is not None:
            playlists = [p.get("title") or p.get("name") or "?"
                         for p in getattr(ctx.player, "playlists", [])]
        return jsonify({
            "backends": backends,
            "presets": list(ctx.lights.presets.keys()),
            "devices": list(ctx.cfg.get("lights", {}).get("devices", {})),
            "groups": list(ctx.cfg.get("lights", {}).get("groups", {})),
            "buttons": ctx.cfg.get("buttons", []),
            "playlists": playlists,
        })

    @app.get("/api/actions")
    def list_actions():
        return jsonify(ctx.registry.schemas())

    @app.post("/api/command")
    def run_command():
        text = (request.json or {}).get("text", "")
        return jsonify({"response": _exec(ctx, lambda: ctx.engine.handle(text))})

    @app.post("/api/commands/run")
    def run_named():
        data = request.json or {}
        name = data.get("name", "")
        params = data.get("params") or {}

        def go():
            if params:
                for cmd_name, _rx, actions in ctx.engine._commands:
                    if cmd_name == name:
                        return ctx.engine._run(cmd_name, actions, params)
                return f"Команда '{name}' не найдена"
            return ctx.engine.run_by_name(name)

        return jsonify({"response": _exec(ctx, go)})

    @app.get("/api/commands")
    def get_commands():
        return jsonify(ctx.read_json(ctx.commands_path, {"commands": []}))

    @app.put("/api/commands")
    def put_commands():
        data = request.json or {"commands": []}
        ctx.write_json(ctx.commands_path, data)
        with ctx.lock:
            ctx.engine.load(ctx.commands_path)
        return jsonify({"ok": True, "count": len(data.get("commands", []))})

    @app.get("/api/presets")
    def get_presets():
        return jsonify(ctx.read_json(ctx.presets_path, {}))

    @app.put("/api/presets")
    def put_presets():
        data = request.json or {}
        ctx.write_json(ctx.presets_path, data)
        with ctx.lock:
            ctx.lights.reload_presets()
        return jsonify({"ok": True})

    @app.post("/api/presets/apply")
    def apply_preset():
        name = (request.json or {}).get("name", "")
        return jsonify({"response": _exec(ctx, lambda: ctx.lights.preset(name))})

    @app.get("/api/lights")
    def get_lights():
        return jsonify(ctx.cfg.get("lights", {}))

    @app.put("/api/lights")
    def put_lights():
        data = request.json or {}
        ctx.cfg["lights"] = data
        full = ctx.read_json(ctx.config_path, {})
        full["lights"] = data
        ctx.write_json(ctx.config_path, full)
        with ctx.lock:
            ctx.rebuild_lights()
        return jsonify({"ok": True})

    @app.post("/api/lights/discover")
    def discover():
        return jsonify({"response": _exec(ctx, ctx.lights.discover)})

    @app.post("/api/lights/test")
    def test_light():
        b = request.json or {}
        return jsonify({"response": _exec(ctx, lambda: ctx.lights.set(
            b.get("target", "все"),
            on=b.get("on"), color=b.get("color"),
            brightness=b.get("brightness"), effect=b.get("effect"),
            effect_given=b.get("effect") is not None))})

    @app.post("/api/lights/status")
    def lights_status():
        return jsonify({"response": _exec(ctx, ctx.lights.status)})

    return app


def serve(ctx: AppContext, port: int = 8090):
    app = create_app(ctx)
    print(f"Веб-интерфейс: http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, threaded=True,
            debug=False, use_reloader=False)
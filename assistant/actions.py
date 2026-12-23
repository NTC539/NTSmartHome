import inspect


class ActionRegistry:
    def __init__(self):
        self._actions = {}
        self._schemas = {}

    def register(self, name, fn, schema=None):
        self._actions[name] = fn
        if schema is not None:
            self._schemas[name] = {"params": [
                {"name": k, "default": v.get("default"),
                 "type": v.get("type", "str")}
                for k, v in schema.items()]}
            return
        try:
            sig = inspect.signature(fn)
            params = []
            for pname, param in sig.parameters.items():
                if pname == "self":
                    continue
                if param.kind == inspect.Parameter.VAR_KEYWORD:
                    continue
                info = {"name": pname, "type": "str"}
                if param.default is not inspect.Parameter.empty:
                    info["default"] = param.default
                params.append(info)
            self._schemas[name] = {"params": params}
        except (ValueError, TypeError):
            self._schemas[name] = {"params": []}

    def run(self, name, params):
        fn = self._actions.get(name)
        if fn is None:
            raise ValueError(f"действие '{name}' не зарегистрировано")
        return fn(**params)

    def schema(self, name):
        return self._schemas.get(name, {"params": []})

    def schemas(self):
        return {n: s for n, s in self._schemas.items()}
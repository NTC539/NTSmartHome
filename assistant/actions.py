class ActionRegistry:
    def __init__(self):
        self._actions = {}

    def register(self, name, fn):
        self._actions[name] = fn

    def run(self, name, params):
        fn = self._actions.get(name)
        if fn is None:
            raise ValueError(f"действие '{name}' не зарегистрировано в коде")
        return fn(**params)
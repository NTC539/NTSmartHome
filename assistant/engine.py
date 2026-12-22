import json
import pathlib
import re

def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()

_SLOT = re.compile(r"\{(\w+)(?:\|([^}]*))?\}")

def _compile_phrase(phrase: str):
    if phrase.startswith("re:"):
        return re.compile(phrase[3:])
    out, pos = [], 0
    for m in _SLOT.finditer(phrase):
        out.append(re.escape(phrase[pos:m.start()]))
        out.append(rf"(?P<{m.group(1)}>.+?)")
        pos = m.end()
    out.append(re.escape(phrase[pos:]))
    return re.compile("^" + "".join(out).strip() + "$")

def _fill(value, slots):
    def sub(m):
        name, default = m.group(1), m.group(2)
        return str(slots.get(name, default if default is not None else ""))
    return _SLOT.sub(sub, str(value))

class CommandEngine:
    def __init__(self, registry):
        self.registry = registry
        self._commands = []

    def load(self, path):
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
        self._commands = [
            (cmd.get("name", "?"),
             [_compile_phrase(p) for p in cmd.get("phrases", [])],
             cmd.get("actions", []))
            for cmd in data.get("commands", [])
        ]

    def handle(self, text: str) -> str:
        norm = normalize(text)
        if not norm:
            return ""
        for name, regexes, actions in self._commands:
            for rx in regexes:
                m = rx.search(norm)
                if m:
                    slots = {k: v for k, v in m.groupdict().items() if v is not None}
                    return self._run(name, actions, slots)
        return f"Не поняла команду: {text}"

    def _run(self, name, actions, slots):
        replies = []
        for spec in actions:
            params = {k: _fill(v, slots) for k, v in spec.get("params", {}).items()}
            try:
                resp = self.registry.run(spec["action"], params)
            except Exception as e:
                return f"Ошибка в сцене '{name}' на '{spec['action']}': {e}"
            if resp:
                replies.append(resp)
        return " | ".join(replies) if replies else "Готово"
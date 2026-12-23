import json
import logging
import pathlib
import re
from difflib import SequenceMatcher

log = logging.getLogger(__name__)

_SLOT = re.compile(r"\{(\w+)(?:\|([^}]*))?\}")
_FUZZY_PREFIX_SLOT = re.compile(r"^([^{]*?)\{(\w+)(?:\|([^}]*))?\}\s*$")
_FUZZY_THRESHOLD = 0.82


def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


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


def _phrase_ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _fuzzy_parse(norm_input: str, phrase: str):
    """Fuzzy-матч фразы. Возвращает (slots|None, score)."""
    if phrase.startswith("re:"):
        return None, 0.0

    m = _FUZZY_PREFIX_SLOT.match(phrase)
    if m:
        prefix, slot_name = m.group(1), m.group(2)
        prefix_norm = normalize(prefix).strip()
        if not prefix_norm:
            return None, 0.0
        prefix_words = prefix_norm.split()
        input_words = norm_input.split()
        if len(input_words) <= len(prefix_words):
            return None, 0.0
        head = " ".join(input_words[:len(prefix_words)])
        tail = " ".join(input_words[len(prefix_words):])
        score = _phrase_ratio(head, prefix_norm)
        if score >= _FUZZY_THRESHOLD:
            return {slot_name: tail}, score
        return None, score

    # Фраза без слотов
    if "{" in phrase:
        return None, 0.0
    score = _phrase_ratio(norm_input, normalize(phrase))
    if score >= _FUZZY_THRESHOLD:
        return {}, score
    return None, score


class CommandEngine:
    def __init__(self, registry):
        self.registry = registry
        self._commands = []

    def load(self, path):
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
        self._commands = [
            (cmd.get("name", "?"),
             [(p, _compile_phrase(p)) for p in cmd.get("phrases", [])],
             cmd.get("actions", []))
            for cmd in data.get("commands", [])
        ]

    def handle(self, text: str) -> str:
        norm = normalize(text)
        if not norm:
            return ""

        # 1. Точный regex-матч
        for name, phrase_pairs, actions in self._commands:
            for _phrase, rx in phrase_pairs:
                m = rx.search(norm)
                if m:
                    slots = {k: v for k, v in m.groupdict().items() if v is not None}
                    return self._run(name, actions, slots)

        # 2. Fuzzy-fallback
        best = None  # (score, name, actions, slots, phrase, head)
        for name, phrase_pairs, actions in self._commands:
            for phrase, _rx in phrase_pairs:
                slots, score = _fuzzy_parse(norm, phrase)
                log.debug("fuzzy candidate: phrase=%r score=%.3f slots=%r",
                          phrase, score, slots)
                if slots is not None and (best is None or score > best[0]):
                    best = (score, name, actions, slots, phrase)

        if best:
            score, name, actions, slots, phrase = best
            log.info("fuzzy command: %r -> %r (score=%.2f, phrase=%r, slots=%s)",
                     text, name, score, phrase, slots)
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

    def run_by_name(self, name: str) -> str:
        """Выполнить команду из commands.json по внутреннему имени (для веб-кнопки «Выполнить»)."""
        for cmd_name, _rx, actions in self._commands:
            if cmd_name == name:
                return self._run(cmd_name, actions, {})
        return f"Команда '{name}' не найдена"
import re

def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()

class Router:
    """Единая точка входа: текст команды -> строка ответа.
    Источники (cli, кнопки, будущий голос) знают только про route()."""
    def __init__(self):
        self._routes = []

    def register(self, pattern: str, handler):
        self._routes.append((re.compile(pattern), handler))

    def route(self, text: str) -> str:
        norm = normalize(text)
        if not norm:
            return ""
        for rx, handler in self._routes:
            m = rx.search(norm)
            if m:
                try:
                    return handler(**m.groupdict()) or "Готово"
                except Exception as e:
                    return f"Ошибка: {e}"
        return f"Не поняла команду: {text}"
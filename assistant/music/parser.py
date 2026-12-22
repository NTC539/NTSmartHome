from __future__ import annotations
import re
from difflib import SequenceMatcher
from typing import Iterable, Optional, Tuple

_PUNCT = re.compile(r"[\"«»'()\[\]{}.,!?;:—–\-_/\\]")
_SPACE = re.compile(r"\s+")
_NUM = re.compile(r"\d+")


def normalize(s: str) -> str:
    s = s.strip().lower().replace("ё", "е")
    s = _PUNCT.sub(" ", s)
    return _SPACE.sub(" ", s).strip()


def _stem_soft(t: str) -> str:
    """Мягкий стемминг: убираем -s у английских плюралов (chapters -> chapter)."""
    if len(t) >= 4 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def _tokens(s: str) -> set[str]:
    return {_stem_soft(t) for t in normalize(s).split()}


def _numbers(s: str) -> set[int]:
    return {int(n) for n in _NUM.findall(normalize(s))}


def match_score(query: str, candidate: str) -> float:
    q, c = normalize(query), normalize(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0

    if c.startswith(q) or q.startswith(c):
        base = 0.95
    elif q in c or c in q:
        base = 0.85
    else:
        qt, ct = _tokens(query), _tokens(candidate)
        overlap = len(qt & ct) / max(len(qt), len(ct)) if (qt or ct) else 0.0
        ratio = SequenceMatcher(None, q, c).ratio()
        base = 0.55 * overlap + 0.45 * ratio

    # Числа — сильный сигнал
    qn, cn = _numbers(q), _numbers(c)
    if qn:
        if not cn:
            base *= 0.5           # в запросе число, у кандидата нет
        elif qn.issubset(cn):
            base = min(0.95, base + 0.2)   # все числа запроса есть у кандидата
        elif qn & cn:
            base *= 0.7           # частичное пересечение чисел
        else:
            base *= 0.3           # числа вообще не совпали — жёсткий штраф
    elif cn:
        base *= 0.9               # у кандидата есть числа, а в запросе нет

    return base


def find_best(
    query: str,
    candidates: Iterable[str],
    threshold: float = 0.55,
) -> Tuple[Optional[str], float]:
    best: Optional[str] = None
    best_score = 0.0
    for cand in candidates:
        s = match_score(query, cand)
        if s > best_score:
            best, best_score = cand, s
    return (best, best_score) if best_score >= threshold else (None, best_score)


def exact_get(d: dict, name: str):
    """Точное совпадение с учётом регистра, потом регистронезависимое."""
    if name in d:
        return d[name]
    low = name.lower()
    for k, v in d.items():
        if k.lower() == low:
            return v
    return None


# Backward-compat: если где-то ещё остался старый импорт
_exact_get = exact_get
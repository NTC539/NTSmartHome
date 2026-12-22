from __future__ import annotations
import re
from difflib import SequenceMatcher
from typing import Iterable, Optional, Tuple

_PUNCT = re.compile(r"[\"«»'()\[\]{}.,!?;:—–\-_/\\]")
_SPACE = re.compile(r"\s+")
_NUM = re.compile(r"\d+")

_CYR_TO_LAT = {
    'а': 'a',  'б': 'b',  'в': 'v',  'г': 'g',  'д': 'd',
    'е': 'e',  'ё': 'yo', 'ж': 'zh', 'з': 'z',  'и': 'i',
    'й': 'y',  'к': 'k',  'л': 'l',  'м': 'm',  'н': 'n',
    'о': 'o',  'п': 'p',  'р': 'r',  'с': 's',  'т': 't',
    'у': 'u',  'ф': 'f',  'х': 'kh', 'ц': 'ts', 'ч': 'ch',
    'ш': 'sh', 'щ': 'shch', 'ъ': '', 'ы': 'y',  'ь': '',
    'э': 'e',  'ю': 'yu', 'я': 'ya',
}

# Правила фонетической нормализации — применяются к обоим сторонам,
# чтобы русская транскрипция и английский оригинал сошлись.
_PHONETIC_RULES = [
    ('shch', 'sh'), ('sch', 'sh'), ('ph', 'f'),
    ('ck', 'k'),    ('th', 't'),   ('qu', 'kv'),
    ('oo', 'u'),    ('ee', 'i'),   ('ya', 'ia'),
    ('yu', 'iu'),   ('yo', 'io'),  ('y', 'i'),
    ('w', 'v'),     ('c', 'k'),    ('x', 'ks'),
]


def normalize(s: str) -> str:
    s = s.strip().lower().replace("ё", "е")
    s = _PUNCT.sub(" ", s)
    return _SPACE.sub(" ", s).strip()


def translit(s: str) -> str:
    return ''.join(_CYR_TO_LAT.get(ch, ch) for ch in s.lower())


def phonetic(s: str) -> str:
    s = s.lower()
    for old, new in _PHONETIC_RULES:
        s = s.replace(old, new)
    return s


def _stem_soft(t: str) -> str:
    if len(t) >= 4 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def _tokens(s: str) -> set[str]:
    return {_stem_soft(t) for t in s.split() if t}


def _numbers(s: str) -> set[int]:
    return {int(n) for n in _NUM.findall(s)}


def _score_pair(q: str, c: str) -> float:
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    if c.startswith(q) or q.startswith(c):
        base = 0.95
    elif q in c or c in q:
        base = 0.85
    else:
        qt, ct = _tokens(q), _tokens(c)
        overlap = len(qt & ct) / max(len(qt), len(ct)) if (qt or ct) else 0.0
        ratio = SequenceMatcher(None, q, c).ratio()
        base = 0.55 * overlap + 0.45 * ratio

    qn, cn = _numbers(q), _numbers(c)
    if qn:
        if not cn:
            base *= 0.5
        elif qn.issubset(cn):
            base = min(0.95, base + 0.2)
        elif qn & cn:
            base *= 0.7
        else:
            base *= 0.3
    elif cn:
        base *= 0.9

    return base


def _variants(s: str) -> list[str]:
    """4 представления: оригинал / транслит / фонетика каждого."""
    n = normalize(s)
    t = translit(n)
    return [n, t, phonetic(n), phonetic(t)]


def match_score(query: str, candidate: str) -> float:
    qv = _variants(query)
    cv = _variants(candidate)
    best = 0.0
    for q in qv:
        for c in cv:
            s = _score_pair(q, c)
            if s > best:
                best = s
    return best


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
    if name in d:
        return d[name]
    low = name.lower()
    for k, v in d.items():
        if k.lower() == low:
            return v
    return None


_exact_get = exact_get
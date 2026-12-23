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

from functools import lru_cache

# --- Word numbers: RU ---
_RU_UNITS = {
    "ноль": 0, "нуль": 0,
    "один": 1, "одна": 1, "одно": 1,
    "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9,
}
_RU_TEENS = {
    "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15,
    "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
    "девятнадцать": 19,
}
_RU_TENS = {
    "двадцать": 20, "тридцать": 30, "сорок": 40,
    "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70,
    "восемьдесят": 80, "девяносто": 90,
}
_RU_HUNDREDS = {
    "сто": 100, "двести": 200, "триста": 300,
    "четыреста": 400, "пятьсот": 500, "шестьсот": 600,
    "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
}
_RU_BIG = {
    "тысяча": 1000, "тысячи": 1000, "тысяч": 1000,
    "миллион": 1_000_000, "миллиона": 1_000_000, "миллионов": 1_000_000,
    "миллиард": 1_000_000_000, "миллиарда": 1_000_000_000, "миллиардов": 1_000_000_000,
}
_RU_ORDINALS = {
    "первый": 1, "первая": 1, "первое": 1, "первые": 1,
    "второй": 2, "вторая": 2, "второе": 2, "вторые": 2,
    "третий": 3, "третья": 3, "третье": 3, "третьи": 3,
    "четвертый": 4, "четвертая": 4, "четвертое": 4, "четвертые": 4,
    "пятый": 5, "пятая": 5, "пятое": 5, "пятые": 5,
    "шестой": 6, "шестая": 6, "шестое": 6, "шестые": 6,
    "седьмой": 7, "седьмая": 7, "седьмое": 7, "седьмые": 7,
    "восьмой": 8, "восьмая": 8, "восьмое": 8, "восьмые": 8,
    "девятый": 9, "девятая": 9, "девятое": 9, "девятые": 9,
    "десятый": 10, "десятая": 10, "десятое": 10, "десятые": 10,
}

# --- Word numbers: EN ---
_EN_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
}
_EN_TEENS = {
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_EN_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_EN_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "eleventh": 11, "twelfth": 12, "thirteenth": 13,
    "fourteenth": 14, "fifteenth": 15, "sixteenth": 16,
    "seventeenth": 17, "eighteenth": 18, "nineteenth": 19,
    "twentieth": 20, "thirtieth": 30, "fortieth": 40, "fiftieth": 50,
    "sixtieth": 60, "seventieth": 70, "eightieth": 80, "ninetieth": 90,
}

_UNITS = {**_RU_UNITS, **_EN_UNITS}
_TEENS = {**_RU_TEENS, **_EN_TEENS}
_TENS = {**_RU_TENS, **_EN_TENS}
_HUNDREDS = _RU_HUNDREDS
_BIG = _RU_BIG
_ORDINALS = {**_RU_ORDINALS, **_EN_ORDINALS}


def _try_parse_number(tokens, start):
    """Парсит словесное число с позиции start.
    Возвращает (value | None, next_index).
    """
    total = 0
    current = 0
    found = False
    i = start
    last = None  # "units" | "teens" | "tens" | "hundreds" | "big" | "ordinal"

    while i < len(tokens):
        low = tokens[i].lower()

        if low in _ORDINALS:
            if last in ("units", "teens", "ordinal"):
                break
            current += _ORDINALS[low]
            found = True
            i += 1
            last = "ordinal"
            break  # порядковое всегда терминально

        if low in _UNITS:
            if last in ("units", "teens", "ordinal"):
                break
            current += _UNITS[low]
            found = True
            i += 1
            last = "units"
            continue

        if low in _TEENS:
            if last in ("units", "teens", "tens", "ordinal"):
                break
            current += _TEENS[low]
            found = True
            i += 1
            last = "teens"
            continue

        if low in _TENS:
            if last in ("units", "teens", "tens", "ordinal"):
                break
            current += _TENS[low]
            found = True
            i += 1
            last = "tens"
            continue

        if low in _HUNDREDS:
            if last in ("units", "teens", "tens", "hundreds", "ordinal"):
                break
            current += _HUNDREDS[low]
            found = True
            i += 1
            last = "hundreds"
            continue

        if low in _BIG:
            if last in ("big", "ordinal"):
                break
            multiplier = _BIG[low]
            if current == 0:
                current = 1
            total += current * multiplier
            current = 0
            found = True
            i += 1
            last = "big"
            continue

        break

    if not found:
        return None, start
    return total + current, i


def _number_replace_tokens(tokens):
    result = []
    i, n = 0, len(tokens)
    while i < n:
        value, j = _try_parse_number(tokens, i)
        if value is not None and j > i:
            result.append(str(value))
            i = j
        else:
            result.append(tokens[i])
            i += 1
    return result


def replace_word_numbers(text: str) -> str:
    """Заменяет словесные числа на цифры, сохраняя пунктуацию/пробелы."""
    tokens = re.findall(r"\w+|[^\w\s]", text)
    tokens = _number_replace_tokens(tokens)
    return " ".join(tokens)


@lru_cache(maxsize=4096)
def normalize(s: str) -> str:
    s = s.strip().lower().replace("ё", "е")
    s = replace_word_numbers(s)
    s = _PUNCT.sub(" ", s)
    return _SPACE.sub(" ", s).strip()


_exact_get = exact_get
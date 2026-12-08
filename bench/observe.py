"""What the evaluations only observe, never score: the language the model wrote in and what the app's own length
limits would throw away. For 螺壳 in English (LUOKE_LANG=en), before there is an English evaluation set: the Chinese
scoring is not touched. Stdlib only, Python 3.9."""
from __future__ import annotations

import json
import re

HAN = re.compile(r"[㐀-鿿]")
LETTER = re.compile(r"[A-Za-z]")


def han_ratio(texts) -> float | None:
    """Of the letters in these texts, the share that are Chinese characters (汉字 against Latin letters; digits,
    signs and spaces not counted). Rough: names of people, places and organisations and quoted originals are counted
    too -- the app writes them as the sources do. None with no letters at all."""
    han = letters = 0
    for t in texts:
        t = t if isinstance(t, str) else ""
        han += len(HAN.findall(t))
        letters += len(LETTER.findall(t))
    return round(han / (han + letters), 3) if han + letters else None


def items(content: str, key: str) -> list[str]:
    """The texts the model gave under `key`, read as the app's parse reads the answer, before any of its checks."""
    try:
        obj = json.loads(content)
    except ValueError:
        start, end = content.find("{"), content.rfind("}")
        try:
            obj = json.loads(content[start:end + 1]) if 0 <= start < end else {}
        except ValueError:
            obj = {}
    got = obj.get(key) if isinstance(obj, dict) else None
    return [" ".join(str(i.get("text") or "").split()) for i in got or [] if isinstance(i, dict)]


def too_long(texts, most: int) -> int:
    """How many of these the app drops for being longer than `most` characters."""
    return sum(len(t) > most for t in texts)

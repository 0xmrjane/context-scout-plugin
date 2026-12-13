#!/usr/bin/env python3
"""Offline tokenizer for context-scout.

Uses tiktoken (o200k_base) when installed for exact counts matching ctx-burn,
and falls back to a calibrated ASCII/Thai/CJK heuristic when offline without tiktoken.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache

_ENCODING = None
_TOKENIZER_MODE = "heuristic"

try:
    import tiktoken  # type: ignore

    _ENCODING = tiktoken.get_encoding("o200k_base")
    _TOKENIZER_MODE = "tiktoken:o200k_base"
except Exception:
    _ENCODING = None
    _TOKENIZER_MODE = "heuristic"

_THAI_RE = re.compile(r"[\u0E00-\u0E7F]")
_CJK_RE = re.compile(r"[\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF]")


def tokenizer_mode() -> str:
    return _TOKENIZER_MODE


def count_tokens(text: str) -> int:
    """Count tokens for text using tiktoken if available, else smart heuristic."""
    if not text:
        return 0
    if _ENCODING is not None:
        try:
            return len(_ENCODING.encode(text, disallowed_special=()))
        except Exception:
            pass
    return _heuristic_tokens(text)


def _heuristic_tokens(text: str) -> int:
    """Calibrated fallback:
    - ASCII/Latin/Code: ~3.8 chars/token
    - Thai characters: ~1.6 chars/token (o200k_base merges common Thai syllables)
    - CJK ideographs: ~1.1 chars/token
    """
    n = len(text)
    if n == 0:
        return 0
    thai = len(_THAI_RE.findall(text))
    cjk = len(_CJK_RE.findall(text))
    other = max(0, n - thai - cjk)
    est = (other / 3.8) + (thai / 1.6) + (cjk / 1.1)
    return max(1, int(math.ceil(est)))


def parse_size(value: str | int | None, default: int = 200_000) -> int:
    """Parse token/size strings like '20k', '200k', '1m', '128000' into int."""
    if value is None:
        return default
    if isinstance(value, int):
        return max(1, value)
    s = str(value).strip().lower().replace(",", "").replace("_", "")
    if not s:
        return default
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km])?", s)
    if not m:
        raise ValueError(f"Invalid size format: {value!r} (expected e.g. 20k, 200k, 1m)")
    num = float(m.group(1))
    unit = m.group(2)
    if unit == "k":
        num *= 1_000
    elif unit == "m":
        num *= 1_000_000
    return max(1, int(round(num)))


def fmt_tokens(n: int) -> str:
    """Format integer token count nicely, e.g. 12,340."""
    return f"{int(n):,}"


def fmt_short(n: int) -> str:
    """Short token count e.g. 18.4k or 820."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}m"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(int(n))

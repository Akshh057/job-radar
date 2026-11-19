"""Number formatting shared by pages, chat messages and the CLI."""

from __future__ import annotations

from typing import Optional


def indian_digits(n: Optional[int]) -> str:
    """12345678 -> "1,23,45,678" (Indian grouping: thousands, then every two digits)."""
    if n is None:
        return ""
    sign, d = ("-" if n < 0 else ""), str(abs(int(n)))
    if len(d) <= 3:
        return sign + d
    head, tail = d[:-3], d[-3:]
    pairs = []
    while len(head) > 2:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    return sign + ",".join([head, *pairs, tail])

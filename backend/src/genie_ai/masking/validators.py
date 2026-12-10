"""Check-digit validators for securities identifiers (used to cut false positives)."""

from __future__ import annotations


def _char_value(c: str) -> int:
    return int(c) if c.isdigit() else ord(c.upper()) - 55  # A=10 … Z=35


def isin_valid(value: str) -> bool:
    """ISIN: 2 letters + 9 alphanumerics + 1 check digit (Luhn over the digit expansion)."""
    if len(value) != 12 or not value[:2].isalpha() or not value[-1].isdigit() or not value.isalnum():
        return False
    digits = "".join(str(_char_value(c)) for c in value[:-1].upper())
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 0:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return (10 - total % 10) % 10 == int(value[-1])


def sedol_valid(value: str) -> bool:
    """SEDOL: 6 alphanumerics (no vowels) + 1 check digit, weights 1,3,1,7,3,9."""
    if len(value) != 7 or not value.isalnum() or not value[-1].isdigit():
        return False
    if any(c in "AEIOU" for c in value.upper()):
        return False
    weights = (1, 3, 1, 7, 3, 9)
    total = sum(_char_value(c) * w for c, w in zip(value[:6], weights, strict=True))
    return (10 - total % 10) % 10 == int(value[-1])


def cusip_valid(value: str) -> bool:
    """CUSIP: 8 alphanumerics + 1 check digit."""
    if len(value) != 9 or not value.isalnum() or not value[-1].isdigit():
        return False
    total = 0
    for i, c in enumerate(value[:8].upper()):
        v = _char_value(c)
        if i % 2 == 1:
            v *= 2
        total += v // 10 + v % 10
    return (10 - total % 10) % 10 == int(value[-1])


def ipv4_valid(value: str) -> bool:
    parts = value.split(".")
    return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)

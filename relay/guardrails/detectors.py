"""Find Danish personal data in text: CPR numbers, e-mail addresses, phone
numbers and payment card numbers.

Regexes find candidates; validators drop the ones that can't be real (a CPR
number must start with a valid date, a card number must pass the Luhn check
and start with a known card prefix). A short look-back for words such as
"CVR", "ordre" or "konto" drops numbers that only look like CPR or phone
numbers. The numbers in README (fase 6) come from evals/guardrails.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

Kind = Literal["cpr", "card", "phone", "email"]
KINDS: tuple[Kind, ...] = ("email", "card", "cpr", "phone")   # also the priority when spans overlap
LABELS: dict[Kind, str] = {"cpr": "CPR", "card": "KORT", "phone": "TELEFON", "email": "EMAIL"}


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: Kind
    text: str


EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]*[^\W_]@[^\W_](?:[\w-]*[^\W_])?(?:\.[^\W_](?:[\w-]*[^\W_])?)*\.[^\W\d_]{2,}(?![\w-])")

# DDMMYY, optional "-" or space, four digits. Not inside a longer number or
# right after "1234-" (a bank registration number before an account number).
CPR = re.compile(r"(?<![\w+])(?<!\d[-./ ])(\d{2})(\d{2})(\d{2})[- ]?(\d{4})(?!\d)(?![-./]\d)")

# Danish numbers are 8 digits and start with 2-9; written as 12345678,
# 12 34 56 78, 1234 5678 or 12-34-56-78, optionally after +45 / 0045 / (+45).
PHONE = re.compile(
    r"(?<![\w+])(?<!\d[-./ ])"
    r"(?:(?:\((?:\+|00)45\)|(?:\+|00)45)[ -]?)?"
    r"([2-9]\d(?:[ -]?\d{2}){3}|[2-9]\d{3}[ -]\d{4})"
    r"(?!\d)(?![-./ ]\d)"
)

# 13-19 digits, optionally in groups split by spaces or dashes.
CARD = re.compile(r"(?<![\w+])(?<!\d[-./ ])\d(?:[ -]?\d){12,18}(?!\d)")

# Words that, just before a number, say it is something else.
NOT_PERSONAL = re.compile(
    r"(?i)(?<![^\W\d_])(cvr|se[- ]?nr|p[- ]?nr|ordre|order|faktura|invoice|konto|kontonr|kontonummer|reg|regnr|sag|sagsnr|"
    r"varenr|vare|ean|isbn|kundenr|kundenummer|postnr|ref|reference|journalnr|bilag|serienr|serienummer|lot|"
    r"batch|pakke|track|tracking|forsendelse|bestilling|bestillingsnr|ordrenr|ordrenummer|fakturanr|"
    r"fakturanummer)\.?[\s:#-]*(?:s?nr\.?|s?nummer|no\.?)?[\s:#-]*(?:(?:er|is|var|lyder på)\s*:?\s*)?$"
)
CONTEXT_CHARS = 30


def _context_says_not_personal(text: str, start: int) -> bool:
    return bool(NOT_PERSONAL.search(text[max(0, start - CONTEXT_CHARS):start]))


def _valid_cpr(dd: str, mm: str, yy: str) -> bool:
    day, month = int(dd), int(mm)
    if day > 60:          # erstatningspersonnummer: day + 60
        day -= 60
    try:
        date(2000, month, day)   # leap year, so 29/2 passes
    except ValueError:
        return False
    return True


def _looks_like_yyyymmdd(digits: str) -> bool:
    y, m, d = int(digits[:4]), int(digits[4:6]), int(digits[6:])
    if not 1900 <= y <= 2099:
        return False
    try:
        date(y, m, d)
    except ValueError:
        return False
    return True


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


_CARD_PREFIXES = ("4", "34", "37", "30", "36", "38", "35", "65", "6011", "5019",
                  "5018", "5020", "5038", "6304", "6759", "6761", "6763")


def _card_prefix_ok(d: str) -> bool:
    """Visa, Mastercard, Dankort, Maestro, Amex, Diners, Discover, JCB."""
    return (d.startswith(_CARD_PREFIXES) or 51 <= int(d[:2]) <= 55 or 2221 <= int(d[:4]) <= 2720
            or 644 <= int(d[:3]) <= 649)


def _cards(text: str) -> list[Span]:
    spans = []
    for m in CARD.finditer(text):
        if _context_says_not_personal(text, m.start()):
            continue
        raw = m.group(0)
        # The run may have swallowed a following group (e.g. a phone number
        # after the card). Try the longest prefix that ends at a group break.
        ends = [i for i in range(len(raw)) if raw[i] in " -"] + [len(raw)]
        for end in sorted(ends, reverse=True):
            digits = re.sub(r"\D", "", raw[:end])
            if 13 <= len(digits) <= 19 and _card_prefix_ok(digits) and luhn_ok(digits):
                spans.append(Span(m.start(), m.start() + end, "card", raw[:end]))
                break
    return spans


def _cprs(text: str) -> list[Span]:
    spans = []
    for m in CPR.finditer(text):
        if _valid_cpr(m.group(1), m.group(2), m.group(3)) and not _context_says_not_personal(text, m.start()):
            spans.append(Span(m.start(), m.end(), "cpr", m.group(0)))
    return spans


def _phones(text: str) -> list[Span]:
    spans = []
    for m in PHONE.finditer(text):
        number = re.sub(r"\D", "", m.group(1))
        has_prefix = m.start(1) > m.start()
        if not has_prefix:
            if _context_says_not_personal(text, m.start()):
                continue
            if m.group(1).isdigit() and _looks_like_yyyymmdd(number):   # 20241231 is a date
                continue
        spans.append(Span(m.start(), m.end(), "phone", m.group(0)))
    return spans


def _emails(text: str) -> list[Span]:
    return [Span(m.start(), m.end(), "email", m.group(0)) for m in EMAIL.finditer(text)]


_FINDERS = {"email": _emails, "card": _cards, "cpr": _cprs, "phone": _phones}


def find(text: str, kinds: tuple[Kind, ...] | list[Kind] = KINDS) -> list[Span]:
    """Non-overlapping spans, sorted by position. Where two kinds overlap,
    the one earlier in KINDS wins (an e-mail beats the digits inside it, a
    card number beats the phone number that is part of it)."""
    if not text:
        return []
    chosen: list[Span] = []
    for kind in KINDS:
        if kind not in kinds:
            continue
        for s in _FINDERS[kind](text):
            if all(s.end <= c.start or s.start >= c.end for c in chosen):
                chosen.append(s)
    return sorted(chosen, key=lambda s: s.start)

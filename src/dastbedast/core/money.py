"""Money helpers. Amounts are always integer rials; tomans exist only for display and input."""

from __future__ import annotations

RIALS_PER_TOMAN = 10
# Installments are rounded to 100,000 tomans (PLAN §3).
INSTALLMENT_UNIT = 100_000 * RIALS_PER_TOMAN

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def to_ascii_digits(text: str) -> str:
    """Replace Persian and Arabic-Indic digits with ASCII digits."""
    return text.translate(_DIGITS)


def tomans_to_rials(tomans: int) -> int:
    return tomans * RIALS_PER_TOMAN


def parse_amount(text: str) -> int:
    """Parse a user-typed amount such as ``۱۲,۰۰۰,۰۰۰`` or ``12٬000٬000`` into an int."""
    cleaned = to_ascii_digits(text).strip()
    for sep in (",", "٬", "،", " ", "_", "‌"):
        cleaned = cleaned.replace(sep, "")
    if not cleaned or not cleaned.lstrip("-").isdigit():
        raise ValueError(f"not an amount: {text!r}")
    return int(cleaned)


def parse_toman_amount(text: str) -> int:
    """A typed toman amount, with at most one decimal digit (a rial) → rials. Inverse of ``format_tomans``."""
    whole, dot, tenth = to_ascii_digits(text).strip().partition(".")
    if dot and tenth and not (len(tenth) == 1 and tenth.isdigit()):
        raise ValueError("a toman has one decimal digit")
    rials = abs(tomans_to_rials(parse_amount(whole))) + int(tenth or 0)
    return -rials if whole.startswith("-") else rials


def format_tomans(rials: int) -> str:
    """Display rials as tomans with thousands separators, e.g. ``12,000,000 → '1,200,000'``."""
    sign = "-" if rials < 0 else ""
    whole, rem = divmod(abs(rials), RIALS_PER_TOMAN)
    text = f"{sign}{whole:,}"
    return f"{text}.{rem}" if rem else text

"""Actual money in and out per Jalali month (PLAN §5.4)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from .jalali import JMonth
from .ledger import Kind, is_incoming


@dataclass(frozen=True)
class Entry:
    """A confirmed bank movement. Reversals and reversed records are left out by the caller."""

    on: date
    kind: Kind
    amount: int


@dataclass
class ActualRow:
    month: JMonth
    by_kind: dict[Kind, int] = field(default_factory=dict)

    def total(self, *kinds: Kind) -> int:
        return sum(self.by_kind.get(k, 0) for k in kinds)

    @property
    def money_in(self) -> int:
        return sum(v for k, v in self.by_kind.items() if is_incoming(k))

    @property
    def money_out(self) -> int:
        return sum(v for k, v in self.by_kind.items() if not is_incoming(k))

    @property
    def net(self) -> int:
        return self.money_in - self.money_out


def actuals(entries: Iterable[Entry], first: JMonth, last: JMonth) -> list[ActualRow]:
    """One row per month from ``first`` to ``last``; entries outside the range are ignored."""
    rows = {first.plus(i): ActualRow(first.plus(i)) for i in range(last.minus(first) + 1)}
    for e in entries:
        row = rows.get(JMonth.of(e.on))
        if row is not None:
            row.by_kind[e.kind] = row.by_kind.get(e.kind, 0) + e.amount
    return list(rows.values())

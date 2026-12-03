"""Readiness of an order for approval, line by line (ARCHITECTURE §10.2 p. 5; ORD-04, D-49, D-61,
D-20, D-18, O10).

A line is blocked, with every reason listed, when its pair's current calculation:

- uses a business rule that is still an assumption ("assumption:<rule>"); a manual setting or a
  confirmation does not block (D-61);
- lacks a critical parameter: the route's days or the factory's calendar, MOQ or the multiple,
  the package (volume and weight of a unit) for the composition — or one multiple is larger than
  an empty container ("too_big");
- rests on stale data of its warehouse (D-20);
- is marked "possible double count", "ambiguous shipment" or "allocation not applicable" (D-18),
  failed ("calc_error"), or does not exist ("no_result").

The order as a whole is blocked without a container type with volume and payload, or with an
overflow not yet answered (ORD-03: the user decides it explicitly). Blocked lines never stop the
others: they are moved to a separate draft in one action and the rest is approved (D-61).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

BLOCKING_FLAGS: Final = (
    "possible_double_count",
    "ambiguous_shipment",
    "allocation_conflict",
    "calc_error",
)


@dataclass(frozen=True)
class LineFacts:
    product: int
    has_result: bool
    flags: frozenset[str]
    assumptions: tuple[str, ...]  # rules the result uses that are assumptions now
    has_lead_time: bool
    has_calendar: bool
    has_moq: bool
    has_multiple: bool
    has_package: bool
    stale: bool
    fits: bool = True  # one multiple fits into an empty container


@dataclass(frozen=True)
class Readiness:
    lines: dict[int, tuple[str, ...]]  # product -> reasons; empty — ready
    order: tuple[str, ...]  # reasons of the whole order

    @property
    def blocked(self) -> tuple[int, ...]:
        return tuple(sorted(p for p, reasons in self.lines.items() if reasons))

    @property
    def ready(self) -> bool:
        return not self.order and not self.blocked


def line_reasons(facts: LineFacts) -> tuple[str, ...]:
    if not facts.has_result:
        return ("no_result",)
    found = [f"assumption:{rule}" for rule in sorted(facts.assumptions)]
    for name, present in (
        ("no_lead_time", facts.has_lead_time),
        ("no_calendar", facts.has_calendar),
        ("no_moq", facts.has_moq),
        ("no_multiple", facts.has_multiple),
        ("no_package", facts.has_package),
    ):
        if not present:
            found.append(name)
    if not facts.fits:
        found.append("too_big")
    if facts.stale:
        found.append("stale")
    found.extend(flag for flag in BLOCKING_FLAGS if flag in facts.flags)
    return tuple(found)


def readiness(lines: Sequence[LineFacts], has_container: bool, overflow: bool) -> Readiness:
    order: list[str] = []
    if not has_container:
        order.append("no_container")
    if overflow:
        order.append("overflow")
    return Readiness({f.product: line_reasons(f) for f in lines}, tuple(order))

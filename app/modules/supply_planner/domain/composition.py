"""Basic composition of containers (ARCHITECTURE §10.2 p. 2; ORD-03, D-36, O03, T21, T22).

1. The lines go by urgency: the earliest week of risk first (none — last), then the smaller cover
   in weeks, then the product.
2. They are laid one after the other into ``count`` containers of the chosen type until the
   maximum volume or weight of a container is reached — never above either.
3. A line that does not fit whole is split by its multiple: the part that fits, in whole
   multiples, stays; the rest goes to the next container.
4. What does not fit into the ``count`` containers is the overflow: the user chooses explicitly
   — another container, or the rest moved to the next order window. Nothing is decided here.
5. Every container shows its fill by volume and by weight in % and what is left.

A line without the volume or weight of a unit (zero or negative counts as none, the discovery
counted zero as filled) cannot be laid: it is "no data". A line whose one multiple is larger than
an empty container never fits. Sequential, no 3D packing and no optimisation (D-36).
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from typing import Final

ZERO: Final = Decimal(0)
HUNDRED: Final = Decimal(100)
ONE: Final = Decimal(1)
# No layout opens more containers: a larger quantity is overflow, never unbounded work (review WP7).
MAX_CONTAINERS: Final = 500


@dataclass(frozen=True)
class Item:
    product: int
    quantity: Decimal
    unit_volume: Decimal | None  # m³ of one unit with its package
    unit_weight: Decimal | None  # kg of one unit with its package
    multiple: Decimal | None  # split step; None — whole units
    risk_week: date | None = None
    cover_weeks: Decimal | None = None


@dataclass(frozen=True)
class Spec:
    volume: Decimal  # usable m³
    weight: Decimal  # payload kg


@dataclass(frozen=True)
class Part:
    product: int
    quantity: Decimal


@dataclass(frozen=True)
class Container:
    parts: tuple[Part, ...]
    volume: Decimal  # used
    weight: Decimal  # used
    volume_pct: Decimal
    weight_pct: Decimal
    volume_left: Decimal
    weight_left: Decimal


@dataclass(frozen=True)
class Layout:
    containers: tuple[Container, ...]
    overflow: tuple[Part, ...]  # what does not fit into the containers
    no_data: tuple[int, ...]  # products without a unit volume or weight
    too_big: tuple[int, ...]  # products whose one multiple exceeds an empty container


def _known(value: Decimal | None) -> bool:
    return value is not None and value.is_finite() and value > 0


def urgency(item: Item) -> tuple[object, ...]:
    return (
        item.risk_week is None,
        item.risk_week or date.max,
        item.cover_weeks is None,
        item.cover_weeks if item.cover_weeks is not None else ZERO,
        item.product,
    )


def _fits(left_volume: Decimal, left_weight: Decimal, item: Item, step: Decimal) -> Decimal:
    """How much of the item fits in what is left, in whole steps."""
    assert item.unit_volume is not None and item.unit_weight is not None
    by_volume = left_volume / (item.unit_volume * step)
    by_weight = left_weight / (item.unit_weight * step)
    steps = min(by_volume, by_weight).to_integral_value(rounding=ROUND_FLOOR)
    return max(ZERO, steps) * step


def _container(parts: list[Part], items: dict[int, Item], spec: Spec) -> Container:
    volume = sum((p.quantity * (items[p.product].unit_volume or ZERO) for p in parts), ZERO)
    weight = sum((p.quantity * (items[p.product].unit_weight or ZERO) for p in parts), ZERO)
    return Container(
        tuple(parts),
        volume,
        weight,
        volume * HUNDRED / spec.volume,
        weight * HUNDRED / spec.weight,
        spec.volume - volume,
        spec.weight - weight,
    )


def compose(items: Sequence[Item], spec: Spec, count: int | None = None) -> Layout:
    """Lay the items into ``count`` containers (None — as many as needed up to
    ``MAX_CONTAINERS``; what does not fit even then is overflow)."""
    if not (_known(spec.volume) and _known(spec.weight)):
        raise ValueError("container")
    if count is not None and count < 0:
        raise ValueError("count")
    limit = MAX_CONTAINERS if count is None else min(count, MAX_CONTAINERS)
    by_product = {item.product: item for item in items}
    no_data = tuple(
        sorted(i.product for i in items if not (_known(i.unit_volume) and _known(i.unit_weight)))
    )
    too_big: list[int] = []
    placeable: list[Item] = []
    for item in sorted(items, key=urgency):
        if item.product in no_data or item.quantity <= 0:
            continue
        step = item.multiple if _known(item.multiple) else ONE
        assert step is not None and item.unit_volume is not None and item.unit_weight is not None
        if item.unit_volume * step > spec.volume or item.unit_weight * step > spec.weight:
            too_big.append(item.product)
            continue
        placeable.append(item)
    loads: list[list[Part]] = []
    used: list[tuple[Decimal, Decimal]] = []
    overflow: list[Part] = []
    for item in placeable:
        step = item.multiple if _known(item.multiple) else ONE
        assert step is not None and item.unit_volume is not None and item.unit_weight is not None
        left = item.quantity
        while left > 0:
            if not loads or (
                _fits(spec.volume - used[-1][0], spec.weight - used[-1][1], item, step) <= 0
                and not _fits_whole(left, used[-1], spec, item)
            ):
                if len(loads) >= limit:
                    overflow.append(Part(item.product, left))
                    break
                loads.append([])
                used.append((ZERO, ZERO))
            room = _fits(spec.volume - used[-1][0], spec.weight - used[-1][1], item, step)
            # The last part of a line that is not a whole multiple goes as it is when it fits.
            take = left if left <= room or _fits_whole(left, used[-1], spec, item) else room
            loads[-1].append(Part(item.product, take))
            used[-1] = (
                used[-1][0] + take * item.unit_volume,
                used[-1][1] + take * item.unit_weight,
            )
            left -= take
    containers = tuple(_container(parts, by_product, spec) for parts in loads)
    return Layout(containers, tuple(overflow), no_data, tuple(sorted(too_big)))


def _fits_whole(quantity: Decimal, used: tuple[Decimal, Decimal], spec: Spec, item: Item) -> bool:
    assert item.unit_volume is not None and item.unit_weight is not None
    return (
        used[0] + quantity * item.unit_volume <= spec.volume
        and used[1] + quantity * item.unit_weight <= spec.weight
    )


def needed_containers(items: Sequence[Item], spec: Spec) -> int:
    """How many containers lay every placeable item with no overflow — at most
    ``MAX_CONTAINERS``: beyond it the layout shows the overflow."""
    return len(compose(items, spec).containers)


def fill_free(
    layout: Layout, items: Sequence[Item], extras: Sequence[Item], spec: Spec
) -> dict[int, Decimal]:
    """What of ``extras`` (the next window's lines) fits into the free room of the containers of
    ``layout`` — by urgency, container after container, in whole multiples, never above volume
    or weight; the layout's own lines stay where they are (ORD-09 "top up to full containers").
    Product -> quantity taken."""
    by_product = {item.product: item for item in items}
    used = [
        (
            sum((p.quantity * (by_product[p.product].unit_volume or ZERO) for p in c.parts), ZERO),
            sum((p.quantity * (by_product[p.product].unit_weight or ZERO) for p in c.parts), ZERO),
        )
        for c in layout.containers
    ]
    taken: dict[int, Decimal] = {}
    for item in sorted(extras, key=urgency):
        if not (_known(item.unit_volume) and _known(item.unit_weight)) or item.quantity <= 0:
            continue
        step = item.multiple if _known(item.multiple) else ONE
        assert step is not None and item.unit_volume is not None and item.unit_weight is not None
        left = item.quantity
        for index, (volume, weight) in enumerate(used):
            if left <= 0:
                break
            room = _fits(spec.volume - volume, spec.weight - weight, item, step)
            take = min(left, room)
            if take <= 0:
                continue
            used[index] = (volume + take * item.unit_volume, weight + take * item.unit_weight)
            taken[item.product] = taken.get(item.product, ZERO) + take
            left -= take
    return taken


def top_up(
    items: Sequence[Item], extras: Sequence[Item], spec: Spec, count: int | None
) -> dict[int, Decimal]:
    """What the draft takes from the next window to fill its containers (ORD-09). The next
    window's lines go by urgency; of each, the most that keeps the merged lines laid by urgency
    without overflow — a part taken never pushes one of the draft's own lines out (review WP7) —
    and that leaves the draft's line a whole number of multiples (its own quantity may not be
    one: the first step makes it whole, review WP7 verify 2), or all of the next window's line.
    Found by halving: the work grows with the logarithm of the quantity. Product -> taken."""
    own = {item.product: item for item in items}
    taken: dict[int, Decimal] = {}

    def merged() -> list[Item]:
        found = [
            replace(item, quantity=item.quantity + taken.get(item.product, ZERO)) for item in items
        ]
        found += [
            replace(by_product[p], quantity=q) for p, q in taken.items() if p not in own and q > 0
        ]
        return found

    def fits() -> bool:
        laid = compose(merged(), spec, count)
        return not laid.overflow and not laid.too_big

    by_product = {item.product: item for item in extras}
    if count is None or not fits():
        # No number of containers (a line of the draft cannot be laid) — nothing to fill; or
        # the draft overflows already: nothing more goes in (review WP7 verify 3).
        return {}
    for item in sorted(extras, key=urgency):
        if not (_known(item.unit_volume) and _known(item.unit_weight)) or item.quantity <= 0:
            continue
        step = item.multiple if _known(item.multiple) else ONE
        assert step is not None
        have = own[item.product].quantity if item.product in own else ZERO
        # The first amount that makes the line whole: the rest of its own quantity up to the next
        # multiple. Decimal keeps the sign of the dividend in %, so the rest is taken of the
        # non-negative quantity (review WP7 verify 3: -1 % 2 gave -1).
        rest = have % step
        first = step - rest if rest > 0 else step
        whole = item.quantity
        aligned = int((whole - first) / step) + 1 if whole >= first else 0

        top = aligned + (1 if _grid(aligned, first, step, aligned, whole) != whole else 0)
        low, high = 0, top + 1  # amount(low) fits, amount(high) is beyond the top
        while high - low > 1:
            middle = (low + high) // 2
            taken[item.product] = _grid(middle, first, step, aligned, whole)
            if fits():
                low = middle
            else:
                high = middle
        taken[item.product] = _grid(low, first, step, aligned, whole)
    return {p: q for p, q in taken.items() if q > 0}


def _grid(index: int, first: Decimal, step: Decimal, aligned: int, whole: Decimal) -> Decimal:
    """The amounts a top-up may take, in order: index 0 — nothing; 1…aligned — first + step x
    (index - 1); aligned + 1 — all of the next window's line."""
    if index == 0:
        return ZERO
    if index <= aligned:
        return first + step * (index - 1)
    return whole

"""Basic composition of containers (WP7 slice 3; ORD-03, D-36; O03, T21, T22). Container of the
examples: 60 m³ and 20 000 kg. Every expected layout is worked out by hand in the docstring."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from app.modules.supply_planner.domain.composition import (
    Item,
    Part,
    Spec,
    compose,
    needed_containers,
)

D = Decimal
SPEC = Spec(D(60), D(20000))


def test_lines_go_by_urgency_then_cover() -> None:
    """Risk weeks: product 2 on 8 March, product 1 on 15 March, product 3 none; product 4 also 8
    March but 1 week of cover against 2 for product 2. Order: 4, 2, 1, 3."""
    items = [
        Item(1, D(10), D(1), D(1), None, date(2027, 3, 15)),
        Item(2, D(10), D(1), D(1), None, date(2027, 3, 8), D(2)),
        Item(3, D(10), D(1), D(1), None, None),
        Item(4, D(10), D(1), D(1), None, date(2027, 3, 8), D(1)),
    ]
    (only,) = compose(items, SPEC).containers
    assert [p.product for p in only.parts] == [4, 2, 1, 3]
    assert (only.volume, only.volume_pct, only.volume_left) == (D(40), D(40) * 100 / 60, D(20))


def test_volume_is_never_exceeded_and_a_line_is_split_by_its_multiple() -> None:
    """T21. 0.5 m³ a unit, 5 kg; 150 units in multiples of 24. One container holds 120 units by
    volume (60 / 0.5) — 5 multiples of 24 = 120 exactly; the other 30 — 1 multiple (24) plus the
    remainder 6 — go to the second container: 15 m³, 25 %."""
    layout = compose([Item(1, D(150), D("0.5"), D(5), D(24))], SPEC)
    first, second = layout.containers
    assert first.parts == (Part(1, D(120)),) and first.volume == D(60)
    assert second.parts == (Part(1, D(30)),) and second.volume_pct == D(25)
    assert all(c.volume <= SPEC.volume and c.weight <= SPEC.weight for c in layout.containers)


def test_weight_is_never_exceeded() -> None:
    """T22. 0.01 m³ but 250 kg a unit, 100 units, multiple 10: by weight 20 000 / 250 = 80 units
    a container (by volume 6 000) — 80 in the first (100 % by weight, 0.8 m³), 20 in the second."""
    first, second = compose([Item(1, D(100), D("0.01"), D(250), D(10))], SPEC).containers
    assert (first.parts, first.weight, first.weight_pct) == ((Part(1, D(80)),), D(20000), D(100))
    assert second.parts == (Part(1, D(20)),) and second.weight == D(5000)


def test_the_overflow_is_shown_not_decided() -> None:
    """One container allowed; 150 units of 0.5 m³: 120 fit, 30 overflow — the user chooses
    another container or moving it to the next window."""
    layout = compose([Item(1, D(150), D("0.5"), D(5), D(24))], SPEC, count=1)
    assert len(layout.containers) == 1 and layout.overflow == (Part(1, D(30)),)
    assert needed_containers([Item(1, D(150), D("0.5"), D(5), D(24))], SPEC) == 2


def test_lines_follow_one_another_into_the_next_container() -> None:
    """Product 1 (urgent): 100 units of 0.5 m³ — 50 m³. Product 2: 40 units of 0.5 m³, multiple
    10: 10 m³ left = 20 units in the first container, 20 in the second."""
    first, second = compose(
        [
            Item(1, D(100), D("0.5"), D(1), None, date(2027, 3, 8)),
            Item(2, D(40), D("0.5"), D(1), D(10), date(2027, 3, 15)),
        ],
        SPEC,
    ).containers
    assert first.parts == (Part(1, D(100)), Part(2, D(20))) and first.volume_left == 0
    assert second.parts == (Part(2, D(20)),)


def test_missing_or_zero_package_data_is_no_data() -> None:
    layout = compose(
        [
            Item(1, D(10), None, D(1), None),
            Item(2, D(10), D(0), D(1), None),
            Item(3, D(10), D(1), D(-1), None),
            Item(4, D(10), D(1), D(1), None),
        ],
        SPEC,
    )
    assert layout.no_data == (1, 2, 3)
    assert [p.product for c in layout.containers for p in c.parts] == [4]


def test_a_multiple_larger_than_a_container_never_fits() -> None:
    """Multiple 100 of 1 m³ — 100 m³ against 60: never fits, named; nothing loops."""
    layout = compose([Item(1, D(200), D(1), D(1), D(100))], SPEC)
    assert layout.too_big == (1,) and layout.containers == ()


def test_no_container_data_refuses() -> None:
    with pytest.raises(ValueError):
        compose([Item(1, D(1), D(1), D(1), None)], Spec(D(0), D(100)))


def test_free_room_is_filled_with_the_next_window_by_urgency() -> None:
    """The draft: 72 units of 0.5 m³ — 36 m³ of 60, 24 m³ free. Next window: product 3 (risk 15
    March) 96 units of 0.5 m³ in multiples of 24, product 2 (risk 8 March) 10 units of 1 m³. By
    urgency product 2 first: 10 m³; then 14 m³ left — product 3 in multiples of 24 (12 m³): 24."""
    from app.modules.supply_planner.domain.composition import fill_free

    items = [Item(1, D(72), D("0.5"), D(1), D(24))]
    layout = compose(items, SPEC, 1)
    extras = [
        Item(3, D(96), D("0.5"), D(1), D(24), date(2027, 3, 15)),
        Item(2, D(10), D(1), D(1), None, date(2027, 3, 8)),
    ]
    assert fill_free(layout, items, extras, SPEC) == {2: D(10), 3: D(24)}


def test_a_huge_quantity_stops_at_the_limit_of_containers() -> None:
    """One unit of 60 m³ a container; 600 units: 500 containers at most, 100 overflow — the work
    and the objects stop at the limit (review WP7: it opened 600)."""
    from app.modules.supply_planner.domain.composition import MAX_CONTAINERS

    layout = compose([Item(1, D(600), D(60), D(1), None)], SPEC)
    assert len(layout.containers) == MAX_CONTAINERS == 500
    assert layout.overflow == (Part(1, D(100)),)
    assert needed_containers([Item(1, D(600), D(60), D(1), None)], SPEC) == 500


def test_topping_up_never_pushes_a_line_of_the_draft_out() -> None:
    """Two containers of 10 m³; the draft's indivisible packages of 1, 6 and 5 m³ lie as 1 + 6
    and 5. The next window's package of 4 m³ is the most urgent: free room 3 + 5, it would fit
    the second — but laid again by urgency it goes first (4 + 1, then 6) and pushes the 5 out.
    So it is given back: nothing is taken (review WP7)."""
    from app.modules.supply_planner.domain.composition import top_up

    spec = Spec(D(10), D(1000))
    items = [
        Item(1, D(1), D(1), D(1), None, date(2027, 3, 8)),
        Item(2, D(1), D(6), D(1), None, date(2027, 3, 9)),
        Item(3, D(1), D(5), D(1), None, date(2027, 3, 10)),
    ]
    extras = [Item(4, D(1), D(4), D(1), None, date(2027, 3, 1))]
    assert [len(c.parts) for c in compose(items, spec, 2).containers] == [2, 1]
    assert top_up(items, extras, spec, 2) == {}


def test_topping_up_takes_what_keeps_the_layout() -> None:
    """The draft 72 units of 0.5 m³ (36 m³ of 60), next window 96 in multiples of 24: 48 taken —
    60 m³, no overflow."""
    from app.modules.supply_planner.domain.composition import top_up

    taken = top_up(
        [Item(1, D(72), D("0.5"), D(1), D(24), date(2027, 3, 8))],
        [Item(2, D(96), D("0.5"), D(1), D(24), date(2027, 3, 15))],
        SPEC,
        1,
    )
    assert taken == {2: D(48)}


def test_topping_up_takes_few_layouts_whatever_the_quantity(monkeypatch: object) -> None:
    """The review's case: the urgent 4 m³ that pushes the 5 out, and a less urgent product of a
    million units of 0.000004 m³ (4 m³) taken one unit at a time. Halving gives back the million
    in about 21 layouts (it made a million), and the 4 m³ after it; nothing of the draft moves."""
    import app.modules.supply_planner.domain.composition as composition_module
    from app.modules.supply_planner.domain.composition import top_up

    spec = Spec(D(10), D(1000))
    items = [
        Item(1, D(1), D(1), D(1), None, date(2027, 3, 8)),
        Item(2, D(1), D(6), D(1), None, date(2027, 3, 9)),
        Item(3, D(1), D(5), D(1), None, date(2027, 3, 10)),
    ]
    extras = [
        Item(4, D(1), D(4), D(1), None, date(2027, 3, 1)),
        Item(5, D(1000000), D("0.000004"), D("0.000001"), None, date(2027, 4, 1)),
    ]
    calls: list[int] = []
    real = composition_module.compose

    def counted(*args: object, **kwargs: object) -> object:
        calls.append(1)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(composition_module, "compose", counted)  # type: ignore[attr-defined]
    found = top_up(items, extras, spec, 2)
    assert len(calls) < 100
    assert 4 not in found  # the urgent 4 m³ would push the draft's 5 m³ out
    # Once the 4 m³ is out, part of the million units is taken back into the free room, as far
    # as the draft's own lines keep their places.
    assert found[5] > 0


def test_topping_up_makes_a_line_of_odd_quantity_whole() -> None:
    """The review's case (verify 2): two containers of 10 m³, the draft lies as 1 + 6 and 5 m³;
    the first line is product 1 — 1 m³ a unit, multiple 2, 1 unit here and 5 in the next window.
    Taking 3 makes it 4 (whole) and fills the first container to 10 m³: 4 + 6, then 5 — taken 3,
    the next window keeps 2 (it took 2: 3 and 3, neither whole, 9 m³)."""
    from app.modules.supply_planner.domain.composition import top_up

    spec = Spec(D(10), D(1000))
    items = [
        Item(1, D(1), D(1), D(1), D(2), date(2027, 3, 8)),
        Item(2, D(1), D(6), D(1), None, date(2027, 3, 9)),
        Item(3, D(1), D(5), D(1), None, date(2027, 3, 10)),
    ]
    extras = [Item(1, D(5), D(1), D(1), D(2), date(2027, 3, 8))]
    assert top_up(items, extras, spec, 2) == {1: D(3)}


def test_topping_up_cases_of_the_narrow_verify_3() -> None:
    """A full container of 10 m³ — product 1 (1 m³, multiple 2, one unit) and 9 m³: product 1
    cannot become whole (one more unit makes 11 m³) and product 2 has no room — nothing taken
    (the rest -1 % 2 = -1 kept a trial -1 and took a unit of product 2). A unit of 11 m³ never
    fits — not taken (only overflow was checked). No number of containers — nothing (the layout
    opened containers by itself)."""
    from app.modules.supply_planner.domain.composition import top_up

    spec = Spec(D(10), D(1000))
    full = [
        Item(1, D(1), D(1), D(1), D(2), date(2027, 3, 8)),
        Item(2, D(1), D(9), D(1), None, date(2027, 3, 9)),
    ]
    extras = [
        Item(1, D(5), D(1), D(1), D(2), date(2027, 3, 8)),
        Item(3, D(1), D(1), D(1), None, date(2027, 3, 20)),
    ]
    assert top_up(full, extras, spec, 1) == {}
    nine = [Item(2, D(1), D(9), D(1), None, date(2027, 3, 9))]
    assert top_up(nine, [Item(4, D(1), D(11), D(1), None, date(2027, 3, 1))], spec, 1) == {}
    assert top_up(nine, [Item(5, D(1), D(1), D(1), None, date(2027, 3, 1))], spec, None) == {}


def test_topping_up_keeps_its_invariants_on_random_layouts() -> None:
    """600 random drafts and next windows (seeded): whatever is taken, the merged lines lie in the
    same number of containers with no overflow and nothing too big; nothing more than the next
    window holds is taken; a line grown by what is taken is a whole number of multiples, or the
    next window's line was taken whole; nothing is taken when the draft already overflows."""
    import random

    from app.modules.supply_planner.domain.composition import top_up

    generator = random.Random(20261204)  # noqa: S311 — test data, not security
    exercised = 0
    spec = Spec(D(10), D(100))
    for _ in range(600):

        def item(product: int) -> Item:
            step = generator.choice([None, D(1), D(2), D(3)])
            return Item(
                product,
                D(generator.randint(1, 12)),
                D(generator.choice(["0.5", "1", "1.5", "2", "4", "11"])),
                D(generator.choice(["1", "5", "20"])),
                step,
                date(2027, 3, generator.randint(1, 28)),
            )

        items = [item(p) for p in generator.sample(range(1, 7), generator.randint(1, 3))]
        extras = [item(p) for p in generator.sample(range(1, 9), generator.randint(1, 3))]
        count = generator.randint(1, 4)
        taken = top_up(items, extras, spec, count)
        before = compose(items, spec, count)
        if before.overflow or before.too_big:
            assert taken == {}
            continue
        whole = {x.product: x for x in extras}
        own = {x.product: x for x in items}
        merged = [replace(x, quantity=x.quantity + taken.get(x.product, D(0))) for x in items]
        merged += [replace(whole[p], quantity=q) for p, q in taken.items() if p not in own]
        after = compose(merged, spec, count)
        assert not after.overflow and not after.too_big
        exercised += bool(taken)
        for product, quantity in taken.items():
            assert D(0) < quantity <= whole[product].quantity
            step = whole[product].multiple or D(1)
            line = (own[product].quantity if product in own else D(0)) + quantity
            assert line % step == 0 or quantity == whole[product].quantity
    assert exercised > 50  # the cases do take something, not only refuse

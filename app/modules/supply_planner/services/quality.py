"""The forecast quality report (WP6 slice 14; SUP-16, D-50, FQ01): an administrator's command,
no user screen. ``python -m app.cli sp-forecast-quality [--dates 6] [--step 4] [--out file.md]``.

Reference weeks go back from 26 weeks before the current week, ``--step`` weeks apart. Each case
is cut by business date (``domain.quality``). The report has the mandatory section "Limitations"
(D-50): for every input, whether it is restored on a past date exactly, approximately or not.
Metrics leaning on approximate inputs are marked. The report holds product codes and quantities —
the owner's data: it stays on the server or goes to the owner, never to an outside service.

A module not set up yields no case at all; the report then says which setting is missing (FQ01:
the first run on the owner's base came out empty with no word why).
"""

import argparse
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core import i18n, settings_store
from app.modules.supply_planner.domain import quality as domain
from app.modules.supply_planner.domain.cost import arrival_week
from app.modules.supply_planner.domain.demand import week_of
from app.modules.supply_planner.services import demand, needs, reference, sku, supply

HISTORY_YEARS: Final = 3
DEFAULT_LEAD_WEEKS: Final = 13
LANGUAGE: Final = "ru"  # the report is for the owner (AGENTS.md)


def setup_gaps(db: Session) -> list[str]:
    """The settings without which no case can be built, as report keys (admin guide, §5.1)."""
    gaps: list[str] = []
    if not any(m.in_module for m in reference.current_manufacturers(db)):
        gaps.append("gap_manufacturer")
    elif not sku.module_products(db):
        gaps.append("gap_products")
    if not sku.planning_warehouses(db):
        gaps.append("gap_warehouses")
    if "demand" not in catalog_read.document_classes(db).values():
        gaps.append("gap_demand")
    return gaps


def cases(db: Session, today: date, dates: int, step: int) -> list[domain.Case]:
    n = int(settings_store.current(db, "supply_planner.history_weeks"))
    basis = str(settings_store.current(db, "supply_planner.stock_basis"))
    last_reference = week_of(today) - timedelta(weeks=max(domain.HORIZONS))
    references = [last_reference - timedelta(weeks=step * k) for k in range(dates)]
    # History for the earliest reference date: N weeks before it, and never less than the years
    # seasonality is drawn from (review WP6: a fixed start left N = 156 without a case).
    first = min(references) - timedelta(weeks=max(n, 52 * HISTORY_YEARS))
    owners = {m.manufacturer_id: m for m in reference.current_manufacturers(db) if m.in_module}
    found: list[domain.Case] = []
    for product in sku.module_products(db):
        group = next(
            (
                m.name
                for m in owners.values()
                if product.brand_external_id in m.brand_external_ids
                or product.supplier_external_id in m.supplier_external_ids
            ),
            "—",
        )
        for warehouse in sku.planning_warehouses(db):
            # The same split of linked sales as the working forecast (D-18, D-50).
            linked = needs.one_off(db, product, warehouse, basis, today)
            history = demand.history(
                db, product, warehouse, first, week_of(today) - timedelta(weeks=1), linked
            )
            arrival = supply.earliest_arrival(db, product.id, warehouse.id, today)
            # The same "from the next Monday" rule as a_min of the working run (D-70): an
            # arrival on the very Monday is week 0, as in the run.
            lead = (
                arrival_week(arrival.day, week_of(today))
                if arrival.day is not None
                else DEFAULT_LEAD_WEEKS
            )
            params = sku.current_in_warehouses(db, product.id).get(warehouse.id)
            # Where the history really begins: the sales start, else the first sale ever — not
            # the first week of the window read (review WP6 verify).
            start = (params.sales_start if params else None) or demand.first_demand_day(
                db, product, warehouse
            )
            for ref in references:
                one = domain.case(
                    f"{product.code or product.external_id} / {warehouse.name}",
                    group,
                    history,
                    ref,
                    n,
                    lead,
                    start,
                )
                if one is not None:
                    found.append(one)
    return found


def _pct(value: Decimal | None) -> str:
    return "—" if value is None else f"{(value * 100).quantize(Decimal('0.1'))} %"


def _units(value: Decimal) -> Decimal:
    """Whole pieces: the sum of differences of mean-based forecasts has endless decimals (FQ01)."""
    return value.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def report(found: Sequence[domain.Case], today: date, n: int, gaps: Sequence[str] = ()) -> str:
    def t(key: str, **params: object) -> str:
        return i18n.translate(f"supply_planner.report.{key}", LANGUAGE, **params)

    marked = [c for c in found if c.unknown_availability]
    clean = [c for c in found if not c.unknown_availability]
    lines = [
        t("title"),
        "",
        t("head", today=today.isoformat(), n=n, cases=len(found), marked=len(marked)),
        "",
        # With no case the missing setting is the reason; with some cases (a sales start set by
        # hand builds one from empty weeks) it only makes them incomplete (review of Gate 5).
        *(
            [t("gaps" if not found else "gaps_partial", gaps="; ".join(t(g) for g in gaps)), ""]
            if gaps
            else []
        ),
        t("horizons"),
        "",
        t("horizons_header"),
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for horizon in domain.HORIZONS:
        for name, subset in (("set_all", found), ("set_clean", clean), ("set_marked", marked)):
            m = domain.metrics(subset, horizon)
            lines.append(
                f"| {t('weeks', n=horizon)} | {t(name)} | {m.cases} | {_pct(m.wape)} | "
                f"{_pct(m.bias)} | {_pct(m.naive_wape)} | {_pct(m.naive_bias)} |"
            )
    u = domain.under_forecast(found)
    lines += [
        "",
        t("under"),
        "",
        t("under_text", share=_pct(u.share), units=_units(u.units), percent=_pct(u.percent)),
        "",
        t("groups"),
        "",
        t("groups_header"),
        "|---|---:|---:|---:|",
    ]
    for group in sorted({c.group for c in found}):
        m = domain.metrics([c for c in found if c.group == group], 13)
        lines.append(f"| {group} | {m.cases} | {_pct(m.wape)} | {_pct(m.bias)} |")
    lines += ["", t("skus"), "", t("skus_header"), "|---|---:|---:|---:|"]
    for key in sorted({c.key for c in found}):
        subset = [c for c in found if c.key == key]
        m = domain.metrics(subset, 13)
        flag = " \u26a0" if any(c.unknown_availability for c in subset) else ""
        lines.append(f"| {key}{flag} | {m.cases} | {_pct(m.wape)} | {_pct(m.bias)} |")
    lines += [
        "",
        t("limits"),
        "",
        t("limits_header"),
        "|---|---|---|",
        *[t(f"limit{i}") for i in range(1, 6)],
        "",
        t("limits_note"),
    ]
    return "\n".join(lines) + "\n"


def main(
    rest: list[str],
    session: Callable[[], Session],
    today: date,
    out: Callable[[str], None] = print,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli sp-forecast-quality")
    parser.add_argument("--dates", type=int, default=6, choices=range(1, 53))
    parser.add_argument("--step", type=int, default=4, choices=range(1, 27))
    parser.add_argument("--out", default=None)
    args = parser.parse_args(rest)
    with session() as db:
        n = int(settings_store.current(db, "supply_planner.history_weeks"))
        text = report(cases(db, today, args.dates, args.step), today, n, setup_gaps(db))
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        out(f"Report written: {args.out}")
    else:
        out(text)
    return 0

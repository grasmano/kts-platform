"""Defaults instead of typing hundreds of products (owner 10.12.2026; D-73, slice 9): the product's
own value always wins; otherwise the only factory of its only manufacturer, the package from Erply
(length x width x height in mm, the gross weight — rule Q-27), the module's default reserve.
Expected values by hand."""

from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from app.catalog.read import ProductFacts
from app.modules.supply_planner.services import sku

D = Decimal


def facts(**values: Any) -> ProductFacts:
    base: dict[str, Any] = {
        "id": 1,
        "external_id": 1,
        "group_external_id": None,
        "code": "P1",
        "name": "Heater",
        "brand_external_id": 18,
        "supplier_external_id": None,
        "gross_weight": D("21.5"),
        "net_weight": D(20),
        "length": D(569),
        "width": D(451),
        "height": D(293),
        "volume": D(4200),
        "has_purchase_price": True,
        "reorder_multiple": None,
        "has_packages": False,
        "missing": False,
    }
    base.update(values)
    return ProductFacts(**base)


def own(**values: Any) -> Any:
    base: dict[str, Any] = {"factory_id": None, "pack_volume_m3": None, "pack_weight_kg": None}
    base.update(values)
    return SimpleNamespace(**base)


def test_the_erply_package_is_the_box_in_mm_and_its_gross_weight() -> None:
    # 569 x 451 x 293 = 75 189 367 mm³ = 0.075189367 m³; Erply's "volume" 4200 is not used.
    assert sku.erply_package(facts()) == (D("0.075189367"), D("21.5"))


def test_a_missing_or_zero_side_or_weight_is_no_data() -> None:
    assert sku.erply_package(facts(height=D(0))) == (None, D("21.5"))
    assert sku.erply_package(facts(width=None)) == (None, D("21.5"))
    # The net weight never stands in for the gross one.
    assert sku.erply_package(facts(gross_weight=D(0))) == (D("0.075189367"), None)
    # Erply's own volume alone gives nothing: its unit is unknown.
    assert sku.erply_package(facts(length=None, width=None, height=None)) == (None, D("21.5"))
    assert sku.erply_package(None) == (None, None)


def test_defaults_stand_in_only_where_the_product_has_nothing() -> None:
    found = sku.effective(own(), facts(), 7)
    assert (found.factory_id, found.factory_source) == (7, "default")
    assert (found.volume, found.volume_source) == (D("0.075189367"), "erply")
    assert (found.weight, found.weight_source) == (D("21.5"), "erply")
    assert found.package_assumed and found.package_class == "erply"


def test_the_products_own_value_always_wins_each_on_its_own() -> None:
    found = sku.effective(own(factory_id=3, pack_volume_m3=D("0.134")), facts(), 7)
    assert (found.factory_id, found.factory_source) == (3, "product")
    assert (found.volume, found.volume_source) == (D("0.134"), "product")
    # The weight is still Erply's: the package rests on Q-27.
    assert (found.weight, found.weight_source) == (D("21.5"), "erply")
    assert found.package_assumed and found.package_class == "erply"
    both = sku.effective(own(pack_volume_m3=D("0.134"), pack_weight_kg=D(30)), facts(), None)
    assert not both.package_assumed and both.package_class == "product"


def test_nothing_anywhere_is_no_data() -> None:
    found = sku.effective(None, facts(gross_weight=None, length=None), None)
    assert (found.factory_id, found.factory_source) == (None, "none")
    assert (found.volume_source, found.weight_source) == ("none", "none")
    assert not found.package_assumed and found.package_class == "none"
    # One of the two missing: the line has no package.
    half = sku.effective(None, facts(gross_weight=None), None)
    assert half.package_class == "none"


def test_the_default_reserve_comes_from_the_settings() -> None:
    weeks = {
        "supply_planner.default_reserve_kind": "weeks",
        "supply_planner.default_reserve_value": 2,
    }
    assert sku.default_reserve(weeks) == ("weeks", D(2))
    off = {"supply_planner.default_reserve_kind": "none", "supply_planner.default_reserve_value": 5}
    assert sku.default_reserve(off) is None


def test_the_products_own_reserve_wins_over_the_default() -> None:
    mine: Any = SimpleNamespace(reserve_kind="units", reserve_value=D(40))
    assert sku.reserve_of(mine, ("weeks", D(2))) == sku.EffectiveReserve("units", D(40), "product")
    unset: Any = SimpleNamespace(reserve_kind=None, reserve_value=None)
    assert sku.reserve_of(unset, ("weeks", D(2))) == sku.EffectiveReserve("weeks", D(2), "setting")
    assert sku.reserve_of(None, ("weeks", D(2))) == sku.EffectiveReserve("weeks", D(2), "setting")
    assert sku.reserve_of(None, None) == sku.EffectiveReserve(None, None, "none")

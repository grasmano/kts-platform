"""Exact storage of money and measures (R002, D03), now in PostgreSQL ``NUMERIC``."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Column, Engine, Integer, MetaData, Table, insert, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import StatementError

from app.modules.logistics_audit.db_types import Measure, Money, UTCDateTime

metadata = MetaData()
samples = Table(
    "samples",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("amount", Money()),
    Column("weight", Measure()),
    Column("at", UTCDateTime()),
    prefixes=["TEMPORARY"],
)


@pytest.fixture
def conn(migrated_engine: Engine) -> Iterator[Connection]:
    """A temporary table in one transaction, rolled back at the end."""
    with migrated_engine.connect() as connection:
        transaction = connection.begin()
        metadata.create_all(connection)
        yield connection
        transaction.rollback()


def roundtrip(conn: Connection, **values: Any) -> Any:
    conn.execute(insert(samples).values(id=1, **values))
    return conn.execute(select(samples)).one()


def test_d03_six_decimal_weight_survives_exactly(conn: Connection) -> None:
    # A volumetric weight as it appears in the product master.
    row = roundtrip(conn, weight=Decimal("15.359575"))
    assert row.weight == Decimal("15.359575")
    assert isinstance(row.weight, Decimal)


def test_r002_money_survives_exactly(conn: Connection) -> None:
    row = roundtrip(conn, amount=Decimal("16936.07"))
    assert row.amount == Decimal("16936.07")


def test_r002_trailing_zeros_are_not_extra_precision(conn: Connection) -> None:
    row = roundtrip(conn, weight=Decimal("15.3595750"))
    assert row.weight == Decimal("15.359575")


def test_r002_float_is_refused(conn: Connection) -> None:
    with pytest.raises(StatementError, match="expected Decimal"):
        roundtrip(conn, amount=17.35)


def test_r002_extra_fraction_digits_are_refused_not_rounded(conn: Connection) -> None:
    with pytest.raises(StatementError, match="fractional digits"):
        roundtrip(conn, amount=Decimal("17.345"))


def test_r002_value_beyond_precision_is_refused(conn: Connection) -> None:
    with pytest.raises(StatementError, match="precision"):
        roundtrip(conn, amount=Decimal("10000000000.00"))


def test_negative_amounts_are_stored(conn: Connection) -> None:
    # Credit notes and corrections carry negative amounts.
    row = roundtrip(conn, amount=Decimal("-18.27"))
    assert row.amount == Decimal("-18.27")


def test_timestamps_come_back_as_utc(conn: Connection) -> None:
    warsaw_summer = timezone(timedelta(hours=2))
    row = roundtrip(conn, at=datetime(2026, 8, 31, 12, 0, tzinfo=warsaw_summer))
    assert row.at == datetime(2026, 8, 31, 10, 0, tzinfo=UTC)


def test_naive_timestamps_are_refused(conn: Connection) -> None:
    with pytest.raises(StatementError, match="timezone-aware"):
        roundtrip(conn, at=datetime(2026, 8, 31, 12, 0))

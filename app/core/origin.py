"""The origin class of a value set by a person (D-61): set on purpose ("manual"), or confirmed by
KTS ("confirmed"). A confirmation names who in KTS confirmed the value and on what date, apart from
who saved it and when (D-49); without both it is refused, never stored as a confirmation.
"""

from dataclasses import dataclass
from datetime import date
from typing import Final, Protocol

ORIGINS: Final = ("manual", "confirmed")


class InvalidOrigin(ValueError):
    """The origin is not one of the classes, or a confirmation lacks who or when."""


class HasOrigin(Protocol):
    origin: str
    confirmed_by: str | None
    confirmed_on: date | None


@dataclass(frozen=True)
class Origin:
    kind: str
    confirmed_by: str | None = None
    confirmed_on: date | None = None

    def __post_init__(self) -> None:
        if self.kind not in ORIGINS:
            raise InvalidOrigin(self.kind)
        if self.kind == "confirmed":
            if not (self.confirmed_by or "").strip() or self.confirmed_on is None:
                raise InvalidOrigin("confirmation")
        elif self.confirmed_by is not None or self.confirmed_on is not None:
            # A manual setting carries no confirmation: it is never shown as one.
            raise InvalidOrigin("manual")

    @classmethod
    def parse(cls, kind: str, confirmed_by: str, confirmed_on: str, today: date) -> "Origin":
        """From form fields: empty fields are absent; a confirmation date may not be in the
        future (it records an event that happened)."""
        who = confirmed_by.strip() or None
        try:
            when = date.fromisoformat(confirmed_on) if confirmed_on.strip() else None
        except ValueError:
            raise InvalidOrigin("date") from None
        if when is not None and when > today:
            raise InvalidOrigin("future")
        if kind == "manual":
            return cls(kind)
        return cls(kind, who, when)

    def same_as(self, row: HasOrigin) -> bool:
        return (
            row.origin == self.kind
            and row.confirmed_by == self.confirmed_by
            and row.confirmed_on == self.confirmed_on
        )

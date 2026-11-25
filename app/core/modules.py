"""Module registry for the shell navigation.

The core knows nothing about the modules themselves (D-06): the composition root
(``app.main``) registers each module's entry. A module that is not yet delivered is shown as
"in development" without a link.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ModuleEntry:
    key: str
    title_key: str
    path: str
    available: bool

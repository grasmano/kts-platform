"""Module registry for the shell navigation.

The core knows nothing about the modules themselves (D-06): the composition root
(``app.main``) registers each module's entry. A module that is not yet delivered is shown as
"in development" without a link.
"""

from collections.abc import Callable
from dataclasses import dataclass

# The module's own screens for the side menu of its pages: (path, text key) of those the
# permissions open.
SideMenu = Callable[[frozenset[str]], list[tuple[str, str]]]


@dataclass(frozen=True)
class ModuleEntry:
    key: str
    title_key: str
    path: str
    available: bool
    # The side menu of the module's pages (owner, UAT of Gate 5: main sections on top, the
    # section's screens on the left). None: the module's pages have none.
    side_menu: SideMenu | None = None

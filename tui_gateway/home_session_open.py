"""The session the apps open by default (``session.most_recent``): the home session, when on.

With ``home_session.enabled`` the desktop, web and mobile apps open the profile's home session
(gateway/session_home/) rather than the conversation used last. The home session is the session that
became home last (``home_session:history``, gateway/session_home/history.py: ``/new`` and ``/resume``
move it) in that profile's own store, at its compression tip; before any is recorded, the newest row
keyed by the profile's home key.
"""
from __future__ import annotations

from typing import Any, Callable

from gateway.session_home.history import current_root, root_of
from gateway.session_home.settings import enabled_home_keys
from persistence_assembly import open_long_read


def home_rows(persistence: Any, listing_rows: Callable[..., list]) -> list:
    """The home session's listing row (zero or one) in *persistence*, through *listing_rows*
    (``methods_session.listing_rows``: tips projected, newest first). Reads nothing with the switch off."""
    for key in enabled_home_keys():
        rows = listing_rows(persistence, 50, session_key=key)
        if not rows:
            continue
        with open_long_read(persistence) as reader:
            current = current_root(reader)
            picked = [row for row in rows if current and root_of(reader, row['id']) == current]
        return (picked or rows)[:1]
    return []

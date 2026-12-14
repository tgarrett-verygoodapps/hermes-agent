"""The session the apps open by default (``session.most_recent``): the home session, when on.

With ``home_session.enabled`` the desktop, web and mobile apps open the profile's home session
(gateway/session_home.py, gateway/session_home_app.py) rather than the conversation used last.
The home session is the live row keyed by the profile's home key in that profile's own store, at
its compression tip.
"""
from __future__ import annotations

from typing import Any, Callable


def home_rows(persistence: Any, listing_rows: Callable[..., list]) -> list:
    """The home session's listing row (zero or one) in *persistence*, through *listing_rows*
    (``methods_session._listing_rows``: tips projected, newest first)."""
    from gateway.session_home import enabled_home_keys
    return [row for key in enabled_home_keys() for row in listing_rows(persistence, 1, session_key=key)][:1]

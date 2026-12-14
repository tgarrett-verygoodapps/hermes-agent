"""Which sessions have been the home session: what ``/resume`` lists on the home session.

The home pointer is the routing entry of the profile's home key. Every time that entry comes to
name a session (its first principal DM, ``/new``, ``/resume``, a restart restoring it) the session
store announces the route (``SessionStore._announce_route``), and :func:`record` keeps the
conversation in the profile's ``state_meta`` as ``home_session:history:<root>`` -> when it last
became home. ``<root>`` is the root of the session's compression lineage, so a compacted home
session stays one entry and the listing projects it to its tip. Per-surface sessions, trigger runs
and the apps' own sessions are never routed by the home key, so they never appear.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from gateway.session_home.settings import is_home_key

logger = logging.getLogger(__name__)

_PREFIX = 'home_session:history:'


def root_of(persistence: Any, session_id: str) -> str:
    """The root of *session_id*'s compression lineage (itself when nothing compacted it)."""
    lineage = persistence.lineage.lineage(session_id)
    return lineage[0] if lineage else session_id


def record(store: Any, session_key: str, session_id: str) -> None:
    """*session_id* is now the home session of *session_key*'s profile (a no-op for any other key).
    Best effort: a failed write leaves the pointer moved and only the listing short of it."""
    if not session_id or not is_home_key(session_key):
        return
    try:
        persistence = store._persistence_for_key(session_key)
        if persistence is not None:
            persistence.state_meta.set(_PREFIX + root_of(persistence, session_id), f'{time.time():.6f}')
    except Exception:  # health: allow BLE001 -- bookkeeping only: the pointer already moved
        logger.warning('could not record %s as the home session of %s', session_id, session_key, exc_info=True)


def became_home(persistence: Any) -> dict[str, float]:
    """Lineage root -> when it last became the home session, for every session that has been one."""
    found: dict[str, float] = {}
    for entry in persistence.state_meta.list_prefix(_PREFIX):
        try:
            found[entry.key[len(_PREFIX):]] = float(entry.value)
        except ValueError:
            continue
    return found


def has_been_home(persistence: Any, session_id: str) -> bool:
    return root_of(persistence, session_id) in became_home(persistence)


def current_root(persistence: Any) -> str | None:
    """The lineage root that became the home session last: the one the pointer names now."""
    became = became_home(persistence)
    return max(became, key=became.__getitem__) if became else None


def only_home(persistence: Any, rows: list[dict]) -> list[dict]:
    """The listing *rows* (compression tips) whose sessions have been the home session."""
    became = became_home(persistence)
    return [row for row in rows if row.get('id') and root_of(persistence, str(row['id'])) in became]

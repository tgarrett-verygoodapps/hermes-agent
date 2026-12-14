"""The principal's activity on each surface of the home session.

For every surface the principal sends an input from, the gateway records when it last did and
whether that surface can take a message the principal didn't ask for (a messaging DM always can; an
app only while it reports that it can alert). The response-target policy reads these facts
(``gateway.session_home_policy.Surface``); the trigger rules (the most recently active surface) need
them across restarts, so they live in the profile's ``state_meta``, one key per surface:

``home_session:activity:<surface id>`` -> ``{"platform": ..., "last_input_at": <epoch s>, "unprompted": bool}``
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)

PREFIX = 'home_session:activity:'


@dataclass(frozen=True)
class Activity:
    platform: str
    last_input_at: float
    unprompted: bool


def _decode(raw: Optional[str]) -> Optional[Activity]:
    try:
        data = json.loads(raw) if raw else {}
        return Activity(platform=str(data['platform']), last_input_at=float(data['last_input_at']),
                        unprompted=bool(data['unprompted']))
    except (TypeError, ValueError, KeyError):
        return None


def record_input(state_meta: Any, platform: str, surface: str, at: float, unprompted: bool) -> None:
    """The principal sent an input from *surface* at *at*. An older input never moves the time back."""
    key = PREFIX + surface
    try:
        known = _decode(state_meta.get(key))
        if known is not None and known.last_input_at > at:
            at = known.last_input_at
        state_meta.set(key, json.dumps({'platform': platform, 'last_input_at': at, 'unprompted': bool(unprompted)},
                                       sort_keys=True))
    except Exception:  # health: allow BLE001 -- bookkeeping only: a failed write must not fail the turn
        logger.warning('Could not record home-session activity for %s', surface, exc_info=True)


def read_activity(state_meta: Any) -> dict[str, Activity]:
    """Every surface the principal has sent an input from, by surface id."""
    try:
        entries = state_meta.list_prefix(PREFIX)
    except Exception:  # health: allow BLE001 -- unreadable bookkeeping reads as no activity
        logger.warning('Could not read home-session activity', exc_info=True)
        return {}
    found = {entry.key[len(PREFIX):]: _decode(entry.value) for entry in entries}
    return {surface: activity for surface, activity in found.items() if activity is not None}

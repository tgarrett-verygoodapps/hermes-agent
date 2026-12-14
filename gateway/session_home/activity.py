"""The principal's activity on each surface of the home session.

For every surface the principal sends an input from, the gateway records when it last did and
whether that surface can take a message the principal didn't ask for (a messaging DM always can; an
app only while it reports that it can alert). The response-target policy reads these facts
(``gateway.session_home.policy.SurfaceState``); the trigger rules (the most recently active surface)
need them across restarts, so they live in the profile's ``state_meta``, one key per surface:

``home_session:activity:<surface id>`` -> ``{"platform": ..., "last_input_at": <epoch s>, "unprompted": bool}``
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

from gateway.session_home.folded import turn_inputs
from gateway.session_home.surface import app_surface_of, source_surface, surface_for_client
from gateway.session_persistence import authority_persistence
from gateway.session_presence import viewers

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


def authority_activity(authority: Any) -> dict[str, Activity]:
    """:func:`read_activity` of *authority*'s profile."""
    return read_activity(authority_persistence(authority).state_meta)


def viewer_surfaces(authority: Any, session_id: str) -> dict[str, bool]:
    """App surface -> whether one of its viewers attached to *session_id* can alert."""
    found: dict[str, bool] = {}
    for viewer in viewers(authority, session_id):
        surface = surface_for_client(viewer)
        found[surface] = found.get(surface, False) or viewer.get('can_alert') is True
    return found


def _arrived_at(event: Any) -> float:
    folded = getattr(event, '_home_folded_at', None)
    if isinstance(folded, float):
        return folded
    stamp = getattr(event, 'timestamp', None)
    return stamp.timestamp() if hasattr(stamp, 'timestamp') else time.time()


async def record_activity(authority: Any, session_id: str, event: Any) -> None:
    """Record, per surface, the principal inputs this home turn took in."""
    inputs = [(found, inp) for inp in turn_inputs(event) if (found := source_surface(inp.source)) is not None]
    if not inputs:
        return
    apps = viewer_surfaces(authority, session_id)
    state_meta = authority_persistence(authority).state_meta

    def write() -> None:
        for surface, inp in inputs:
            unprompted = apps.get(surface.id, False) if app_surface_of(inp.source) else True
            record_input(state_meta, surface.platform, surface.id, _arrived_at(inp), unprompted)
    await asyncio.to_thread(write)

"""The home session's queued triggers follow it when ``/new`` resets it.

``/new`` interrupts the running turn and starts a fresh home session on the same home key. A trigger
queued behind that turn is owed to the home session, not to the conversation that ended: left in
place, the drain would start it on the old conversation the moment the interrupt frees the lane, and
the reset would interrupt it in turn. So the queued triggers are taken out before the interrupt
(:func:`take_queued_triggers`) and queued again on whatever conversation holds the home key after the
reset (:func:`requeue_triggers`), as ``gateway.session_automation.move_route_wakes`` moves route
wakes. A retried fire still dedupes: the request id is kept.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from functools import partial
from typing import Any, Mapping

from gateway.session_authorities import active_authority
from gateway.session_authority import LiveSession, admission_row
from gateway.session_contract import SessionActor, SessionRef
from gateway.session_detached import lane_source
from gateway.session_home.settings import is_home_key
from gateway.session_home.trigger import is_trigger_identity
from gateway.session_persistence import authority_persistence
from gateway.session_runtime_workers import tracked_write
from persistence.core.errors import AuthorityRefusal


def _ref(authority: Any, session_key: str) -> Any:
    entry = authority.runner.session_store.lookup_by_session_key(session_key)
    return None if entry is None else SessionRef(authority.profile_id, authority.logical_owner(entry.session_id))


def _actor(authority: Any) -> SessionActor:
    return SessionActor('messaging-control', authority.profile_id, frozenset({'session:submit', 'session:control'}),
                        'reset')


async def take_queued_triggers(runner: Any, session_key: str) -> tuple[Any, list]:
    """Cancel the home session's queued triggers before ``/new`` interrupts its turn: ``(the old
    conversation's live source, the cancelled rows)``; nothing off the home key."""
    authority = active_authority(runner) if is_home_key(session_key) else None
    if authority is None:
        return None, []
    old = _ref(authority, session_key)
    if old is None or old.session_id not in authority.sessions:
        return None, []
    rows = await asyncio.to_thread(authority_persistence(authority).admissions.list, session_id=old.session_id)
    taken = []
    for row in rows:
        descriptor = row.payload.get('local_automation_v1')
        if (row.status != 'queued' or not isinstance(descriptor, Mapping) or descriptor.get('route') != session_key
                or not is_trigger_identity(row.request_id)):
            continue
        try:
            await authority.cancel_queued(_actor(authority), old, row.admission_id)
        except AuthorityRefusal:
            continue  # claimed meanwhile: it runs where it is
        taken.append(row)
    return authority.sessions[old.session_id].source, taken


async def requeue_triggers(runner: Any, session_key: str, taken: tuple[Any, list]) -> None:
    """Queue the triggers :func:`take_queued_triggers` took on the conversation that holds the home key
    now (the fresh one; the old one if the reset did not happen)."""
    source, rows = taken
    authority = active_authority(runner) if rows else None
    if authority is None:
        return
    entry = authority.runner.session_store.lookup_by_session_key(session_key)
    if entry is None:
        return
    new = SessionRef(authority.profile_id, authority.logical_owner(entry.session_id))
    authority.sessions.setdefault(new.session_id, LiveSession(lane_source(source), session_key))
    store = authority_persistence(authority)
    for row in rows:
        payload = deepcopy(row.payload)
        payload['local_automation_v1'].update(owner=new.session_id, target=entry.session_id)
        await tracked_write(authority, lambda row=row, payload=payload: admission_row(store.admissions.admit(
            epoch=authority.epoch, principal_id=row.principal_id, session_id=new.session_id,
            request_id=row.request_id, payload=payload, gate=authority.gate_refusal())[0]),
            then=partial(authority._admitted, new, None), ordered=True, after=partial(authority._schedule_admitted, new))

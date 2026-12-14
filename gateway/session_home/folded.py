"""The inputs a home-session turn took in: its opening input, then any a steer or redirect folded in.

A reply answers the latest input the principal sent, so the turn keeps every input it took in, in
order: :func:`note_folded_input` records one on the running event chain once it joined, and
:func:`stage_folded_input` stages its source for the mid-turn user message the agent builds from it
(withdrawn with :func:`withdraw_folded_input` when the verb refuses).
"""
from __future__ import annotations

import time
from typing import Any, Optional

from agent.message_labels import stage_input_source, surface_source, withdraw_input_source
from gateway.session_home.settings import is_home_key
from gateway.session_home.surface import source_surface
from gateway.session_home.trigger import unprompted_source


def input_record(event: Any) -> Optional[dict[str, Any]]:
    """The source record of a principal's input *event*, else None."""
    found = source_surface(getattr(event, 'source', None))
    return None if found is None else surface_source(found.platform, found.id)


def stage_folded_input(session_key: Any, agent: Any, event: Any) -> Optional[dict[str, Any]]:
    """Before *event*'s text is steered into (or redirects) the running home turn: stage its source
    for the mid-turn message the agent builds from it. Returns what was staged, for
    :func:`withdraw_folded_input` when the verb refuses."""
    record = input_record(event) if is_home_key(session_key) and agent is not None else None
    if record is not None:
        stage_input_source(agent, record)
    return record


def withdraw_folded_input(agent: Any, staged: Optional[dict[str, Any]]) -> None:
    if staged is not None and agent is not None:
        withdraw_input_source(agent, staged)


def note_folded_input(session_key: Any, running: Any, event: Any) -> None:
    """*event* joined the running home turn: its reply now answers *event* too. Recorded on every
    event the running one was rewritten from, so the execution's own event sees it."""
    if not is_home_key(session_key) or running is None or running is event:
        return
    event._home_folded_at = time.time()
    node = running
    while node is not None:
        node._home_folded = [*getattr(node, '_home_folded', ()), event]
        node = getattr(node, '_rewritten_from', None)


def turn_inputs(event: Any) -> list[Any]:
    """The principal inputs a turn took in, in order: its opening input, then each folded one."""
    opener = [] if getattr(event, 'internal', False) else [event]
    return [*opener, *getattr(event, '_home_folded', ())]


def turn_records(event: Any) -> list[dict[str, Any]]:
    """The source records of every input a turn took in, in order: an unprompted opener's (a trigger,
    a background result) first, then each principal input's."""
    opener = unprompted_source(event) if getattr(event, 'internal', False) else None
    records = [] if opener is None else [opener]
    return records + [record for inp in turn_inputs(event) if (record := input_record(inp)) is not None]

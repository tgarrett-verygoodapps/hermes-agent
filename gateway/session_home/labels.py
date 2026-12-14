"""Source and response-target labels for home-session turns (records and rendering:
:mod:`agent.message_labels`).

A turn on the home key records its input's source on the persisted user message and arms the
response target the turn's final assistant message records (provisional: the delivery records the
target the reply actually reached over it). Any other key records nothing, so with the switch off
the stored messages and the model request are exactly as before.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from agent.message_labels import INPUT_SOURCE, silent_target, start_turn_labels, surface_source, surface_target
from gateway.session_home.settings import is_home_key
from gateway.session_home.surface import source_surface
from gateway.session_home.turn import bind_agent


def arm_turn_labels(agent: Any, session_key: Optional[str], source: Any,
                    display_metadata: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """Arm *agent*'s response target for this turn and return the user message's display metadata
    with the input's source added. Off the home key: no target, metadata returned unchanged."""
    found = source_surface(source) if is_home_key(session_key) else None
    if found is None:
        start_turn_labels(agent, None)
        return dict(display_metadata) if display_metadata else None
    # A source the input's own preparation already recorded (a voice note: session_home.media; a
    # trigger: session_home.trigger) stands.
    recorded = (display_metadata or {}).get(INPUT_SOURCE)
    # A trigger's output has no asking surface: nothing is sent until the delivery says where it went.
    unprompted = isinstance(recorded, Mapping) and recorded.get("kind") == "trigger"
    start_turn_labels(agent, silent_target() if unprompted else surface_target(found.platform, found.id))
    bind_agent(agent, session_key, found)
    return {**(display_metadata or {}), INPUT_SOURCE: recorded or surface_source(found.platform, found.id)}

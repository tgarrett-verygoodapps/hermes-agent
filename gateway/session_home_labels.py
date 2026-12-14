"""Source and response-target labels for home-session turns (records and rendering:
:mod:`agent.message_labels`).

A turn on the home key records its input's source on the persisted user message and arms the
response target the turn's final assistant message records. Until a response-target policy picks
otherwise, a reply goes back to the surface that asked, chosen by the policy. Any other key records
nothing, so with the switch off the stored messages and the model request are exactly as before.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from agent.message_labels import INPUT_SOURCE, silent_target, start_turn_labels, surface_source, surface_target
from gateway.session_home import is_home_key


def surface_id(source: Any) -> Optional[str]:
    """The surface id of a messaging *source*: ``"<platform>:<chat id>"``. A thread inside the
    principal's DM is the same surface (replies still go back to the thread)."""
    platform = getattr(getattr(source, "platform", None), "value", None)
    chat_id = getattr(source, "chat_id", None)
    if not isinstance(platform, str) or chat_id in (None, ""):
        return None
    return f"{platform}:{chat_id}"


def turn_surface(source: Any) -> Optional[tuple[str, str, Optional[list[str]]]]:
    """``(platform, surface id, context lines)`` of the surface a home-session input came from.
    The context lines are None for a messaging chat (the session context renders them)."""
    from gateway.session_home_app import app_surface_record
    if (app := app_surface_record(source)) is not None:
        return app
    surface = surface_id(source)
    return None if surface is None else (source.platform.value, surface, None)


def arm_turn_labels(agent: Any, session_key: Optional[str], source: Any,
                    display_metadata: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """Arm *agent*'s response target for this turn and return the user message's display metadata
    with the input's source added. Off the home key: no target, metadata returned unchanged."""
    found = turn_surface(source) if is_home_key(session_key) else None
    if found is None:
        start_turn_labels(agent, None)
        return dict(display_metadata) if display_metadata else None
    platform, surface, _lines = found
    # A source the input's own preparation already recorded (a voice note: session_home_media; a
    # trigger: session_home_trigger) stands.
    recorded = (display_metadata or {}).get(INPUT_SOURCE)
    # Provisional: the delivery records the target the reply actually reached over it. A trigger's
    # output has no asking surface: nothing is sent until the delivery says where it went.
    unprompted = isinstance(recorded, Mapping) and recorded.get("kind") == "trigger"
    start_turn_labels(agent, silent_target() if unprompted else surface_target(platform, surface))
    from gateway.session_home_delivery import bind_agent
    bind_agent(agent, session_key, (platform, surface))
    return {**(display_metadata or {}), INPUT_SOURCE: recorded or surface_source(platform, surface)}

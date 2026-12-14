"""The agent's own choice of response target on the home session (verygoodapps/hermes-dev#8).

A home-session turn gets the ``home_session`` toolset (``set_response_target``,
:mod:`tools.response_target_tool`) on top of its usual ones (:func:`home_turn_toolsets`); no other
session does, so with the switch off, or off the home key, ``tools[]`` and the system prompt are
untouched. The toolset is the same on every surface, so the home session's cached prefix survives a
surface switch.

Each turn the agent may name only a surface the home session already uses (:func:`arm_turn_surfaces`):
one the activity store has heard the principal on, the home channel, and the surface of the input
being answered. The choice is armed on the agent (``agent.message_labels.choose_response_target``);
after the turn ``gateway.session_home_delivery`` hands it to the policy as the agent's target, which
wins while that surface can take the reply and otherwise gives way to the policy's own answer.
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from gateway.session_home import is_home_key, settings_for

logger = logging.getLogger(__name__)

HOME_TOOLSET = "home_session"


def home_turn_toolsets(session_key: Optional[str], enabled: Optional[Sequence[str]]) -> Any:
    """*enabled* plus the ``home_session`` toolset on a home-session turn; *enabled* as is otherwise
    (None, "every toolset", is left alone: the profile check keeps the tool out of it when the switch
    is off)."""
    if enabled is None or not is_home_key(session_key) or settings_for(session_key) is None:
        return enabled
    return list(enabled) if HOME_TOOLSET in enabled else [*enabled, HOME_TOOLSET]


def turn_surfaces(authority: Any, session_key: Optional[str], current: Optional[tuple[str, str]]) -> dict[str, str]:
    """surface id -> platform of every surface a home turn's reply may be sent to by the agent's choice."""
    from gateway.session_home_activity import read_activity
    from gateway.session_home_delivery import _home_channel_route
    from gateway.session_persistence import authority_persistence
    found = {surface: activity.platform
             for surface, activity in read_activity(authority_persistence(authority).state_meta).items()}
    settings = settings_for(session_key)
    channel = _home_channel_route(authority, settings) if settings is not None else None
    if channel is not None:
        found.setdefault(channel[1], channel[0])
    if current is not None:
        found.setdefault(current[1], current[0])
    return found


def arm_turn_surfaces(agent: Any, authority: Any, session_key: Optional[str], current: Optional[tuple[str, str]]) -> None:
    """Let *agent* name, this turn, any surface the home session uses (:func:`turn_surfaces`)."""
    from agent.message_labels import arm_visible_surfaces
    try:
        surfaces = turn_surfaces(authority, session_key, current)
    except Exception:  # health: allow BLE001 -- the turn runs; the agent can only name the asking surface
        logger.warning('Could not list the home session surfaces', exc_info=True)
        surfaces = {current[1]: current[0]} if current is not None else {}
    arm_visible_surfaces(agent, surfaces)

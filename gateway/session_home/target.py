"""The agent's own choice of response target on the home session.

A home-session turn gets the ``home_session`` toolset (``set_response_target``,
:mod:`tools.response_target_tool`) on top of its usual ones (:func:`home_turn_toolsets`); no other
session does, so with the switch off, or off the home key, ``tools[]`` and the system prompt are
untouched. The toolset is the same on every surface, so the home session's cached prefix survives a
surface switch.

Each turn the agent may name only a surface the home session already uses (:func:`arm_turn_surfaces`):
one the activity store has heard the principal on, the home channel, and the surface of the input
being answered. The choice is armed on the agent (``agent.message_labels.choose_response_target``);
after the turn ``gateway.session_home.delivery`` hands it to the policy as the agent's target, which
wins while that surface can take the reply and otherwise gives way to the policy's own answer.
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from agent.message_labels import arm_visible_surfaces
from gateway.session_home.activity import authority_activity
from gateway.session_home.routes import home_channel_route
from gateway.session_home.settings import is_home_key, settings_for
from gateway.session_home.surface import Surface
from tools.toolsets import HOME_SESSION_TOOLSET

logger = logging.getLogger(__name__)


def home_turn_toolsets(session_key: Optional[str], enabled: Optional[Sequence[str]]) -> Any:
    """*enabled* plus the ``home_session`` toolset on a home-session turn (None, every toolset, becomes
    ``all`` plus it: no unrestricted selection carries it); *enabled* as is otherwise."""
    if not is_home_key(session_key) or settings_for(session_key) is None:
        return enabled
    if enabled is None:
        return ["all", HOME_SESSION_TOOLSET]
    return list(enabled) if HOME_SESSION_TOOLSET in enabled else [*enabled, HOME_SESSION_TOOLSET]


def turn_surfaces(authority: Any, session_key: Optional[str], current: Optional[Surface]) -> dict[str, str]:
    """surface id -> platform of every surface a home turn's reply may be sent to by the agent's choice."""
    found = {surface: activity.platform for surface, activity in authority_activity(authority).items()}
    settings = settings_for(session_key)
    channel = home_channel_route(authority, settings) if settings is not None else None
    if channel is not None:
        found.setdefault(channel.surface.id, channel.surface.platform)
    if current is not None:
        found.setdefault(current.id, current.platform)
    return found


def arm_turn_surfaces(agent: Any, authority: Any, session_key: Optional[str], current: Optional[Surface]) -> None:
    """Let *agent* name, this turn, any surface the home session uses (:func:`turn_surfaces`)."""
    try:
        surfaces = turn_surfaces(authority, session_key, current)
    except Exception:  # health: allow BLE001 -- the turn runs; the agent can only name the asking surface
        logger.warning('Could not list the home session surfaces', exc_info=True)
        surfaces = {current.id: current.platform} if current is not None else {}
    arm_visible_surfaces(agent, surfaces)

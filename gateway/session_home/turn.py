"""The home-session turn an execution runs (bound for the turn by ``execute_admission``), and the replies
the drain owes once their turns settle.

The delivery reads the agent that ran it (its chosen target) once the turn settled.
"""
from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any, Optional

from gateway.session_home.settings import is_home_key
from gateway.session_home.surface import Surface
from gateway.session_home.target import arm_turn_surfaces


@dataclass
class HomeTurn:
    authority: Any
    ref: Any
    agent: Any = None


home_turn: ContextVar[Optional[HomeTurn]] = ContextVar('home_turn', default=None)


def home_replies(authority: Any) -> dict[str, Any]:
    """admission -> the delivery plan (``gateway.session_home.delivery.HomeReply``) the drain delivers
    for it once it settled."""
    found = getattr(authority, 'home_replies', None)
    if found is None:
        found = authority.home_replies = {}
    return found


def open_turn(authority: Any, live: Any, ref: Any) -> Optional[Token]:
    """Bind a :class:`HomeTurn` when *live* is the home session; returns the reset token (or None)."""
    return home_turn.set(HomeTurn(authority, ref)) if is_home_key(getattr(live, 'route', None)) else None


def close_turn(token: Optional[Token]) -> None:
    if token is not None:
        home_turn.reset(token)


def bind_agent(agent: Any, session_key: Optional[str], current: Optional[Surface] = None) -> None:
    """The agent running the bound home turn (its choice of target is read after the turn), answering an
    input from *current*: it may name any surface the home session uses."""
    turn = home_turn.get()
    if turn is not None:
        turn.agent = agent
        arm_turn_surfaces(agent, turn.authority, session_key, current)

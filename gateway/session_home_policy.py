"""The response-target policy of the home session: where each response goes.

A pure function (:func:`response_target`) of everything the decision depends on
(:class:`TargetInputs`), returning exactly one target record (``agent.message_labels``'s
``surface_target`` / ``silent_target`` shape). It reads no clock, store or adapter: the gateway gathers
the facts (``gateway.session_home_delivery``) and asks again when a send fails.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional, Sequence

from agent.message_labels import silent_target, surface_target


@dataclass(frozen=True)
class Surface:
    """What the gateway knows about one surface of the home session."""

    platform: str
    reachable: bool  # it can take a message right now (a connected DM, an app with a viewer attached)
    unprompted: bool = False  # it can take a message the principal didn't ask for
    last_input_at: Optional[float] = None  # when the principal last sent an input from it (epoch s)


@dataclass(frozen=True)
class TargetInputs:
    """Everything a response's target depends on."""

    inputs: Sequence[Mapping[str, Any]] = ()  # the turn's input sources, in the order it took them in
    surfaces: Mapping[str, Surface] = field(default_factory=lambda: MappingProxyType({}))
    home_channel: Optional[tuple[str, str]] = None  # (platform, surface id)
    agent_target: Optional[Mapping[str, Any]] = None
    now: float = 0.0
    silent: bool = False  # the turn ended with nothing to say (only a trigger's turn may stay silent)
    active_window_s: float = 30 * 60.0  # a surface used within this long is active (unprompted surfaces only)


def _reachable(facts: TargetInputs, surface: Optional[str]) -> bool:
    known = facts.surfaces.get(surface) if surface else None
    return known is not None and known.reachable


def _home_channel(facts: TargetInputs) -> Optional[dict[str, Any]]:
    """The home channel when it can receive, else None."""
    home = facts.home_channel
    return surface_target(*home) if home is not None and _reachable(facts, home[1]) else None


def _latest_principal_input(facts: TargetInputs) -> Optional[tuple[str, str]]:
    """``(platform, surface)`` of the last input the principal sent from a surface, else None. A turn
    steering merged took several in; a trigger's input never answers for the principal."""
    for source in reversed(facts.inputs):
        surface, platform = source.get("surface"), source.get("platform")
        if source.get("kind") == "surface" and isinstance(surface, str) and surface and isinstance(platform, str):
            return platform, surface
    return None


def _reply_target(facts: TargetInputs, platform: str, surface: str) -> dict[str, Any]:
    """A reply to an input from *surface*: that surface, else the home channel. Never silent: when
    neither can receive, the reply still names where it is owed (the home channel, else the asking
    surface), and the delivery records that nothing was sent once that send refuses too."""
    if _reachable(facts, surface):
        return surface_target(platform, surface)
    reachable_home = _home_channel(facts)
    if reachable_home is not None:
        return reachable_home
    return surface_target(*facts.home_channel) if facts.home_channel is not None else surface_target(platform, surface)


def _active_surfaces(facts: TargetInputs) -> list[tuple[float, str, Surface]]:
    """``(last input, surface id, surface)`` of each active surface that can receive now, most recent
    first: it takes unprompted messages and the principal sent an input from it within the window."""
    found = []
    for surface, known in facts.surfaces.items():
        last = known.last_input_at
        if known.unprompted and known.reachable and last is not None and facts.now - last <= facts.active_window_s:
            found.append((last, surface, known))
    return sorted(found, key=lambda item: (-item[0], item[1]))


def _unprompted_target(facts: TargetInputs) -> dict[str, Any]:
    """A response no principal input asked for (a trigger's turn, a background result): nothing when the
    turn had nothing to say; else the most recently active surface; else the home channel; else nothing."""
    if facts.silent:
        return silent_target()
    active = _active_surfaces(facts)
    if active:
        _last, surface, known = active[0]
        return surface_target(known.platform, surface)
    return _home_channel(facts) or silent_target()


def _agent_choice(facts: TargetInputs) -> Optional[dict[str, Any]]:
    """The agent's explicit target as a record it chose, or None when it chose none, a malformed one, or a
    surface that can't take the reply now (one the gateway doesn't know included): the surface rules
    then answer as if it had chosen nothing."""
    target = facts.agent_target
    if not isinstance(target, Mapping):
        return None
    if target.get("kind") == "silent":
        return silent_target("agent")
    platform, surface = target.get("platform"), target.get("surface")
    if (target.get("kind") == "surface" and isinstance(platform, str) and platform and isinstance(surface, str)
            and surface and _reachable(facts, surface)):
        return surface_target(platform, surface, chosen_by="agent")
    return None


def response_target(facts: TargetInputs) -> dict[str, Any]:
    """The one target a response goes to: the agent's own choice when it made one that can receive; else the surface of
    the latest input the principal sent (the home channel when that can't receive); else the
    unprompted rules (silent when the turn said nothing, the most recently active surface, the home
    channel). Only a turn without a principal input is ever silent by the policy's choice."""
    chosen = _agent_choice(facts)
    if chosen is not None:
        return chosen
    principal = _latest_principal_input(facts)
    if principal is not None:
        return _reply_target(facts, *principal)
    return _unprompted_target(facts)

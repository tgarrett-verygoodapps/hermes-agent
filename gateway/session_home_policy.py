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


def _reachable(facts: TargetInputs, surface: Optional[str]) -> bool:
    known = facts.surfaces.get(surface) if surface else None
    return known is not None and known.reachable


def _fallback(facts: TargetInputs) -> dict[str, Any]:
    """Nowhere better to send it: the home channel, or nothing when that can't receive either."""
    home = facts.home_channel
    if home is not None and _reachable(facts, home[1]):
        return surface_target(*home)
    return silent_target()


def _latest_principal_input(facts: TargetInputs) -> Optional[tuple[str, str]]:
    """``(platform, surface)`` of the last input the principal sent from a surface, else None. A turn
    steering merged took several in; a trigger's input never answers for the principal."""
    for source in reversed(facts.inputs):
        surface, platform = source.get("surface"), source.get("platform")
        if source.get("kind") == "surface" and isinstance(surface, str) and surface and isinstance(platform, str):
            return platform, surface
    return None


def _reply_target(facts: TargetInputs, platform: str, surface: str) -> dict[str, Any]:
    """A reply to an input from *surface*: that surface, or the fallback when it can't receive."""
    return surface_target(platform, surface) if _reachable(facts, surface) else _fallback(facts)


def _unprompted_target(facts: TargetInputs) -> dict[str, Any]:
    """A response no principal input asked for (a trigger's turn). The trigger rules belong here."""
    return _fallback(facts)


def _agent_choice(target: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The agent's explicit target as a record it chose, or None when it chose none (or a malformed one)."""
    if not isinstance(target, Mapping):
        return None
    if target.get("kind") == "silent":
        return silent_target("agent")
    platform, surface = target.get("platform"), target.get("surface")
    if target.get("kind") == "surface" and isinstance(platform, str) and platform and isinstance(surface, str) and surface:
        return surface_target(platform, surface, chosen_by="agent")
    return None


def response_target(facts: TargetInputs) -> dict[str, Any]:
    """The one target a response goes to: the agent's own choice when it made one; else the surface of
    the latest input the principal sent (the home channel when that can't receive); else the
    unprompted rules."""
    chosen = _agent_choice(facts.agent_target)
    if chosen is not None:
        return chosen
    principal = _latest_principal_input(facts)
    if principal is not None:
        return _reply_target(facts, *principal)
    return _unprompted_target(facts)

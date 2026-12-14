"""The home session's prompt stays the same on every surface, so its cached prefix survives a switch.

A per-origin session renders the "Current Session Context" block from its one chat (``**Source:**``,
``**User:**``, platform notes, the ``"origin"`` delivery option) into the ephemeral system prompt, and
the gateway's agent cache keys on the sender's ids. The home session hears from the principal's DMs
on several platforms and from the apps, so rendering that block per turn rewrote the system message,
and rebuilt the agent, at every switch: the whole cached request behind it re-prefilled.

For a home-session turn instead:

* the context block is the same bytes on every surface (:func:`home_context_prompt`): it says what
  the home session is and keeps the profile-wide facts (connected platforms, home channels, delivery
  options), and never names the chat a message came from;
* the agent is built for the principal (:func:`home_agent_identity`), not the sending account, so
  its cache signature does not change with the surface;
* what IS per surface rides the user message (the api_content sidecar, byte-stable on replay): the
  ``[from <surface>]`` label on every input (:mod:`gateway.session_home_labels`), the stock surface
  switch note when the interface changes (:mod:`agent.surface_switch`), and, when the surface differs
  from the previous input's, the surface's own context lines (:func:`home_surface_note`).

The stored system prompt itself is reused verbatim across turns already (``Platform:`` is not an
identity field); a warm agent changing surface re-enters that restore path (:func:`align_home_agent`)
so it announces the switch as a fresh agent would.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from agent.message_labels import input_source_of
from gateway.session_home import is_home_key

_HOME_SOURCE = (
    "**Source:** Home session — one conversation across the user's direct messages on every connected "
    "platform and the Hermes apps. Each message is labelled with the surface it came from "
    "(`[from <surface>]`) and each of your replies with where it was sent."
)
_HOME_ORIGIN = "- `\"origin\"` → Back to the surface the current message came from"
_NOTE_OPEN = "[System: Surface context for this message (it replaces any earlier surface context):"


def home_context_prompt(context: Any, *, redact_pii: bool = False) -> str:
    """The home session's "Current Session Context" block: identical bytes whatever surface the
    current message came from. ``privacy.redact_pii`` applies as configured, not per platform."""
    from gateway.session import session_context_header, session_context_tail
    return "\n".join([*session_context_header(), _HOME_SOURCE,
                      *session_context_tail(context, _HOME_ORIGIN, redact_pii=redact_pii)])


def home_surface_note(context: Any, history: Iterable[Any], *, redact_pii: bool = False) -> str:
    """The current surface's own context lines (source, user, platform notes) as a one-turn note,
    or ``""`` when the previous input came from the same surface."""
    from gateway.session_home_labels import turn_surface
    surface = turn_surface(context.source)
    if surface is None or surface[1] == _previous_surface(history):
        return ""
    from gateway.session import _should_redact_pii, session_source_lines
    lines = surface[2] if surface[2] is not None else session_source_lines(
        context, redact_pii=_should_redact_pii(context.source.platform, redact_pii))
    body = "\n".join(lines).strip()
    return f"{_NOTE_OPEN}\n{body}]" if body else ""


def _previous_surface(history: Iterable[Any]) -> Optional[str]:
    for message in reversed(list(history or ())):
        if isinstance(message, dict) and message.get("role") == "user":
            record = input_source_of(message)
            if record is not None:
                return record.get("surface")
    return None


def home_agent_identity(session_key: Optional[str], source: Any) -> tuple[Optional[str], Optional[str]]:
    """``(user_id, user_id_alt)`` the turn's agent is built for and cached under: the principal
    (named by the home key) on the home session, else the sender as before."""
    if is_home_key(session_key):
        return session_key, None
    return getattr(source, "user_id", None), getattr(source, "user_id_alt", None)


def align_home_agent(agent: Any, session_key: Optional[str], platform_key: str) -> None:
    """A cached home-session agent reused on another surface takes that surface as its platform and
    re-enters the stored-prompt restore on its next turn, which keeps the stored bytes and stages
    the stock surface-switch note, exactly as a freshly built agent would."""
    if not is_home_key(session_key) or getattr(agent, "platform", None) == platform_key:
        return
    agent.platform = platform_key
    agent._cached_system_prompt = None

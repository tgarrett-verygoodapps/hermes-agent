"""``set_response_target``: on a home-session turn, the agent names where its current reply goes.

The home session hears from the principal on several surfaces (each input is labelled
``[from <surface>]``, each reply ``[sent to <surface>]``). By default the response-target policy sends a
reply to the surface the input came from; this tool lets the agent pick another one it can see ("send
this to my phone"). The choice is recorded as the turn's armed target with ``chosen_by="agent"``
(``agent.message_labels``); the gateway's delivery takes it as an override, sends the reply there and
records where it went. A surface the agent cannot see is refused here with the ones it can.

Lives in the ``home_session`` toolset, which the gateway folds in only for home-session turns
(``gateway.session_home.target``), and is available only to a profile with ``home_session.enabled``:
with the switch off no session's ``tools[]`` changes. Dispatched inline with the running agent; a
registry dispatch arms the turn of the agent it passes (``agent=``), and refuses without one.
"""

from __future__ import annotations

import json
from typing import Any

from agent.message_labels import choose_response_target, visible_surfaces
from hermes_cli.config import load_config_readonly
from tools.registry import no_cache_check_fn, registry, tool_error
from tools.toolsets import HOME_SESSION_TOOLSET

TOOL_NAME = "set_response_target"


@no_cache_check_fn
def check_requirements() -> bool:
    """The serving profile has the home session on."""
    section = load_config_readonly().get("home_session")
    return isinstance(section, dict) and section.get("enabled") is True


def set_response_target_tool(target: Any = "", agent: Any = None) -> str:
    """Arm *target* (a surface id) as the response target of *agent*'s current reply."""
    surface = target.strip() if isinstance(target, str) else ""
    if agent is None or visible_surfaces(agent) is None:
        return tool_error("set_response_target only works on a home-session turn.")
    chosen = choose_response_target(agent, surface)
    if chosen is None:
        known = ", ".join(sorted(visible_surfaces(agent) or {})) or "none"
        return tool_error(f"Unknown surface {surface!r}. Surfaces you can send to: {known}.")
    return json.dumps({"success": True, "response_target": surface,
                       "note": "Your final reply this turn goes there. If it can't be delivered there, it goes "
                               "where it would have gone without your choice."}, ensure_ascii=False)


SET_RESPONSE_TARGET_SCHEMA = {
    "name": TOOL_NAME,
    "description": (
        "Choose which surface your reply to the current message is sent to. Use it when the user asks for "
        "the reply somewhere other than where their message came from (e.g. 'send this to my phone'). "
        "Name a surface you can see "
        "in the conversation's [from <surface>] / [sent to <surface>] labels. Applies to this turn's final "
        "reply only; without it the reply goes back where the message came from."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "The surface id, exactly as the labels show it (e.g. 'telegram:12345').",
            },
        },
        "required": ["target"],
    },
}


registry.register(
    name=TOOL_NAME, toolset=HOME_SESSION_TOOLSET, schema=SET_RESPONSE_TARGET_SCHEMA,
    handler=lambda args, **kw: set_response_target_tool(target=args.get("target", ""), agent=kw.get("agent")),
    check_fn=check_requirements, emoji="📮",
)

"""``set_response_target`` through the tool registry: the agent names where its current reply goes."""

import json
from types import SimpleNamespace

from agent.message_labels import arm_visible_surfaces, start_turn_labels, stamp_response_target, surface_target
from tools.registry import registry
import tools.response_target_tool  # noqa: F401 -- registers the tool

TG, DC = "telegram:111", "discord:222"


def _home_turn_agent() -> SimpleNamespace:
    agent = SimpleNamespace()
    start_turn_labels(agent, surface_target("telegram", TG))
    arm_visible_surfaces(agent, {TG: "telegram", DC: "discord"})
    return agent


def _final_target(agent) -> dict:
    message = {"role": "assistant", "content": "done"}
    stamp_response_target(agent, message)
    return message["display_metadata"]["response_target"]


def test_a_visible_surface_becomes_the_replys_target_chosen_by_the_agent() -> None:
    agent = _home_turn_agent()
    result = json.loads(registry.dispatch("set_response_target", {"target": f" {DC} "}, agent=agent))

    assert result["success"] is True and result["response_target"] == DC
    assert _final_target(agent) == {"kind": "surface", "platform": "discord", "surface": DC, "chosen_by": "agent"}


def test_a_surface_the_agent_cannot_see_is_refused_with_the_ones_it_can() -> None:
    agent = _home_turn_agent()
    result = json.loads(registry.dispatch("set_response_target", {"target": "slack:999"}, agent=agent))

    assert "error" in result and TG in result["error"] and DC in result["error"], result
    assert _final_target(agent) == {"kind": "surface", "platform": "telegram", "surface": TG, "chosen_by": "policy"}


def test_outside_a_home_session_turn_it_refuses() -> None:
    plain = SimpleNamespace()
    for kwargs in ({}, {"agent": plain}):
        result = json.loads(registry.dispatch("set_response_target", {"target": TG}, **kwargs))
        assert "home-session turn" in result.get("error", ""), result

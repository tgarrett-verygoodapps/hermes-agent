"""``agent.message_labels``: the source / target records a home-session message carries and the labels
the model reads them as."""

from types import SimpleNamespace

import pytest

from agent.message_labels import (
    arm_response_target, arm_visible_surfaces, choose_response_target, label_wire_message, silent_target,
    stage_input_source, stamp_response_target, stamp_staged_sources, stamped_message_uid, stamped_target,
    start_turn_labels, strip_armed_echo, strip_echoed_labels, surface_source, surface_target, trigger_source,
    undelivered_target, withdraw_input_source,
)

TG, DC = "telegram:111", "discord:222"


def _user(source: dict, content="hi") -> dict:
    return {"role": "user", "content": content, "display_metadata": {"input_source": source}}


def _reply(target: dict, content="ok") -> dict:
    return {"role": "assistant", "content": content, "display_metadata": {"response_target": target}}


def _wire(message: dict) -> dict:
    wire = {"role": message["role"], "content": message["content"]}
    label_wire_message(message, wire)
    return wire


@pytest.mark.parametrize(("message", "expected"), [
    (_user(surface_source("telegram", TG)), f"[from {TG}]\nhi"),
    (_user(surface_source("telegram", TG, voice_note=True)), f"[voice note from {TG}]\nhi"),
    (_user(trigger_source("cron", "cron:email-check")), "[from trigger cron:email-check]\nhi"),
    (_user({**surface_source("discord", DC), "earlier": [TG]}), f"[from {TG}, then {DC}]\nhi"),
    (_reply(surface_target("telegram", TG)), f"[sent to {TG}]\nok"),
    (_reply(surface_target("discord", DC, chosen_by="agent")), f"[sent to {DC}, chosen by the agent]\nok"),
    (_reply(silent_target()), "[nothing sent]\nok"),
    (_reply(undelivered_target("telegram", TG)), f"[not delivered to {TG}]\nok"),
    (_reply(undelivered_target()), "[not delivered]\nok"),
])
def test_each_record_renders_its_label_on_the_wire_copy_only(message: dict, expected: str) -> None:
    stored = dict(message)
    assert _wire(message)["content"] == expected
    assert message == stored  # the stored message keeps its text


def test_a_malformed_or_misplaced_record_renders_no_label() -> None:
    assert _wire(_user({"kind": "surface", "surface": ""}))["content"] == "hi"
    assert _wire(_reply({"kind": "surface", "surface": TG, "chosen_by": "someone"}))["content"] == "ok"
    assert _wire({"role": "assistant", "content": "ok",
                  "display_metadata": {"input_source": surface_source("telegram", TG)}})["content"] == "ok"


def test_multimodal_content_gets_a_leading_text_part() -> None:
    message = _user(surface_source("telegram", TG), content=[{"type": "image_url", "image_url": {"url": "x"}}])
    assert _wire(message)["content"] == [{"type": "text", "text": f"[from {TG}]"},
                                         {"type": "image_url", "image_url": {"url": "x"}}]


def test_the_armed_target_is_stamped_once_on_the_final_message_with_its_uid() -> None:
    agent = SimpleNamespace()
    start_turn_labels(agent, surface_target("telegram", TG))
    final = {"role": "assistant", "content": "done", "display_metadata": {"keep": 1}}
    stamp_response_target(agent, final)
    later = {"role": "assistant", "content": "again"}
    stamp_response_target(agent, later)

    assert final["display_metadata"] == {"keep": 1, "response_target": surface_target("telegram", TG)}
    assert "display_metadata" not in later
    assert stamped_target(agent) == surface_target("telegram", TG)
    assert stamped_message_uid(agent) == final["message_uid"] and final["message_uid"]


def test_a_new_turn_forgets_the_previous_turns_stamp_and_choices() -> None:
    agent = SimpleNamespace()
    start_turn_labels(agent, surface_target("telegram", TG))
    arm_visible_surfaces(agent, {TG: "telegram"})
    stamp_response_target(agent, {"role": "assistant", "content": "x", "message_uid": "u1"})
    start_turn_labels(agent, None)

    assert stamped_target(agent) is None and stamped_message_uid(agent) is None
    assert choose_response_target(agent, TG) is None  # nothing visible on the new turn


def test_the_agent_can_choose_only_a_surface_it_can_see() -> None:
    agent = SimpleNamespace()
    start_turn_labels(agent, surface_target("telegram", TG))
    arm_visible_surfaces(agent, {TG: "telegram", DC: "discord"})

    assert choose_response_target(agent, "slack:1") is None
    assert choose_response_target(agent, DC) == surface_target("discord", DC, chosen_by="agent")
    final = {"role": "assistant", "content": "done"}
    stamp_response_target(agent, final)
    assert final["display_metadata"]["response_target"]["chosen_by"] == "agent"


def test_inputs_joined_mid_turn_are_recorded_latest_first_with_earlier_surfaces() -> None:
    agent = SimpleNamespace()
    start_turn_labels(agent, None)
    stage_input_source(agent, surface_source("telegram", TG))
    stage_input_source(agent, trigger_source("cron", "cron:x"))
    stage_input_source(agent, surface_source("discord", DC))
    withdraw_input_source(agent, trigger_source("cron", "cron:x"))
    row = stamp_staged_sources(agent, {"role": "user", "content": "joined"})

    assert row["display_metadata"]["input_source"] == {**surface_source("discord", DC), "earlier": [TG]}
    assert stamp_staged_sources(agent, {"role": "user", "content": "next"}) == {"role": "user", "content": "next"}


def test_echoed_labels_are_stripped_only_from_the_start_of_a_labelled_turns_reply() -> None:
    echoed = f"[sent to {TG}]\n[not delivered]\nthe answer [sent to {DC}]"
    assert strip_echoed_labels(echoed) == f"the answer [sent to {DC}]"
    assert strip_echoed_labels("[sent to the moon](https://x) link") == "[sent to the moon](https://x) link"

    agent = SimpleNamespace()
    start_turn_labels(agent, None)
    assert strip_armed_echo(agent, echoed) == (echoed, False)  # an unlabelled turn is left alone
    arm_response_target(agent, surface_target("telegram", TG))
    assert strip_armed_echo(agent, echoed) == (f"the answer [sent to {DC}]", True)

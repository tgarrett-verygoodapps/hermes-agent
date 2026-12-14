"""The agent chooses where its reply goes.

On a home-session turn the agent can name the response target of its current reply
(``set_response_target``): "send this to my phone". The response-target policy takes that as an
override, the reply goes through the same delivery as a policy-chosen one, and the recorded target
says the agent chose it, which the model sees on later turns. A target that can't take the reply, or
one the agent can't see, falls back to the policy's own answer and is recorded as such.

REAL gateway serving the Telegram and Discord stand-ins, fake model; assertions are what each surface
was sent, what state.db holds and what the model was sent.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._helpers import Director
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.fake_llm_provider import ToolCall

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
TG_SURFACE = f"telegram:{TelegramDriver.user_id}"  # a Telegram DM's chat is the user
TOOL = "set_response_target"


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("hat"), {
        "home_session": {"enabled": True, "principals": PRINCIPALS, "home_channel": "telegram"}})
    yield rig
    stop_home_rig(rig)


@pytest.fixture(scope="module")
def dc_surface(home: HomeRig) -> str:
    """The principal's Discord DM, made known to the home session by one input from it."""
    return f"discord:{home.turn(home.dc, 'at-dc-warm', 'hello from discord').chat_id}"


def _target_of(rig: HomeRig, aid: str) -> Any:
    rows = rig.query("SELECT display_metadata FROM messages WHERE role='assistant' AND content LIKE ?",
                     (f"%{C.head(aid)}%",))
    assert len(rows) == 1, rows
    return (json.loads(rows[0][0] or "{}")).get("response_target")


def _visible(drv: Any, chat_id: str, aid: str) -> bool:
    return any(C.foot(aid) in C.norm(v.text) for v in drv.visible(chat_id))


def _tool_names(body: dict) -> set[str]:
    return {t.get("function", {}).get("name") for t in body.get("tools") or ()}


def _tool_result(rig: HomeRig, token: str) -> str:
    """The text of the tool result the model got back on *token*'s turn."""
    continuation = rig.director.requests[token][1]["messages"]
    return Director._text(next(m for m in reversed(continuation) if m.get("role") == "tool"))


def _chosen_turn(rig: HomeRig, token: str, target: str, aid: str, drv: Any, chat_id: str) -> None:
    """A Telegram DM whose turn names *target* for its reply; waits for the reply on *drv*:*chat_id*."""
    rig.director.script(token, ToolCall(TOOL, {"target": target}), C.answer(aid, "sent where you asked"))
    rig.tg.dm(f"send this to my other surface [in:{token}]")
    rig.wait_reply(drv, chat_id, aid)
    rig.gw.wait_idle()


def test_the_agent_sends_its_reply_to_the_surface_it_names(home: HomeRig, dc_surface: str) -> None:
    aid, dc_chat = "A-at-dc", dc_surface.split(":", 1)[1]
    _chosen_turn(home, "at-dc", dc_surface, aid, home.dc, dc_chat)

    assert not _visible(home.tg, TelegramDriver.user_id, aid), "the reply also went to the asking surface"
    assert _target_of(home, aid) == {"kind": "surface", "platform": "discord", "surface": dc_surface,
                                     "chosen_by": "agent"}
    # Later turns show the model where that reply went, and that it chose so.
    home.turn(home.tg, "at-after", "thanks")
    seen = [Director._text(m) for m in home.director.requests["at-after"][0]["messages"]]
    assert any(text.startswith(f"[sent to {dc_surface}, chosen by the agent]\n{C.head(aid)}") for text in seen), seen


def test_only_home_session_turns_carry_the_tool(home: HomeRig) -> None:
    home.turn(home.tg, "at-dm", "hi")
    home.turn(home.tg, "at-group", "hi all", group=True)

    assert TOOL in _tool_names(home.director.requests["at-dm"][0])
    assert TOOL not in _tool_names(home.director.requests["at-group"][0])


def test_a_target_the_agent_cannot_see_is_refused_and_the_reply_stays_on_the_policy_target(
        home: HomeRig, dc_surface: str) -> None:
    aid = "A-at-unknown"
    _chosen_turn(home, "at-unknown", "telegram:424242", aid, home.tg, TelegramDriver.user_id)

    refusal = _tool_result(home, "at-unknown")
    assert "telegram:424242" in refusal and dc_surface in refusal and TG_SURFACE in refusal, refusal
    assert not home.tg.visible("424242"), "a reply reached a chat the principal never used"
    assert _target_of(home, aid) == {"kind": "surface", "platform": "telegram", "surface": TG_SURFACE,
                                     "chosen_by": "policy"}


def test_a_target_that_refuses_the_reply_falls_back_and_is_recorded_as_the_policys(
        home: HomeRig, dc_surface: str) -> None:
    aid = "A-at-refused"
    home.dc.fail_send(times=20, match=lambda text: C.foot(aid) in C.norm(text))
    _chosen_turn(home, "at-refused", dc_surface, aid, home.tg, TelegramDriver.user_id)

    assert _target_of(home, aid) == {"kind": "surface", "platform": "telegram", "surface": TG_SURFACE,
                                     "chosen_by": "policy"}


def test_a_streamed_reply_records_the_surface_it_streamed_to(tmp_path_factory: pytest.TempPathFactory) -> None:
    """With streaming on, the reply streams to the asking surface while the turn runs, before any
    choice can move it: it is recorded there (no "chosen by the agent"), never where it did not go."""
    rig = start_home_rig(tmp_path_factory.mktemp("hats"), {
        "home_session": {"enabled": True, "principals": PRINCIPALS, "home_channel": "telegram"},
        "streaming": {"enabled": True, "edit_interval": 0.3},
        "display": {"platforms": {"telegram": {"streaming": True}, "discord": {"streaming": True}}}})
    try:
        dc = f"discord:{rig.turn(rig.dc, 'st-dc-warm', 'hello from discord').chat_id}"
        aid = "A-st-chosen"
        rig.director.script("st-chosen", ToolCall(TOOL, {"target": dc}), C.answer(aid, "streamed here"))
        rig.tg.dm("send this to discord [in:st-chosen]")
        rig.wait_reply(rig.tg, TelegramDriver.user_id, aid)
        rig.gw.wait_idle()

        assert _target_of(rig, aid) == {"kind": "surface", "platform": "telegram", "surface": TG_SURFACE,
                                        "chosen_by": "policy"}
    finally:
        stop_home_rig(rig)

"""Where the home session's responses go.

A reply to an input goes to the surface the input came from; when that surface can't receive it
goes to the home channel. Every delivered response records the target it actually reached, and the
gateway records, per surface, when the principal last sent an input from it.

REAL gateway serving the Telegram and Discord stand-ins plus a ticketed WebSocket app client, fake
model; assertions are what each surface was sent and what state.db holds.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._helpers import Director
from tests.e2e.core.platforms._home_app import AppClient
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.fake_llm_provider import Error, Text, ToolCall
from tests.fakes.platforms._standin import wait_until

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
TG_SURFACE = f"telegram:{TelegramDriver.user_id}"  # a Telegram DM's chat is the user
HOME_SURFACE = f"telegram:{TelegramDriver.home_channel}"  # TELEGRAM_HOME_CHANNEL


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("ht"), {
        "home_session": {"enabled": True, "principals": PRINCIPALS, "home_channel": "telegram"}})
    yield rig
    stop_home_rig(rig)


def _target_of(rig: HomeRig, aid: str) -> Any:
    """The response target recorded on the assistant message holding reply *aid*."""
    rows = rig.query("SELECT display_metadata FROM messages WHERE role='assistant' AND content LIKE ?",
                     (f"%{C.head(aid)}%",))
    assert len(rows) == 1, rows
    return (json.loads(rows[0][0] or "{}")).get("response_target")


def _visible(drv: Any, chat_id: str, aid: str) -> bool:
    return any(C.foot(aid) in C.norm(v.text) for v in drv.visible(chat_id))


def test_a_reply_goes_to_the_surface_the_input_came_from(home: HomeRig) -> None:
    home.turn(home.tg, "rt-tg", "hello from telegram")

    assert _target_of(home, "A-rt-tg") == {"kind": "surface", "platform": "telegram", "surface": TG_SURFACE,
                                           "chosen_by": "policy"}
    assert not _visible(home.tg, TelegramDriver.home_channel, "A-rt-tg")


def test_a_reply_its_dm_refuses_goes_to_the_home_channel_and_records_it(home: HomeRig) -> None:
    aid = "A-rt-fail"
    home.director.script("rt-fail", C.answer(aid, "ack"))
    home.dc.fail_send(times=20, match=lambda text: C.foot(aid) in C.norm(text))
    home.dc.dm("are you there? [in:rt-fail]")
    home.wait_reply(home.tg, TelegramDriver.home_channel, aid)
    home.gw.wait_idle()

    assert _target_of(home, aid) == {"kind": "surface", "platform": "telegram", "surface": HOME_SURFACE,
                                     "chosen_by": "policy"}


def test_a_turn_without_a_reply_of_its_own_never_rewrites_where_an_earlier_reply_went(home: HomeRig) -> None:
    """Each turn records its target on its own reply: a failed model call (no reply row of its own)
    leaves the previous turn's record as it was, on another surface too."""
    home.turn(home.tg, "rt-before-fail", "hello")
    home.director.script("rt-fail-dc", *[Error(400, "invalid request: scripted")] * 4)
    home.dc.dm("and now? [in:rt-fail-dc]")
    wait_until(lambda: "rt-fail-dc" in home.director.requests, "the failing turn reached the model",
               timeout=C.TURN_TIMEOUT, on_timeout=home.ctx)
    home.gw.wait_idle()

    assert _target_of(home, "A-rt-before-fail") == {"kind": "surface", "platform": "telegram",
                                                    "surface": TG_SURFACE, "chosen_by": "policy"}


def test_an_app_reply_goes_to_the_home_channel_when_the_app_left_before_it(home: HomeRig) -> None:
    home.turn(home.tg, "rt-warm", "hello")  # the home session exists
    app = AppClient(home.gw.hermes_home, name="hermes-desktop", kind="desktop")
    sid = app.call("session.most_recent")["session_id"]
    app.call("session.resume", session_id=sid)
    aid = "A-rt-app"
    home.director.script("rt-app", C.answer(aid, "ack"))
    home.gate.hold("rt-app")
    app.submit(sid, "a long question [in:rt-app]", "in-rt-app")
    home.gate.wait_arrived("rt-app")
    app.close()  # nobody is left on the app surface to read the reply
    home.gate.release("rt-app")
    home.wait_reply(home.tg, TelegramDriver.home_channel, aid)
    home.gw.wait_idle()

    assert _target_of(home, aid) == {"kind": "surface", "platform": "telegram", "surface": HOME_SURFACE,
                                     "chosen_by": "policy"}
    assert not _visible(home.tg, TelegramDriver.user_id, aid)


def test_the_gateway_records_when_the_principal_last_sent_from_each_surface(home: HomeRig) -> None:
    before = time.time()
    home.turn(home.tg, "ac-tg", "one")
    dc_dm = home.turn(home.dc, "ac-dc", "two")

    activity = {key: json.loads(value) for key, value in home.query(
        "SELECT key, value FROM state_meta WHERE key LIKE 'home_session:activity:%'")}
    tg, dc = activity[f"home_session:activity:{TG_SURFACE}"], activity[f"home_session:activity:discord:{dc_dm.chat_id}"]
    assert (tg["platform"], tg["unprompted"], dc["platform"], dc["unprompted"]) == ("telegram", True, "discord", True)
    assert before - 5 <= tg["last_input_at"] <= dc["last_input_at"] <= time.time() + 5, activity


def test_a_label_the_model_copies_from_its_history_never_reaches_the_principal(home: HomeRig) -> None:
    aid = "A-rt-echo"
    home.director.script("rt-echo", Text(f"[sent to {TG_SURFACE}]\n{C.head(aid)} the answer {C.foot(aid)}"))
    inbound = home.tg.dm("tell me [in:rt-echo]")
    home.wait_reply(home.tg, inbound.chat_id, aid)
    home.gw.wait_idle()

    shown = [C.norm(v.text) for v in home.tg.visible(inbound.chat_id) if C.foot(aid) in C.norm(v.text)]
    assert shown == [f"{C.head(aid)} the answer {C.foot(aid)}"], shown
    stored = home.query("SELECT content FROM messages WHERE role='assistant' AND content LIKE ?", (f"%{C.head(aid)}%",))
    assert stored == [(f"{C.head(aid)} the answer {C.foot(aid)}",)], stored


def test_a_job_scheduled_from_an_app_turn_reports_to_the_apps_not_the_first_dm(home: HomeRig) -> None:
    home.turn(home.tg, "or-warm", "hello")  # the home session first heard from the Telegram DM
    app = AppClient(home.gw.hermes_home, name="hermes-desktop", kind="desktop")
    try:
        sid = app.call("session.most_recent")["session_id"]
        app.call("session.resume", session_id=sid)
        aid = "A-or-app"
        home.director.script("or-app", ToolCall("cronjob_manage", {
            "action": "create", "name": "or-check", "schedule": "every 2h", "prompt": "check the mail"}),
            C.answer(aid, "scheduled"))
        since = app.submit(sid, "remind me here every two hours [in:or-app]", "in-or-app")
        app.wait_complete(sid, C.foot(aid), since)
        home.gw.wait_idle()
    finally:
        app.close()

    jobs = json.loads((home.gw.hermes_home / "cron" / "jobs.json").read_text())
    jobs = jobs.get("jobs", jobs) if isinstance(jobs, dict) else jobs
    origin = next(job for job in jobs if job.get("name") == "or-check").get("origin")
    assert origin is not None and (origin["platform"], origin["chat_id"]) == ("local", sid), origin


def test_a_reply_nothing_can_take_is_recorded_as_not_delivered_never_as_silent(home: HomeRig) -> None:
    aid = "A-rt-lost"
    home.director.script("rt-lost", C.answer(aid, "ack"))
    home.dc.fail_send(times=20, match=lambda text: C.foot(aid) in C.norm(text))
    home.tg.fail_send(times=20, match=lambda text: C.foot(aid) in C.norm(text))
    home.dc.dm("anyone? [in:rt-lost]")
    wait_until(lambda: "rt-lost" in home.director.requests, "the turn reached the model",
               timeout=C.TURN_TIMEOUT, on_timeout=home.ctx)
    home.gw.wait_idle()

    assert _target_of(home, aid) == {"kind": "undelivered", "platform": "telegram", "surface": HOME_SURFACE,
                                     "chosen_by": "policy"}
    home.turn(home.dc, "rt-lost-next", "did you answer?")
    assert _assistant_text(home, "rt-lost-next", aid).startswith(f"[not delivered to {HOME_SURFACE}]\n")


def _assistant_text(rig: HomeRig, token: str, aid: str) -> str:
    """The text of reply *aid* as the first model request of ``token``'s turn carried it."""
    found = [Director._text(m) for m in rig.director.requests[token][0]["messages"]
             if m.get("role") == "assistant" and C.head(aid) in Director._text(m)]
    assert len(found) == 1, found
    return found[0]


# Last in the module: it restarts the module's gateway.
def test_a_target_the_delivery_rewrote_renders_the_same_bytes_warm_and_after_a_restart(home: HomeRig) -> None:
    """The delivery records the target a reply reached over the provisional one stamped at the end of
    the turn: the next turn on the warm agent and a turn after a restart (history rebuilt from the
    store) both render that reply with the recorded target, byte for byte."""
    aid = "A-rt-moved"
    home.director.script("rt-moved", C.answer(aid, "ack"))
    home.dc.fail_send(times=20, match=lambda text: C.foot(aid) in C.norm(text))
    home.dc.dm("still there? [in:rt-moved]")
    home.wait_reply(home.tg, TelegramDriver.home_channel, aid)
    home.gw.wait_idle()

    home.turn(home.dc, "rt-moved-warm", "next")
    warm = _assistant_text(home, "rt-moved-warm", aid)
    home.gw.stop()
    home.gw.start()
    home.turn(home.dc, "rt-moved-cold", "again")

    assert warm.startswith(f"[sent to {HOME_SURFACE}]\n"), warm
    assert _assistant_text(home, "rt-moved-cold", aid) == warm

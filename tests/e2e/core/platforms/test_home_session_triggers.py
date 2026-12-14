"""Scheduled-job triggers into the home session.

A job opted in through ``home_session.cron_jobs`` no longer runs in a session of its own: its input
joins the home session's queue with the trigger as its source, and never interrupts or steers a turn
in progress. Its output goes to the most recently active surface (one that takes unprompted messages
and that the principal sent an input from within ``home_session.active_window_minutes``), else the
home channel; a trigger turn with nothing to say sends nothing and records that.

REAL gateway serving the Telegram and Discord stand-ins, fake model; jobs are fired with
``hermes cron run`` (the CLI submits the fire to the gateway that owns the profile). Assertions are
what each surface was sent, what the model received, and what state.db holds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.fake_llm_provider import Text, ToolCall
from tests.fakes.platforms._standin import wait_until

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
TG_SURFACE = f"telegram:{TelegramDriver.user_id}"
HOME_SURFACE = f"telegram:{TelegramDriver.home_channel}"
TRIGGERS = ("email-check", "busy-check", "quiet-check", "active-check", "deep-check", "plain-check", "lost-check")
NOT_OPTED_IN = "isolated-check"


def _config(**home: Any) -> dict[str, Any]:
    return {"home_session": {"enabled": True, "principals": PRINCIPALS, "home_channel": "telegram",
                             "cron_jobs": list(TRIGGERS), **home},
            "display": {"busy_input_mode": "interrupt"}}


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory):
    rig = start_home_rig(tmp_path_factory.mktemp("trig"), _config())
    yield rig
    stop_home_rig(rig)


def _create_job(rig: HomeRig, name: str, token: str, text: str = "check the inbox") -> None:
    out = rig.gw.run_cli("cron", "create", "every 24h", f"{text} [in:{token}]", "--name", name)
    assert out.returncode == 0, f"cron create {name}: {out.stdout}\n{out.stderr}"


def _fire(rig: HomeRig, name: str) -> None:
    out = rig.gw.run_cli("cron", "run", name)
    assert out.returncode == 0, f"cron run {name}: {out.stdout}\n{out.stderr}\n{rig.ctx()}"


def _visible(drv: Any, chat_id: str, aid: str) -> bool:
    return any(C.foot(aid) in C.norm(v.text) for v in drv.visible(chat_id))


def _target_of(rig: HomeRig, aid: str) -> Any:
    rows = rig.query("SELECT display_metadata FROM messages WHERE role='assistant' AND content LIKE ?",
                     (f"%{C.head(aid)}%",))
    assert len(rows) == 1, rows
    return json.loads(rows[0][0] or "{}").get("response_target")


def _home_session(rig: HomeRig) -> str:
    rows = rig.query("SELECT id FROM sessions WHERE session_key LIKE 'agent:%:home' AND ended_at IS NULL")
    assert len(rows) == 1, rows
    return rows[0][0]


def _user_row_source(rig: HomeRig, token: str) -> Any:
    rows = rig.query("SELECT display_metadata FROM messages WHERE role='user' AND content LIKE ?",
                     (f"%[in:{token}]%",))
    assert len(rows) == 1, rows
    return json.loads(rows[0][0] or "{}").get("input_source")


def _surface(kind: str, platform: str, surface: str) -> dict[str, Any]:
    return {"kind": kind, "platform": platform, "surface": surface, "chosen_by": "policy"}


def test_a_trigger_turn_sees_what_the_principal_said_on_a_dm(home: HomeRig) -> None:
    """The motivating case: "it's handled" on Telegram, then the email check sees it."""
    _create_job(home, "email-check", "tr-email", "check for unanswered email")
    home.turn(home.tg, "tr-handled", "the email from Bob is handled")

    aid = "A-tr-email"
    home.director.script("tr-email", C.answer(aid, "nothing new"))
    _fire(home, "email-check")
    wait_until(lambda: "tr-email" in home.director.requests, "the trigger's turn reached the model",
               timeout=C.TURN_TIMEOUT, on_timeout=home.ctx)
    home.gw.wait_idle()

    seen = home.seen_by_model("tr-email")
    assert "the email from Bob is handled" in seen, seen
    assert "[from trigger cron:email-check]" in seen, seen
    assert home.session_of("tr-email")[0] == home.session_of("tr-handled")[0] == _home_session(home)
    assert _user_row_source(home, "tr-email") == {"kind": "trigger", "platform": "cron", "surface": None,
                                                  "trigger": "cron:email-check"}


def test_a_job_not_opted_in_still_runs_in_a_session_of_its_own(home: HomeRig) -> None:
    _create_job(home, NOT_OPTED_IN, "tr-isolated")
    home.director.script("tr-isolated", C.answer("A-tr-isolated", "report"))
    _fire(home, NOT_OPTED_IN)
    home.gw.wait_idle()

    sid, key = home.session_of("tr-isolated")
    assert sid != _home_session(home) and not key.endswith(":home"), (sid, key)
    assert "[from trigger" not in home.seen_by_model("tr-isolated")


def test_a_trigger_output_goes_to_the_most_recently_active_surface(home: HomeRig) -> None:
    _create_job(home, "active-check", "tr-active")
    home.turn(home.tg, "tr-tg-first", "morning")
    discord = home.turn(home.dc, "tr-dc-later", "now on discord")

    aid = "A-tr-active"
    home.director.script("tr-active", C.answer(aid, "two new emails"))
    _fire(home, "active-check")
    home.wait_reply(home.dc, discord.chat_id, aid)
    home.gw.wait_idle()

    assert not _visible(home.tg, TelegramDriver.user_id, aid)
    assert not _visible(home.tg, TelegramDriver.home_channel, aid)
    assert _target_of(home, aid) == _surface("surface", "discord", f"discord:{discord.chat_id}")


def test_a_trigger_turn_with_nothing_to_say_sends_nothing_and_records_it(home: HomeRig) -> None:
    _create_job(home, "quiet-check", "tr-quiet")
    discord = home.turn(home.dc, "tr-quiet-warm", "hi")
    chats = ((home.tg, TelegramDriver.user_id), (home.tg, TelegramDriver.home_channel), (home.dc, discord.chat_id))
    before = [len(drv.visible(chat)) for drv, chat in chats]
    home.director.script("tr-quiet", Text("[SILENT]"))
    _fire(home, "quiet-check")
    wait_until(lambda: "tr-quiet" in home.director.requests, "the quiet trigger reached the model",
               timeout=C.TURN_TIMEOUT, on_timeout=home.ctx)
    home.gw.wait_idle()

    assert [len(drv.visible(chat)) for drv, chat in chats] == before, "a silent trigger turn sent something"
    rows = home.query("SELECT content, display_metadata FROM messages m WHERE role='assistant' AND session_id=? "
                      "ORDER BY id DESC LIMIT 1", (_home_session(home),))
    content, metadata = rows[0]
    assert "SILENT" in content, rows
    assert json.loads(metadata or "{}").get("response_target") == {
        "kind": "silent", "platform": None, "surface": None, "chosen_by": "policy"}


def test_a_trigger_never_interrupts_or_steers_a_turn_in_progress(home: HomeRig) -> None:
    _create_job(home, "busy-check", "tr-busy")
    home.gate.hold("tr-held")
    home.director.script("tr-held", C.answer("A-tr-held", "done thinking"))
    home.director.script("tr-busy", C.answer("A-tr-busy", "checked"))
    home.gate.peak = 0
    inbound = home.tg.dm("think about this for a while [in:tr-held]")
    home.gate.wait_arrived("tr-held")

    _fire(home, "busy-check")  # admitted while the principal's turn runs
    assert "tr-busy" not in home.director.requests, "the trigger ran beside the held turn"
    home.gate.release("tr-held")
    home.wait_reply(home.tg, inbound.chat_id, "A-tr-held")
    wait_until(lambda: "tr-busy" in home.director.requests, "the trigger ran after the turn",
               timeout=C.TURN_TIMEOUT, on_timeout=home.ctx)
    home.gw.wait_idle()

    assert home.gate.peak == 1
    held = [json.dumps(record) for record in home.director.requests["tr-held"]]
    assert not any("tr-busy" in body for body in held), "the trigger steered into the held turn"
    assert not any("Redirected" in v.text or "Steered" in v.text for v in home.tg.visible(inbound.chat_id))


def test_a_trigger_turn_that_delegates_keeps_only_the_subagents_final_answer(home: HomeRig) -> None:
    """The delegation runs in the background: only its final answer comes back into the home session,
    as a result of its own, and that result's turn reports where the unprompted rules say."""
    _create_job(home, "deep-check", "tr-deep")
    home.turn(home.tg, "tr-deep-warm", "hi")  # Telegram is now the most recently active surface
    home.director.script("tr-child", ToolCall("terminal", {"command": "echo RAW-NOISE-1234"}),
                         Text("FINAL-SUMMARY: three newsletters"), C.answer("A-tr-relay", "inbox swept"))
    home.director.script("tr-deep", ToolCall("delegate_task", {"goal": "sweep the inbox [in:tr-child]"}),
                         C.answer("A-tr-deep", "sweeping"))
    _fire(home, "deep-check")
    home.wait_reply(home.tg, TelegramDriver.user_id, "A-tr-relay")
    home.gw.wait_idle()

    rows = home.query("SELECT role, content, display_metadata FROM messages WHERE session_id=? ORDER BY id",
                      (_home_session(home),))
    stored = "\n".join(str(row[1]) for row in rows)
    assert "FINAL-SUMMARY: three newsletters" in stored, stored[-3000:]
    assert "RAW-NOISE-1234" not in stored
    result = [json.loads(meta or "{}") for role, content, meta in rows
              if role == "user" and "FINAL-SUMMARY" in str(content)]
    assert result and result[-1].get("input_source", {}).get("kind") == "trigger", result
    assert _target_of(home, "A-tr-relay") == _surface("surface", "telegram", TG_SURFACE)


# ── a brand-new home session, no active surface ──────────────────────────────

def test_a_first_trigger_starts_the_home_session_and_with_no_active_surface_reports_to_the_home_channel(
        tmp_path: Path) -> None:
    rig = start_home_rig(tmp_path, _config(active_window_minutes=0))
    try:
        _create_job(rig, "plain-check", "tr-first")
        aid = "A-tr-first"
        rig.director.script("tr-first", C.answer(aid, "first report"))
        _fire(rig, "plain-check")  # nothing has reached the home session yet
        rig.wait_reply(rig.tg, TelegramDriver.home_channel, aid)
        rig.gw.wait_idle()
        assert _target_of(rig, aid) == _surface("surface", "telegram", HOME_SURFACE)
        first_home = _home_session(rig)

        # A DM now: outside a zero-minute window, so still no surface is active.
        discord = rig.turn(rig.dc, "tr-dm", "hello")
        assert rig.session_of("tr-dm")[0] == first_home
        _create_job(rig, "email-check", "tr-second")
        aid = "A-tr-second"
        rig.director.script("tr-second", C.answer(aid, "second report"))
        _fire(rig, "email-check")
        rig.wait_reply(rig.tg, TelegramDriver.home_channel, aid)
        rig.gw.wait_idle()
        assert not _visible(rig.dc, discord.chat_id, aid)
        assert "first report" in rig.seen_by_model("tr-second")

        # Output the home channel can't take either: not delivered, never silent (silence is only for a
        # turn with nothing to say).
        _create_job(rig, "lost-check", "tr-lost")
        aid = "A-tr-lost"
        rig.director.script("tr-lost", C.answer(aid, "third report"))
        rig.tg.fail_send(times=20, match=lambda text: C.foot(aid) in C.norm(text))
        _fire(rig, "lost-check")
        wait_until(lambda: "tr-lost" in rig.director.requests, "the trigger reached the model",
                   timeout=C.TURN_TIMEOUT, on_timeout=rig.ctx)
        rig.gw.wait_idle()
        assert _target_of(rig, aid) == {"kind": "undelivered", "platform": "telegram", "surface": HOME_SURFACE,
                                        "chosen_by": "policy"}
    finally:
        stop_home_rig(rig)

"""Inputs queued in the home session survive a gateway restart.

The home session's queue is durable like any session's: inputs admitted behind a running turn (a DM
on another surface, a trigger) are still answered after the gateway restarts, including a queue that
holds only triggers (a home session no DM has reached yet).

REAL gateway serving the Telegram and Discord stand-ins, fake model; the gateway is stopped while a
turn is held at the model with inputs queued behind it, then started again.
"""

from __future__ import annotations

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.platforms._standin import wait_until

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
JOBS = ("rs-held", "rs-queued")


def _rig(tmp_path_factory: pytest.TempPathFactory, name: str) -> HomeRig:
    return start_home_rig(tmp_path_factory.mktemp(name), {
        "home_session": {"enabled": True, "principals": PRINCIPALS, "home_channel": "telegram", "cron_jobs": list(JOBS)},
        "display": {"busy_input_mode": "queue"}})


def _queued(rig: HomeRig) -> int:
    return len(rig.query("SELECT 1 FROM session_admissions WHERE status='queued'"))


def _create_job(rig: HomeRig, name: str, token: str) -> None:
    out = rig.gw.run_cli("cron", "create", "every 24h", f"check [in:{token}]", "--name", name)
    assert out.returncode == 0, f"{out.stdout}\n{out.stderr}"


def _fire(rig: HomeRig, name: str) -> None:
    out = rig.gw.run_cli("cron", "run", name)
    assert out.returncode == 0, f"{out.stdout}\n{out.stderr}\n{rig.ctx()}"


def _restart(rig: HomeRig) -> None:
    rig.gw.stop()
    rig.gate.release_all()
    rig.gw.start()


def test_a_dm_queued_behind_a_running_turn_is_answered_after_a_restart(tmp_path_factory) -> None:
    rig = _rig(tmp_path_factory, "hrs-dm")
    try:
        rig.turn(rig.tg, "rs-warm", "hello")
        rig.director.script("rs-tg", C.answer("A-rs-tg", "first"))
        rig.director.script("rs-dc", C.answer("A-rs-dc", "second"))
        rig.gate.hold("rs-tg")
        rig.tg.dm("long one [in:rs-tg]")
        rig.gate.wait_arrived("rs-tg")
        dc_in = rig.dc.dm("and this [in:rs-dc]")
        wait_until(lambda: _queued(rig) >= 1, "the DM queued behind the held turn", timeout=C.TURN_TIMEOUT,
                   on_timeout=rig.ctx)
        _restart(rig)

        rig.wait_reply(rig.dc, dc_in.chat_id, "A-rs-dc")
        rig.gw.wait_idle()
        assert rig.director.turns.get("rs-dc") == 1, rig.director.turns
    finally:
        stop_home_rig(rig)


def test_a_queue_of_triggers_alone_is_answered_after_a_restart(tmp_path_factory) -> None:
    """No DM has reached this home session: its only rows are trigger admissions."""
    rig = _rig(tmp_path_factory, "hrs-trig")
    try:
        for name in JOBS:
            _create_job(rig, name, name)
        rig.director.script("rs-held", C.answer("A-rs-held", "first report"))
        rig.director.script("rs-queued", C.answer("A-rs-queued", "second report"))
        rig.gate.hold("rs-held")
        _fire(rig, "rs-held")
        rig.gate.wait_arrived("rs-held")
        _fire(rig, "rs-queued")
        wait_until(lambda: _queued(rig) >= 1, "the second trigger queued behind the first", timeout=C.TURN_TIMEOUT,
                   on_timeout=rig.ctx)
        _restart(rig)

        rig.wait_reply(rig.tg, TelegramDriver.home_channel, "A-rs-queued")
        rig.gw.wait_idle()
        assert rig.director.turns.get("rs-queued") == 1, rig.director.turns
        assert not rig.gw.grep("dispatch crash"), rig.gw.grep("dispatch crash")  # each fire got its receipt
    finally:
        stop_home_rig(rig)

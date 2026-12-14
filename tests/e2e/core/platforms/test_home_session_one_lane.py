"""One lane across every surface of the home session (verygoodapps/hermes-dev#4).

The principal's Telegram and Discord DMs and an app client all feed the home session's one queue.
Each messaging adapter keeps its own busy guard, but they key the same session, so inputs arriving at
the same moment on different surfaces never start two turns at once, and the configured
``display.busy_input_mode`` (interrupt, steer or queue) applies whichever surface an input came from.

REAL gateway serving the Telegram and Discord stand-ins plus a ticketed WebSocket app client; the
fake model is gated, so a turn can be held at the model while other surfaces send. One gateway per
busy mode, started on first use.
"""

from __future__ import annotations

import json
from typing import Callable

import pytest

from tests.e2e.core.platforms import _contract as C
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._drv_telegram import TelegramDriver
from tests.e2e.core.platforms._helpers import Director
from tests.e2e.core.platforms._home_app import AppClient
from tests.e2e.core.platforms._home_rig import HomeRig, start_home_rig, stop_home_rig
from tests.fakes.fake_llm_provider import ToolCall
from tests.fakes.platforms._standin import wait_until

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.platforms("posix"),  # POSIX process-group gateway harness
]

PRINCIPALS = {"telegram": TelegramDriver.user_id, "discord": DiscordDriver.user_id}
MODES = ("interrupt", "queue", "steer")
# What the DM is told when it lands in a running turn. A text follow-up in interrupt mode redirects
# the running turn with the correction (or interrupts it); a queued text follow-up is silent.
ACKS = {"interrupt": ("Redirected current run", "Interrupting current task"), "steer": ("Steered into current run",)}


class Lane:
    def __init__(self, rig: HomeRig, app: AppClient) -> None:
        self.rig, self.app = rig, app
        self.sid = ""

    def open_home(self) -> str:
        """A first Telegram turn creates the home session; the app attaches to it."""
        if not self.sid:
            self.rig.turn(self.rig.tg, "warm", "hello")
            self.sid = self.app.call("session.most_recent")["session_id"]
            self.app.call("session.resume", session_id=self.sid)
        return self.sid

    def queued(self) -> int:
        """Inputs admitted into the home session's queue and not yet started."""
        return len(self.rig.query("SELECT 1 FROM session_admissions WHERE target_session_id=? AND status='queued'",
                                  (self.sid,)))

    def wait_queued(self, count: int, what: str) -> None:
        wait_until(lambda: self.queued() >= count, what, timeout=C.TURN_TIMEOUT, on_timeout=self.rig.ctx)

    def visible(self, drv, chat_id: str, needle: str) -> bool:
        return any(needle in C.norm(v.text) for v in drv.visible(chat_id))

    def wait_visible(self, drv, chat_id: str, needle: str, what: str) -> None:
        wait_until(lambda: self.visible(drv, chat_id, needle), what, timeout=C.TURN_TIMEOUT, on_timeout=self.rig.ctx)


@pytest.fixture(scope="module")
def lane(tmp_path_factory: pytest.TempPathFactory):
    made: dict[str, Lane] = {}

    def get(mode: str) -> Lane:
        if mode not in made:
            rig = start_home_rig(tmp_path_factory.mktemp(f"lane-{mode}"), {
                "home_session": {"enabled": True, "principals": PRINCIPALS},
                "display": {"busy_input_mode": mode}})
            made[mode] = Lane(rig, AppClient(rig.gw.hermes_home))
        return made[mode]
    yield get
    for made_lane in made.values():
        made_lane.app.close()
        stop_home_rig(made_lane.rig)


def test_inputs_on_three_surfaces_at_once_never_run_together(lane: Callable[[str], Lane]) -> None:
    ln = lane("queue")
    rig, app, sid = ln.rig, ln.app, ln.open_home()
    for token in ("cc-tg", "cc-dc", "cc-app"):
        rig.director.script(token, C.answer(f"A-{token}", f"ack {token}"))
    rig.gate.peak = 0
    rig.gate.hold("cc-tg")
    tg_in = rig.tg.dm("first [in:cc-tg]")
    rig.gate.wait_arrived("cc-tg")
    # While the Telegram turn is at the model, Discord and the app send at once.
    dc_in = rig.dc.dm("second [in:cc-dc]")
    since = app.submit(sid, "third [in:cc-app]", "in-cc-app")
    ln.wait_queued(2, "Discord's and the app's inputs queued behind the running turn")
    rig.gate.release("cc-tg")

    rig.wait_reply(rig.tg, tg_in.chat_id, "A-cc-tg")
    rig.wait_reply(rig.dc, dc_in.chat_id, "A-cc-dc")
    app.wait_complete(sid, C.foot("A-cc-app"), since)
    rig.gw.wait_idle()
    assert rig.gate.peak == 1, f"{rig.gate.peak} turns were at the model at once"
    assert [rig.director.turns.get(t) for t in ("cc-tg", "cc-dc", "cc-app")] == [1, 1, 1], rig.director.turns


@pytest.mark.parametrize("mode", MODES)
def test_the_busy_mode_applies_to_a_dm_arriving_during_an_app_turn(lane: Callable[[str], Lane], mode: str) -> None:
    ln = lane(mode)
    rig, app, sid = ln.rig, ln.app, ln.open_home()
    app_token, dm_token = f"bm-app-{mode}", f"bm-dc-{mode}"
    # The held app turn calls a tool first, so a steered message has a tool boundary to land at.
    rig.director.script(app_token, ToolCall("terminal", {"command": "echo probe"}), C.answer(f"A-{app_token}", "done"))
    rig.director.script(dm_token, C.answer(f"A-{dm_token}", "ack"))
    rig.gate.hold(app_token)
    since = app.submit(sid, f"long job [in:{app_token}]", f"in-{app_token}")
    rig.gate.wait_arrived(app_token)
    dc_in = rig.dc.dm(f"also this [in:{dm_token}]")

    if mode == "queue":
        ln.wait_queued(1, "the DM queued behind the app's turn")
        assert not ln.visible(rig.dc, dc_in.chat_id, C.foot(f"A-{dm_token}"))
        rig.gate.release(app_token)
        app.wait_complete(sid, C.foot(f"A-{app_token}"), since)
        rig.wait_reply(rig.dc, dc_in.chat_id, f"A-{dm_token}")
        rig.gw.wait_idle()
        # Its own turn, run after the app's turn finished and answered on the DM.
        assert C.head(f"A-{app_token}") in rig.seen_by_model(dm_token)
        return
    wait_until(lambda: any(ln.visible(rig.dc, dc_in.chat_id, ack) for ack in ACKS[mode]),
               f"{mode} acknowledged on Discord", timeout=C.TURN_TIMEOUT, on_timeout=rig.ctx)
    rig.gate.release(app_token)
    # The DM's words joined the app's running turn rather than starting a turn of their own.
    done = app.wait_complete(sid, C.foot(f"A-{dm_token}"), since)
    rig.gw.wait_idle()
    joined = [Director._text(m) for m in rig.director.requests[dm_token][-1]["messages"]]
    assert any(f"long job [in:{app_token}]" in text for text in joined), joined
    assert any(f"also this [in:{dm_token}]" in text for text in joined), joined
    assert done["params"]["session_id"] == sid
    # The merged turn answers its latest input, the DM's: the reply goes to Discord (the apps still
    # see every turn on the session's stream), and the joined input keeps its own source.
    rig.wait_reply(rig.dc, dc_in.chat_id, f"A-{dm_token}")
    dc_surface = f"discord:{dc_in.chat_id}"
    target = rig.query("SELECT display_metadata FROM messages WHERE role='assistant' AND content LIKE ?",
                       (f"%{C.head(f'A-{dm_token}')}%",))
    assert [json.loads(row[0])["response_target"]["surface"] for row in target] == [dc_surface], target
    sources = [json.loads(row[0] or "{}").get("input_source") for row in rig.query(
        "SELECT display_metadata FROM messages WHERE role='user' AND content LIKE ?", (f"%[in:{dm_token}]%",))]
    assert [source and source["surface"] for source in sources] == [dc_surface], sources
    assert any(text.startswith(f"[from {dc_surface}]") for text in joined if f"[in:{dm_token}]" in text), joined


@pytest.mark.parametrize("mode", MODES)
def test_the_app_is_told_the_configured_busy_mode_for_the_home_session(lane: Callable[[str], Lane], mode: str) -> None:
    ln = lane(mode)
    sid = ln.open_home()
    # The apps apply the busy mode themselves (interrupt + submit, session.steer, or a queued submit)
    # from what the owner reports for the session they are attached to.
    assert ln.app.call("config.get", session_id=sid, key="busy")["value"] == mode

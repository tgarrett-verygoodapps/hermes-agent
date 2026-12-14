"""The response-target policy of the home session: where a response goes.

Pure function, seam 2: given the turn's inputs (each with its source), the surfaces the principal has
used (when they last sent an input, whether they can take a message now and unprompted), the home
channel and any target the agent chose, it returns exactly one target.
"""

from __future__ import annotations

from dataclasses import replace

from hypothesis import given
from hypothesis import strategies as st

from agent.message_labels import (
    silent_target, surface_source, surface_target, target_label, trigger_source, undelivered_target)
from gateway.session_home.policy import SurfaceState, TargetInputs, response_target
from gateway.session_home.surface import Surface

TG, DC, APP, HOME = "telegram:111", "discord:555", "desktop:hermes-desktop", "telegram:999"
NOW = 1_000_000.0


def _surfaces(*down: str) -> dict[str, SurfaceState]:
    """Every test surface, all able to take a message except those in *down*."""
    return {surface: SurfaceState(platform=surface.split(":", 1)[0], reachable=surface not in down,
                             unprompted=not surface.startswith("desktop"), last_input_at=NOW - 60)
            for surface in (TG, DC, APP, HOME)}


def _inputs(*sources: dict, down: tuple[str, ...] = (), home: Surface | None = Surface("telegram", HOME),
            agent: dict | None = None) -> TargetInputs:
    return TargetInputs(inputs=sources, surfaces=_surfaces(*down), home_channel=home, agent_target=agent, now=NOW)


def test_an_input_from_a_surface_gets_its_reply_on_that_surface() -> None:
    assert response_target(_inputs(surface_source("discord", DC))) == surface_target("discord", DC)


def test_a_reply_falls_back_to_the_home_channel_when_its_surface_cannot_receive() -> None:
    assert response_target(_inputs(surface_source("desktop", APP), down=(APP,))) == surface_target("telegram", HOME)


def test_a_reply_nothing_can_receive_still_names_a_target_and_is_never_silent() -> None:
    # Only a trigger turn may be silent: a reply the principal asked for still names where it is owed
    # (the home channel, else the asking surface); the delivery records "not delivered" if that refuses.
    assert response_target(_inputs(surface_source("desktop", APP), down=(APP, HOME))) == \
        surface_target("telegram", HOME)
    assert response_target(_inputs(surface_source("desktop", APP), down=(APP,), home=None)) == \
        surface_target("desktop", APP)


def test_a_turn_that_took_in_inputs_from_two_surfaces_replies_to_the_latest() -> None:
    merged = _inputs(surface_source("desktop", APP), surface_source("discord", DC))
    assert response_target(merged) == surface_target("discord", DC)
    assert response_target(_inputs(surface_source("discord", DC), surface_source("desktop", APP))) == \
        surface_target("desktop", APP)


def test_a_merged_turn_whose_latest_surface_cannot_receive_falls_back_to_the_home_channel() -> None:
    merged = _inputs(surface_source("discord", DC), surface_source("desktop", APP), down=(APP,))
    assert response_target(merged) == surface_target("telegram", HOME)


def test_a_trigger_folded_into_a_turn_never_takes_the_reply_from_the_principal() -> None:
    merged = _inputs(surface_source("discord", DC), trigger_source("cron", "cron:email-check"))
    assert response_target(merged) == surface_target("discord", DC)


def test_a_spoken_input_replies_to_the_surface_it_was_spoken_on() -> None:
    assert response_target(_inputs(surface_source("telegram", TG, voice_note=True))) == surface_target("telegram", TG)


def test_a_target_the_agent_chose_wins_over_the_surface_rules() -> None:
    chosen = surface_target("discord", DC, chosen_by="agent")
    assert response_target(_inputs(surface_source("telegram", TG), agent=chosen)) == chosen


def test_the_agent_can_never_choose_silence_for_a_principal_input() -> None:
    silent = {"kind": "silent", "platform": None, "surface": None, "chosen_by": "agent"}
    assert response_target(_inputs(surface_source("telegram", TG), agent=silent)) == surface_target("telegram", TG)


def test_a_target_the_agent_chose_that_cannot_receive_falls_back_to_the_surface_rules() -> None:
    """A surface that can't take the reply now, or one the gateway doesn't know,
    is not where the reply goes; the policy answers as if the agent had chosen nothing."""
    asked = surface_source("telegram", TG)
    down = response_target(_inputs(asked, down=(DC,), agent=surface_target("discord", DC, chosen_by="agent")))
    assert down == surface_target("telegram", TG)
    unknown = response_target(_inputs(asked, agent=surface_target("discord", "discord:404", chosen_by="agent")))
    assert unknown == surface_target("telegram", TG)
    # On a trigger's turn the unprompted rules take over (the most recently active surface).
    on_trigger = response_target(TargetInputs(inputs=(trigger_source("cron", "cron:job"),), surfaces=_surfaces(DC),
                                              home_channel=Surface("telegram", HOME), now=NOW,
                                              agent_target=surface_target("discord", DC, chosen_by="agent")))
    assert on_trigger == surface_target("telegram", TG)


# ── trigger rules ───────────────────────────────────────────────────────────

CRON = trigger_source("cron", "cron:email-check")
WINDOW = 30 * 60


def _trigger(surfaces: dict[str, SurfaceState], *, home: Surface | None = Surface("telegram", HOME),
             silent: bool = False, window: float = WINDOW) -> TargetInputs:
    return TargetInputs(inputs=(CRON,), surfaces=surfaces, home_channel=home, now=NOW, silent=silent,
                        active_window_s=window)


def _seen(platform: str, minutes_ago: float, *, reachable: bool = True, unprompted: bool = True) -> SurfaceState:
    return SurfaceState(platform=platform, reachable=reachable, unprompted=unprompted, last_input_at=NOW - minutes_ago * 60)


def test_a_trigger_output_goes_to_the_most_recently_active_surface() -> None:
    facts = _trigger({TG: _seen("telegram", 20), DC: _seen("discord", 5), HOME: _seen("telegram", 600)})
    assert response_target(facts) == surface_target("discord", DC)


def test_a_surface_the_principal_last_used_outside_the_window_is_not_active() -> None:
    facts = _trigger({DC: _seen("discord", 31), HOME: _seen("telegram", 600)})
    assert response_target(facts) == surface_target("telegram", HOME)


def test_the_window_is_configurable() -> None:
    surfaces = {DC: _seen("discord", 45), HOME: _seen("telegram", 600)}
    assert response_target(_trigger(surfaces, window=60 * 60)) == surface_target("discord", DC)
    assert response_target(_trigger(surfaces, window=10 * 60)) == surface_target("telegram", HOME)


def test_a_surface_that_cannot_take_unprompted_messages_is_never_active() -> None:
    facts = _trigger({APP: _seen("desktop", 1, unprompted=False), TG: _seen("telegram", 10),
                      HOME: _seen("telegram", 600)})
    assert response_target(facts) == surface_target("telegram", TG)


def test_an_active_surface_that_cannot_receive_now_gives_way_to_the_next_active_one() -> None:
    facts = _trigger({DC: _seen("discord", 1, reachable=False), TG: _seen("telegram", 10),
                      HOME: _seen("telegram", 600)})
    assert response_target(facts) == surface_target("telegram", TG)


def test_a_trigger_output_goes_to_the_home_channel_when_no_surface_is_active() -> None:
    assert response_target(_trigger({HOME: _seen("telegram", 600)})) == surface_target("telegram", HOME)
    assert response_target(_trigger({})) == undelivered_target("telegram", HOME)  # nor can the home channel
    assert response_target(_trigger({}, home=None)) == undelivered_target()


def test_a_trigger_output_nothing_can_receive_is_not_delivered_rather_than_silent() -> None:
    """Silence is the trigger turn's own choice (nothing to say); output with nowhere to go is owed to the
    home channel and recorded as not delivered."""
    facts = _trigger({DC: _seen("discord", 1, reachable=False), HOME: _seen("telegram", 600, reachable=False)})
    assert response_target(facts) == undelivered_target("telegram", HOME)


def test_a_trigger_turn_with_nothing_to_say_is_silent() -> None:
    assert response_target(_trigger({DC: _seen("discord", 1), HOME: _seen("telegram", 600)}, silent=True)) == \
        silent_target()


def test_a_principal_input_folded_into_a_trigger_turn_is_answered_on_its_surface() -> None:
    facts = TargetInputs(inputs=(CRON, surface_source("telegram", TG)), now=NOW, silent=True,
                         surfaces={TG: _seen("telegram", 0), DC: _seen("discord", 0)}, home_channel=None)
    assert response_target(facts) == surface_target("telegram", TG)


# ── invariants ──────────────────────────────────────────────────────────────

_SURFACE_IDS = st.sampled_from((TG, DC, APP, HOME, "slack:D9"))


@st.composite
def _source(draw: st.DrawFn) -> dict:
    surface = draw(_SURFACE_IDS)
    return draw(st.sampled_from((
        surface_source(surface.split(":", 1)[0], surface),
        surface_source(surface.split(":", 1)[0], surface, voice_note=True),
        trigger_source("cron", "cron:job"), trigger_source("webhook", "webhook:route"))))


@st.composite
def _facts(draw: st.DrawFn, agent: st.SearchStrategy) -> TargetInputs:
    surfaces = draw(st.dictionaries(_SURFACE_IDS, st.builds(
        SurfaceState, platform=st.sampled_from(("telegram", "discord", "desktop")), reachable=st.booleans(),
        unprompted=st.booleans(), last_input_at=st.none() | st.floats(0, NOW))))
    home = draw(st.none() | _SURFACE_IDS.map(lambda s: Surface(s.split(":", 1)[0], s)))
    return TargetInputs(inputs=tuple(draw(st.lists(_source(), max_size=4))), surfaces=surfaces, home_channel=home,
                        agent_target=draw(agent), now=NOW, silent=draw(st.booleans()),
                        active_window_s=draw(st.floats(0, 4 * WINDOW)))


_AGENT_TARGETS = _SURFACE_IDS.map(lambda s: surface_target(s.split(":", 1)[0], s, chosen_by="agent"))


@given(_facts(st.none() | _AGENT_TARGETS))
def test_the_result_is_always_exactly_one_well_formed_target(facts: TargetInputs) -> None:
    target = response_target(facts)
    assert isinstance(target, dict) and target_label(target) is not None, target
    if target["kind"] == "surface" and target["chosen_by"] == "policy" and _anything_reachable(facts):
        assert facts.surfaces[target["surface"]].reachable, "the policy picked a surface that can't receive"


def _principal_turn(facts: TargetInputs) -> bool:
    return any(source["kind"] == "surface" for source in facts.inputs)


def _anything_reachable(facts: TargetInputs) -> bool:
    """A surface the policy may pick that can receive: for a principal's reply, its latest input's surface
    or the home channel; for a trigger's output, any surface."""
    if not _principal_turn(facts):
        return True
    latest = [s["surface"] for s in facts.inputs if s["kind"] == "surface"][-1]
    candidates = [latest] + ([facts.home_channel.id] if facts.home_channel else [])
    return any(facts.surfaces.get(s) is not None and facts.surfaces[s].reachable for s in candidates)


@given(_facts(st.none() | _AGENT_TARGETS))
def test_only_a_trigger_turn_with_nothing_to_say_is_ever_silent(facts: TargetInputs) -> None:
    if response_target(facts)["kind"] == "silent":
        assert not _principal_turn(facts), "the policy sent nothing for a turn the principal asked for"
        assert facts.silent, "a trigger turn with something to say was recorded as silent"


@given(_facts(st.none()))
def test_a_trigger_output_only_ever_goes_to_an_active_surface_or_the_home_channel(facts: TargetInputs) -> None:
    target = response_target(facts)
    if _principal_turn(facts) or target["kind"] != "surface":
        return
    known = facts.surfaces[target["surface"]]
    active = (known.unprompted and known.last_input_at is not None
              and facts.now - known.last_input_at <= facts.active_window_s)
    assert active or (facts.home_channel is not None and target["surface"] == facts.home_channel.id), target


def _can_receive(facts: TargetInputs, target: dict) -> bool:
    known = facts.surfaces.get(target["surface"])
    return known is not None and known.reachable


@given(_facts(_AGENT_TARGETS))
def test_an_explicit_agent_target_always_wins(facts: TargetInputs) -> None:
    if _can_receive(facts, facts.agent_target):
        assert response_target(facts) == facts.agent_target


@given(_facts(_AGENT_TARGETS))
def test_an_agent_target_that_cannot_receive_is_as_if_none_was_chosen(facts: TargetInputs) -> None:
    if not _can_receive(facts, facts.agent_target):
        assert response_target(facts) == response_target(replace(facts, agent_target=None))

"""The response-target policy of the home session (verygoodapps/hermes-dev#5): where a response goes.

Pure function, seam 2: given the turn's inputs (each with its source), the surfaces the principal has
used (when they last sent an input, whether they can take a message now and unprompted), the home
channel and any target the agent chose, it returns exactly one target.
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from agent.message_labels import silent_target, surface_source, surface_target, target_label, trigger_source
from gateway.session_home_policy import Surface, TargetInputs, response_target

TG, DC, APP, HOME = "telegram:111", "discord:555", "desktop:hermes-desktop", "telegram:999"
NOW = 1_000_000.0


def _surfaces(*down: str) -> dict[str, Surface]:
    """Every test surface, all able to take a message except those in *down*."""
    return {surface: Surface(platform=surface.split(":", 1)[0], reachable=surface not in down,
                             unprompted=not surface.startswith("desktop"), last_input_at=NOW - 60)
            for surface in (TG, DC, APP, HOME)}


def _inputs(*sources: dict, down: tuple[str, ...] = (), home: tuple[str, str] | None = ("telegram", HOME),
            agent: dict | None = None) -> TargetInputs:
    return TargetInputs(inputs=sources, surfaces=_surfaces(*down), home_channel=home, agent_target=agent, now=NOW)


def test_an_input_from_a_surface_gets_its_reply_on_that_surface() -> None:
    assert response_target(_inputs(surface_source("discord", DC))) == surface_target("discord", DC)


def test_a_reply_falls_back_to_the_home_channel_when_its_surface_cannot_receive() -> None:
    assert response_target(_inputs(surface_source("desktop", APP), down=(APP,))) == surface_target("telegram", HOME)


def test_nothing_is_sent_when_neither_the_surface_nor_the_home_channel_can_receive() -> None:
    assert response_target(_inputs(surface_source("desktop", APP), down=(APP, HOME))) == silent_target()
    assert response_target(_inputs(surface_source("desktop", APP), down=(APP,), home=None)) == silent_target()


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
    assert response_target(_inputs(surface_source("telegram", TG), agent=silent_target("agent"))) == \
        silent_target("agent")
    # Even to a surface that can't receive now: the agent asked for it, and a failed send asks again.
    assert response_target(_inputs(surface_source("telegram", TG), down=(DC,), agent=chosen)) == chosen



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
        Surface, platform=st.sampled_from(("telegram", "discord", "desktop")), reachable=st.booleans(),
        unprompted=st.booleans(), last_input_at=st.none() | st.floats(0, NOW))))
    home = draw(st.none() | _SURFACE_IDS.map(lambda s: (s.split(":", 1)[0], s)))
    return TargetInputs(inputs=tuple(draw(st.lists(_source(), max_size=4))), surfaces=surfaces, home_channel=home,
                        agent_target=draw(agent), now=NOW)


_AGENT_TARGETS = _SURFACE_IDS.map(lambda s: surface_target(s.split(":", 1)[0], s, chosen_by="agent")) | \
    st.just(silent_target("agent"))


@given(_facts(st.none() | _AGENT_TARGETS))
def test_the_result_is_always_exactly_one_well_formed_target(facts: TargetInputs) -> None:
    target = response_target(facts)
    assert isinstance(target, dict) and target_label(target) is not None, target
    if target["kind"] == "surface" and target["chosen_by"] == "policy":
        assert facts.surfaces[target["surface"]].reachable, "the policy picked a surface that can't receive"


@given(_facts(_AGENT_TARGETS))
def test_an_explicit_agent_target_always_wins(facts: TargetInputs) -> None:
    assert response_target(facts) == facts.agent_target

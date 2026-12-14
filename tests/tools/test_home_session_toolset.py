"""The ``home_session`` toolset (``set_response_target``) exists only on a home-session turn: "all",
"*" and an unrestricted (None) selection never carry it, so a non-home session's ``tools[]`` is the
same whether or not a profile turns the home session on."""

import pytest

from gateway.session_home import settings
from gateway.session_home.settings import HomeSettings, home_key, register_profile
from gateway.session_home.target import home_turn_toolsets
from tools.schemas import _select_tool_names
from tools.toolsets import HOME_SESSION_TOOLSET, resolve_toolset

TOOL = "set_response_target"


@pytest.mark.parametrize("selection", [["all"], ["*"], None])
def test_every_toolset_selection_leaves_the_home_session_tool_out(selection) -> None:
    assert TOOL not in _select_tool_names(selection, None, quiet_mode=True)


def test_all_does_not_resolve_to_the_home_session_tool() -> None:
    assert TOOL not in resolve_toolset("all") and TOOL in resolve_toolset(HOME_SESSION_TOOLSET)


@pytest.mark.parametrize("enabled", [["all"], ["hermes-telegram"], None])
def test_a_home_turn_adds_the_toolset_to_any_selection(enabled, monkeypatch) -> None:
    monkeypatch.setattr(settings, "_SETTINGS", {})
    monkeypatch.setattr(settings, "_NAMESPACES", {})
    register_profile("pf-toolset", "agent:pf-toolset", HomeSettings(enabled=True))
    selection = home_turn_toolsets(home_key("agent:pf-toolset"), enabled)

    assert TOOL in _select_tool_names(selection, None, quiet_mode=True)
    assert home_turn_toolsets("agent:pf-toolset:telegram:dm:1", enabled) == enabled
    if enabled is None:  # the rest of the selection is still every toolset
        assert _select_tool_names(None, None, quiet_mode=True) <= _select_tool_names(selection, None, quiet_mode=True)

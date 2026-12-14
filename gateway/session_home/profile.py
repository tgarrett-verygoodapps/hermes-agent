"""Registering a profile's ``home_session`` section when its session authority starts."""
from __future__ import annotations

from typing import Any

from gateway.session import _session_key_namespace
from gateway.session_home.settings import HomeSettings, register_profile
from gateway.session_policy import profile_config


def register_authority(runner: Any, name: str, authority: Any) -> None:
    """Read profile *name*'s ``home_session`` section (its own ``config.yaml``, through *authority*)
    and register it under the namespace its keys use: ``agent:main`` on a standalone gateway,
    ``agent:<name>`` multiplexed (``RoutingIdentity.session_key_profile``)."""
    multiplexed = bool(getattr(getattr(runner, 'config', None), 'multiplex_profiles', False))
    namespace = _session_key_namespace(name if multiplexed else None)
    register_profile(str(authority.profile_id), namespace, HomeSettings.from_config(profile_config(authority)))

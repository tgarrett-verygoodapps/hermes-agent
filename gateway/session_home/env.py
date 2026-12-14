"""The source a home-session turn's session variables name: the surface "here" means.

On the home session it is the surface the policy answers the current input on: an app's input names
the apps (the local view a Desktop session binds), so what the turn schedules for "here" or "origin"
reaches them, not the DM the home session first heard from.
"""
from __future__ import annotations

from typing import Any

from agent.message_labels import surface_source
from gateway.session_authorities import active_authority
from gateway.session_detached import session_env_source
from gateway.session_home.policy import SurfaceState, TargetInputs, response_target
from gateway.session_home.settings import is_home_key
from gateway.session_home.surface import app_surface_of, source_surface
from gateway.session_local_recovery import local_source


def env_source(runner: Any, context: Any) -> Any:
    """``session_env_source`` of the turn's *context*; on the home session, the answering surface's."""
    source = session_env_source(runner, context.source)
    found = source_surface(source) if is_home_key(context.session_key) else None
    if found is None:
        return source
    target = response_target(TargetInputs(inputs=(surface_source(found.platform, found.id),),
                                          surfaces={found.id: SurfaceState(platform=found.platform, reachable=True)}))
    if target.get('surface') != found.id or app_surface_of(source) is None:
        return source
    return local_source(active_authority(runner), context.session_id, source.user_id)

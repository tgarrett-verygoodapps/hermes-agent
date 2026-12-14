"""Delivering the home session's replies where the response-target policy says.

A turn on the home key does not reply through the adapter that received its input. Once the turn ran,
:func:`plan_home_reply` gathers what the policy needs (``gateway.session_home.policy``): the turn's
inputs in the order it took them in (``gateway.session_home.folded``), the surfaces each could go to
(``gateway.session_home.routes``), the home channel, and the target the agent chose, if any. After the
turn settled, the drain calls :func:`deliver_reply`: it asks the policy, sends to the answer, asks again
with a surface that refused marked unreachable (the home channel next, then nothing), and records the
target the reply actually reached on the turn's assistant message. The adapter task that received the
input then has nothing left to send. A reply on an app surface needs no send: the attached apps read
every turn on the session's event stream.

A turn that answers no principal input (a trigger's turn, a background result) is planned too: the
policy's unprompted rules send it to the most recently active surface, else the home channel, and a
turn that ended on nothing (the silence marker) is recorded as silent with nothing sent. A response
nothing could take is recorded as not delivered, naming where it was owed. Nothing is copied into any
per-surface session.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from agent.message_labels import (
    RESPONSE_TARGET, silent_target, stamped_message_uid, stamped_target, surface_target, undelivered_target)
from gateway.response_filters import is_intentional_silence_response
from gateway.session_home.activity import authority_activity, record_activity, viewer_surfaces
from gateway.session_home.folded import turn_inputs, turn_records
from gateway.session_home.policy import SurfaceState, TargetInputs, response_target
from gateway.session_home.routes import SurfaceRoute, home_channel_route, surface_route
from gateway.session_home.settings import settings_for
from gateway.session_home.surface import Surface, app_surface_of, source_surface
from gateway.session_home.turn import home_replies, home_turn
from gateway.session_ingress import send_reply
from gateway.session_persistence import authority_persistence

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SettledTurn:
    """A home-session turn the drain executed, as ``execute_admission`` hands it over."""

    authority: Any
    live: Any
    ref: Any
    admission_id: str
    event: Any
    home: Any  # the turn's execution home (``_execution_scope``)
    ran: bool  # a turn ran (not a command's answer)
    response: Any


@dataclass(frozen=True)
class HomeReply:
    """The delivery plan of one settled home-session turn."""

    ref: Any
    route_key: str
    home: Any  # the turn's execution home (``_execution_scope``)
    inputs: tuple[dict[str, Any], ...]
    routes: Mapping[str, SurfaceRoute]
    home_channel: Optional[Surface]
    agent_target: Optional[dict[str, Any]]
    reply_uid: Optional[str] = None  # the ``message_uid`` of the turn's own reply, when it stamped one
    silent: bool = False  # the turn ended with nothing to say
    active_window_s: float = 30 * 60.0


def _known_routes(authority: Any, routes: dict[str, SurfaceRoute]) -> None:
    """Add a route for every surface the activity store knows. An agent's chosen target gets no route of
    its own: it was one of these (``gateway.session_home.target``), and one that is not has no route,
    so the policy treats it as unable to receive and answers without it."""
    for surface, activity in authority_activity(authority).items():
        if surface not in routes and (route := surface_route(authority, Surface(activity.platform, surface))):
            routes[surface] = route


def _is_silence(response: Any) -> bool:
    text = response if isinstance(response, str) else getattr(response, 'text', response)
    return not text or is_intentional_silence_response(text)


def plan_reply(authority: Any, live: Any, ref: Any, event: Any, home: Any, response: Any = None) -> Optional[HomeReply]:
    """The delivery plan of a home turn (a principal's input, a trigger, a background result), else
    None (the turn keeps the delivery it had)."""
    turn = home_turn.get()
    settings = settings_for(getattr(live, 'route', None))
    records = turn_records(event)
    if turn is None or settings is None or not records:
        return None
    routes: dict[str, SurfaceRoute] = {}
    for inp in turn_inputs(event):
        found = source_surface(inp.source)
        if found is not None:
            app = app_surface_of(inp.source) is not None
            routes[found.id] = SurfaceRoute(found, None if app else authority.runner._adapter_for_source(inp.source),
                                            None if app else inp)
    channel = home_channel_route(authority, settings)
    if channel is not None:
        routes.setdefault(channel.surface.id, channel)
    chosen = stamped_target(turn.agent) if turn.agent is not None else None
    reply_uid = stamped_message_uid(turn.agent) if turn.agent is not None else None
    agent_target = chosen if chosen is not None and chosen.get('chosen_by') == 'agent' else None
    _known_routes(authority, routes)
    return HomeReply(ref=ref, route_key=live.route, home=home, inputs=tuple(records), routes=routes,
                     home_channel=None if channel is None else channel.surface, agent_target=agent_target,
                     reply_uid=reply_uid, silent=_is_silence(response), active_window_s=settings.active_window_s)


async def plan_home_reply(turn: SettledTurn) -> bool:
    """Record the principal's activity per surface, and when a turn ran (a principal's input, or an
    unprompted one: a trigger, a background result, silent or not), hand its reply to the drain's
    policy delivery. True when the reply is planned here."""
    await record_activity(turn.authority, turn.ref.session_id, turn.event)
    if not turn.ran:
        return False  # a command's answer or nothing: no turn ran, the reply goes out as before
    if not turn.response and not turn.event.internal:
        await _record_streamed(turn)
        return False  # a principal's turn with nothing to send keeps the path it had
    plan = plan_reply(turn.authority, turn.live, turn.ref, turn.event, turn.home, turn.response)
    if plan is None:
        return False
    home_replies(turn.authority)[turn.admission_id] = plan
    return True


async def _record_streamed(turn: SettledTurn) -> None:
    """A principal's turn that stamped a reply yet left nothing to send streamed it to the asking surface
    while it ran (``streaming.enabled``), before any choice could move it: record that surface."""
    ctx = home_turn.get()
    agent = ctx.agent if ctx is not None else None
    uid = stamped_message_uid(agent) if agent is not None else None
    inputs = turn_inputs(turn.event)
    asking = source_surface(inputs[-1].source) if inputs else None
    if uid is None or asking is None or settings_for(getattr(turn.live, 'route', None)) is None:
        return
    target = surface_target(asking.platform, asking.id)
    if stamped_target(agent) != target:
        await _write_target(turn.authority, turn.ref, uid, target)


def _surfaces(authority: Any, plan: HomeReply, down: set[str]) -> dict[str, SurfaceState]:
    activity = authority_activity(authority)
    apps = viewer_surfaces(authority, plan.ref.session_id)
    found = {}
    for surface, route in plan.routes.items():
        if route.app:
            reachable = surface in apps
        else:
            reachable = route.adapter is not None and bool(getattr(route.adapter, 'is_connected', False))
        known = activity.get(surface)
        found[surface] = SurfaceState(platform=route.surface.platform, reachable=reachable and surface not in down,
                                      unprompted=known.unprompted if known else not route.app,
                                      last_input_at=known.last_input_at if known else None)
    return found


async def send_to_surface(authority: Any, route_key: str, route: SurfaceRoute, response: Any,
                          home: Any = None, *, session_id: str) -> bool:
    """Send a home-session *response* along *route*; True once accepted. *home* is the turn's
    execution home (``_execution_scope``), None outside a turn. An app takes it only while one of its
    viewers is attached to *session_id* (it reads the turn on the session's event stream): there is no
    push to a closed app."""
    if route.app:
        return route.surface.id in viewer_surfaces(authority, session_id)
    try:
        return await send_reply(authority, route.adapter, route.event, route_key, response, home, speak=True)
    except Exception:  # health: allow BLE001 -- a refused send falls back to the next target
        logger.warning('Home-session reply to %s failed', route.surface.platform, exc_info=True)
        return False


async def _record(authority: Any, plan: HomeReply, target: dict[str, Any]) -> None:
    """Record *target* on the turn's own reply; a turn that stamped none (a failed model call) records
    nothing, so no earlier reply's record is ever rewritten."""
    if plan.reply_uid is not None:
        await _write_target(authority, plan.ref, plan.reply_uid, target)


async def _write_target(authority: Any, ref: Any, reply_uid: str, target: dict[str, Any]) -> None:
    messages = authority_persistence(authority).messages
    try:
        await asyncio.to_thread(messages.set_message_display_metadata_key, authority.physical_target(ref),
                                message_uid=reply_uid, key=RESPONSE_TARGET, value=target)
    except Exception:  # health: allow BLE001 -- the reply went out; only its record is missing
        logger.warning('Could not record the home-session response target', exc_info=True)


async def deliver_reply(authority: Any, admission_id: str, response: Any) -> bool:
    """Send the settled reply of *admission_id* where the policy says and record where it went.
    False when no plan exists (the reply goes out as before); True once handled, sent or not. The
    turn's crash marker is released by ``deliver_settled``, which runs next."""
    plan = home_replies(authority).pop(admission_id, None)
    if plan is None:
        return False
    target = await _deliver(authority, plan, response)
    await _record(authority, plan, target)
    return True


async def _deliver(authority: Any, plan: HomeReply, response: Any) -> dict[str, Any]:
    """Ask the policy, send, and on a refusal ask again with that surface unreachable; the agent's
    own choice stands only until it is refused. Returns the target the reply reached."""
    down: set[str] = set()
    agent_target = plan.agent_target
    text = response if isinstance(response, str) else getattr(response, 'text', response)
    while True:
        facts = TargetInputs(inputs=plan.inputs, surfaces=_surfaces(authority, plan, down),
                             home_channel=plan.home_channel, agent_target=agent_target, now=time.time(),
                             silent=plan.silent, active_window_s=plan.active_window_s)
        target = response_target(facts)
        surface = target.get('surface')
        if target['kind'] != 'surface':
            return target  # silent (a trigger with nothing to say) or not delivered (nowhere to go)
        if not text:
            return silent_target()
        route = plan.routes.get(surface)
        if surface in down or route is None:
            return undelivered_target(target['platform'], surface)  # nothing left takes it
        if await send_to_surface(authority, plan.route_key, route, response, plan.home,
                                 session_id=plan.ref.session_id):
            return target
        down.add(str(surface))
        agent_target = None


def drop_reply(authority: Any, admission_id: str) -> None:
    """The turn never settled (unknown, discarded): its reply is not owed."""
    home_replies(authority).pop(admission_id, None)

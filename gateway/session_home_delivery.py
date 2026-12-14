"""Delivering the home session's replies where the response-target policy says.

A turn on the home key that answers a principal input does not reply through the adapter that
received the input. Once the turn ran, :func:`plan_reply` gathers what the policy needs
(``gateway.session_home_policy``): the turn's inputs in the order it took them in (the opening input,
then any a steer or redirect folded in, :func:`note_folded_input`), the surfaces each could go to,
the home channel, and the target the agent chose, if any. After the turn settled, the drain calls
:func:`deliver_reply`: it asks the policy, sends to the answer, asks again with a surface that refused
marked unreachable (the home channel next, then nothing), and records the target the reply actually
reached on the turn's assistant message. The adapter task that received the input then has nothing
left to send. A reply on an app surface needs no send: the attached apps read every turn on the
session's event stream.

A turn that answers no principal input (a trigger's turn, a background result) is planned too: the
policy's unprompted rules send it to the most recently active surface, else the home channel, and a
turn that ended on nothing (the silence marker) is recorded as silent with nothing sent. Any known
surface can be a target (:func:`surface_route`: the turn's inputs, every surface in the activity
store, the home channel); the agent can choose among those same surfaces (``gateway.session_home_target``).
Nothing is copied into any per-surface session.

The same module records the principal's activity per surface (``gateway.session_home_activity``) and
names, for a turn's session variables, the surface "here" means (:func:`env_source`).
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Optional

from agent.message_labels import (
    RESPONSE_TARGET, silent_target, stage_input_source, stamped_target, surface_source, withdraw_input_source)
from gateway.session_home import home_key, is_home_key, namespace_of, settings_for
from gateway.session_home_policy import Surface, TargetInputs, response_target

logger = logging.getLogger(__name__)


@dataclass
class HomeTurn:
    """The home-session turn this execution runs (bound for the turn by ``execute_admission``)."""

    authority: Any
    ref: Any
    agent: Any = None


home_turn: ContextVar[Optional[HomeTurn]] = ContextVar('home_turn', default=None)


def open_turn(authority: Any, live: Any, ref: Any) -> Any:
    """Bind a :class:`HomeTurn` when *live* is the home session; returns the reset token (or None)."""
    return home_turn.set(HomeTurn(authority, ref)) if is_home_key(getattr(live, 'route', None)) else None


def close_turn(token: Any) -> None:
    if token is not None:
        home_turn.reset(token)


def bind_agent(agent: Any, session_key: Optional[str], current: Optional[tuple[str, str]] = None) -> None:
    """The agent running the bound home turn (its choice of target is read after the turn), answering an
    input from *current* (``(platform, surface)``): it may name any surface the home session uses."""
    turn = home_turn.get()
    if turn is not None:
        turn.agent = agent
        from gateway.session_home_target import arm_turn_surfaces
        arm_turn_surfaces(agent, turn.authority, session_key, current)


# ── inputs ─────────────────────────────────────────────────────────────────────

def _source_surface(source: Any) -> Optional[tuple[str, str]]:
    """``(platform, surface id)`` of a home-session input's source."""
    from gateway.session_home_labels import turn_surface
    found = turn_surface(source)
    return None if found is None else (found[0], found[1])


def _surface_of(event: Any) -> Optional[tuple[str, str]]:
    return _source_surface(getattr(event, 'source', None))


def _input_record(event: Any) -> Optional[dict[str, Any]]:
    found = _surface_of(event)
    return None if found is None else surface_source(*found)


def stage_folded_input(session_key: Any, agent: Any, event: Any) -> Optional[dict[str, Any]]:
    """Before *event*'s text is steered into (or redirects) the running home turn: stage its source
    for the mid-turn message the agent builds from it. Returns what was staged, for
    :func:`withdraw_folded_input` when the verb refuses."""
    record = _input_record(event) if is_home_key(session_key) and agent is not None else None
    if record is not None:
        stage_input_source(agent, record)
    return record


def withdraw_folded_input(agent: Any, staged: Optional[dict[str, Any]]) -> None:
    if staged is not None and agent is not None:
        withdraw_input_source(agent, staged)


def note_folded_input(session_key: Any, running: Any, event: Any) -> None:
    """*event* joined the running home turn: its reply now answers *event* too. Recorded on every
    event the running one was rewritten from, so the execution's own event sees it."""
    if not is_home_key(session_key) or running is None or running is event:
        return
    event._home_folded_at = time.time()
    node = running
    while node is not None:
        node._home_folded = [*getattr(node, '_home_folded', ()), event]
        node = getattr(node, '_rewritten_from', None)


def _turn_inputs(event: Any) -> list[Any]:
    """The principal inputs a turn took in, in order: its opening input, then each folded one."""
    opener = [] if getattr(event, 'internal', False) else [event]
    return [*opener, *getattr(event, '_home_folded', ())]


def _turn_records(event: Any) -> list[dict[str, Any]]:
    """The source records of every input a turn took in, in order: an unprompted opener's (a trigger,
    a background result) first, then each principal input's."""
    from gateway.session_home_trigger import unprompted_source
    opener = unprompted_source(event) if getattr(event, 'internal', False) else None
    records = [] if opener is None else [opener]
    return records + [record for inp in _turn_inputs(event) if (record := _input_record(inp)) is not None]


# ── activity ───────────────────────────────────────────────────────────────────

def _viewer_surfaces(authority: Any, ref: Any) -> dict[str, bool]:
    """App surface -> whether one of its attached viewers can alert."""
    from gateway.session_home_app import surface_for_client
    from gateway.session_presence import viewers
    found: dict[str, bool] = {}
    for viewer in viewers(authority, ref.session_id):
        surface = surface_for_client(viewer)
        found[surface] = found.get(surface, False) or viewer.get('can_alert') is True
    return found


def _arrived_at(event: Any) -> float:
    folded = getattr(event, '_home_folded_at', None)
    if isinstance(folded, float):
        return folded
    stamp = getattr(event, 'timestamp', None)
    return stamp.timestamp() if hasattr(stamp, 'timestamp') else time.time()


async def record_activity(authority: Any, ref: Any, event: Any) -> None:
    """Record, per surface, the principal inputs this home turn took in."""
    from gateway.session_home_activity import record_input
    from gateway.session_home_app import app_surface_of
    from gateway.session_persistence import authority_persistence
    inputs = [(found, inp) for inp in _turn_inputs(event) if (found := _surface_of(inp)) is not None]
    if not inputs:
        return
    apps = _viewer_surfaces(authority, ref)
    state_meta = authority_persistence(authority).state_meta

    def write() -> None:
        for (platform, surface), inp in inputs:
            unprompted = apps.get(surface, False) if app_surface_of(inp.source) else True
            record_input(state_meta, platform, surface, _arrived_at(inp), unprompted)
    await asyncio.to_thread(write)


# ── the plan ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class SurfaceRoute:
    """One surface a home-session response can go to, and how: an adapter and an event addressed to its
    chat, or (``app``) the apps attached to the session, which read every turn on its event stream."""

    platform: str
    adapter: Any
    event: Any
    app: bool = False



@dataclass
class HomeReply:
    ref: Any
    route_key: str
    home: Any  # the turn's execution home (``_execution_scope``)
    inputs: tuple[dict[str, Any], ...]
    routes: dict[str, SurfaceRoute]
    home_channel: Optional[tuple[str, str]]
    agent_target: Optional[dict[str, Any]]
    activity: dict[str, Any] = field(default_factory=dict)
    silent: bool = False  # the turn ended with nothing to say
    active_window_s: float = 30 * 60.0


def home_replies(authority: Any) -> dict[str, HomeReply]:
    """admission -> the reply the drain delivers for it once it settled."""
    found = getattr(authority, 'home_replies', None)
    if found is None:
        found = authority.home_replies = {}
    return found


def _home_channel_route(authority: Any, settings: Any) -> Optional[tuple[str, str, SurfaceRoute]]:
    """``(platform, surface, route)`` of the home channel the profile's replies fall back to."""
    from gateway.config import Platform
    from gateway.platforms.event import MessageEvent
    from gateway.session import SessionSource
    runner = authority.runner
    config = getattr(runner, 'config', None)
    candidates = [settings.home_channel] if settings.home_channel else list(settings.principals)
    for name in candidates:
        try:
            platform = Platform(name)
        except ValueError:
            continue
        channel = config.get_home_channel(platform) if config is not None else None
        if channel is None or not channel.chat_id:
            continue
        source = SessionSource(platform=platform, chat_id=str(channel.chat_id), chat_type='dm',
                               thread_id=channel.thread_id, user_id=channel.user_id, chat_name=channel.name)
        event = MessageEvent(text='', source=source)
        return name, f'{name}:{channel.chat_id}', SurfaceRoute(name, runner._adapter_for_source(source), event)
    return None


def surface_route(authority: Any, platform: str, surface: str) -> Optional[SurfaceRoute]:
    """How to reach *surface* (``"<platform>:<chat id>"``, or an app surface ``"<kind>:<name>"``) on
    *authority*'s home session, else None (a platform this gateway does not serve). A messaging surface
    is addressed as the principal's DM with that chat; an app surface is the attached apps. The route
    any home-session response takes to a target the policy (or the agent) picked; send it with
    :func:`send_to_surface`."""
    from gateway.config import Platform
    from gateway.platforms.event import MessageEvent
    from gateway.session import SessionSource
    from gateway.session_client import CLIENT_KINDS
    if platform in CLIENT_KINDS or platform == 'app':
        return SurfaceRoute(platform, None, None, app=True)
    prefix, _, chat_id = surface.partition(':')
    try:
        known = Platform(platform)
    except ValueError:
        return None
    if prefix != platform or not chat_id:
        return None
    namespace = namespace_of(authority)
    settings = settings_for(home_key(namespace)) if namespace else None
    principal = settings.principals.get(platform) if settings is not None else None
    source = SessionSource(platform=known, chat_id=chat_id, chat_type='dm', user_id=principal)
    adapter = authority.runner._adapter_for_source(source)
    return None if adapter is None else SurfaceRoute(platform, adapter, MessageEvent(text='', source=source))


def _known_routes(authority: Any, plan_routes: dict[str, SurfaceRoute]) -> None:
    """Add a route for every surface the activity store knows. An agent's chosen target gets no route of
    its own: it was one of these (``gateway.session_home_target``), and one that is not has no route,
    so the policy treats it as unable to receive and answers without it."""
    from gateway.session_home_activity import read_activity
    from gateway.session_persistence import authority_persistence
    known = {surface: activity.platform
             for surface, activity in read_activity(authority_persistence(authority).state_meta).items()}
    for surface, platform in known.items():
        if surface not in plan_routes and (route := surface_route(authority, platform, surface)) is not None:
            plan_routes[surface] = route


def _is_silence(response: Any) -> bool:
    from gateway.response_filters import is_intentional_silence_response
    text = response if isinstance(response, str) else getattr(response, 'text', response)
    return not text or is_intentional_silence_response(text)


def plan_reply(authority: Any, live: Any, ref: Any, event: Any, home: Any, response: Any = None) -> Optional[HomeReply]:
    """The delivery plan of a home turn (a principal's input, a trigger, a background result), else
    None (the turn keeps the delivery it had)."""
    turn = home_turn.get()
    settings = settings_for(getattr(live, 'route', None))
    records = _turn_records(event)
    if turn is None or settings is None or not records:
        return None
    from gateway.session_home_app import app_surface_of
    routes: dict[str, SurfaceRoute] = {}
    for inp in _turn_inputs(event):
        found = _surface_of(inp)
        if found is not None:
            app = app_surface_of(inp.source) is not None
            routes[found[1]] = SurfaceRoute(
                found[0], None if app else authority.runner._adapter_for_source(inp.source), inp, app)
    channel = _home_channel_route(authority, settings)
    if channel is not None:
        routes.setdefault(channel[1], channel[2])
    chosen = stamped_target(turn.agent) if turn.agent is not None else None
    agent_target = chosen if chosen is not None and chosen.get('chosen_by') == 'agent' else None
    _known_routes(authority, routes)
    return HomeReply(ref=ref, route_key=live.route, home=home, inputs=tuple(records), routes=routes,
                     home_channel=None if channel is None else (channel[0], channel[1]), agent_target=agent_target,
                     silent=_is_silence(response), active_window_s=settings.active_window_minutes * 60)


def _surfaces(authority: Any, plan: HomeReply, down: set[str]) -> dict[str, Surface]:
    from gateway.session_home_activity import read_activity
    from gateway.session_persistence import authority_persistence
    activity = read_activity(authority_persistence(authority).state_meta)
    apps = _viewer_surfaces(authority, plan.ref)
    found = {}
    for surface, route in plan.routes.items():
        if route.app:
            reachable = surface in apps
        else:
            reachable = route.adapter is not None and bool(getattr(route.adapter, 'is_connected', False))
        known = activity.get(surface)
        found[surface] = Surface(platform=route.platform, reachable=reachable and surface not in down,
                                 unprompted=known.unprompted if known else not route.app,
                                 last_input_at=known.last_input_at if known else None)
    return found


async def send_to_surface(authority: Any, route_key: str, route: SurfaceRoute, response: Any,
                          home: Any = None) -> bool:
    """Send a home-session *response* along *route* (:func:`surface_route`); True once accepted.
    *home* is the turn's execution home (``_execution_scope``), None outside a turn."""
    if route.app:
        return True  # the attached apps read the turn on the session's event stream
    from gateway.session_ingress import _adapter_turn, _execution_scope, deliver_response
    try:
        with await _execution_scope(authority, home), _adapter_turn(route.adapter, route.event):
            return await deliver_response(route.adapter, route.event, route_key, response)
    except Exception:  # health: allow BLE001 -- a refused send falls back to the next target
        logger.warning('Home-session reply to %s failed', route.platform, exc_info=True)
        return False


async def _record(authority: Any, ref: Any, target: dict[str, Any]) -> None:
    from gateway.session_persistence import authority_persistence
    messages = authority_persistence(authority).messages
    try:
        await asyncio.to_thread(messages.set_latest_display_metadata_key, authority.physical_target(ref),
                                role='assistant', key=RESPONSE_TARGET, value=target)
    except Exception:  # health: allow BLE001 -- the reply went out; only its record is missing
        logger.warning('Could not record the home-session response target', exc_info=True)


async def deliver_reply(authority: Any, admission_id: str, response: Any) -> bool:
    """Send the settled reply of *admission_id* where the policy says and record where it went.
    False when no plan exists (the reply goes out as before); True once handled, sent or not."""
    plan = home_replies(authority).pop(admission_id, None)
    if plan is None:
        return False
    try:
        target = await _deliver(authority, plan, response)
        await _record(authority, plan.ref, target)
    finally:
        from gateway.session_ingress import _held_markers, _release_turn_marker
        held = _held_markers(authority).pop(admission_id, None)
        if held is not None:
            await _release_turn_marker(authority, held)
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
        if target['kind'] == 'silent':
            return target
        route = plan.routes.get(surface)
        if not text or surface in down or route is None:
            return silent_target()  # nothing to send, or nothing left that takes it: nothing was sent
        if await send_to_surface(authority, plan.route_key, route, response, plan.home):
            return target
        down.add(str(surface))
        agent_target = None


def drop_reply(authority: Any, admission_id: str) -> None:
    """The turn never settled (unknown, discarded): its reply is not owed."""
    home_replies(authority).pop(admission_id, None)


# ── "here" ─────────────────────────────────────────────────────────────────────

def env_source(runner: Any, context: Any) -> Any:
    """The source a turn's session variables name (``session_env_source``). On the home session it is
    the surface the policy answers the current input on: an app's input names the apps (the local
    view a Desktop session binds), so what the turn schedules for "here" or "origin" reaches them, not
    the DM the home session first heard from."""
    from gateway.session_detached import session_env_source
    source, session_key, session_id = session_env_source(runner, context.source), context.session_key, context.session_id
    found = _source_surface(source) if is_home_key(session_key) else None
    if found is None:
        return source
    platform, surface = found
    target = response_target(TargetInputs(inputs=(surface_source(platform, surface),),
                                          surfaces={surface: Surface(platform=platform, reachable=True)}))
    from gateway.session_home_app import app_surface_of
    if target.get('surface') != surface or app_surface_of(source) is None:
        return source
    from gateway.session_authorities import active_authority
    from gateway.session_local_recovery import local_source
    return local_source(active_authority(runner), session_id, source.user_id)

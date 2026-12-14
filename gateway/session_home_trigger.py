"""Triggers into the home session: a scheduled job's run joins the home session's queue as an input
whose source is the trigger, instead of running in a session of its own.

A job is a trigger when the profile's ``home_session.cron_jobs`` names it (by name or id): a
config-only opt-in, so the job definition, the ``cronjob`` tool schema and every job that is not named
stay exactly as they were. The fire still reaches the owner through ``cron.submit``
(``gateway.session_cron.operation``), from the in-process ticker or a CLI ``hermes cron run`` alike;
for a trigger the owner builds the job's prompt (gates, script, skills, injection scan: the scheduler's
own ``_prepare_job_prompt``) and admits it into the home session through the existing internal-event
path (``SessionAuthority.admit_automation``), which queues and never interrupts or steers. The fire is
done once the input is queued: the firer books it as a silent success and delivers nothing itself.
The home turn's output goes where the response-target policy's unprompted rules say
(``gateway.session_home_delivery``).

A webhook route is a trigger the same way, when ``home_session.webhook_routes`` names it: each delivery
is admitted here (:func:`admit_webhook_trigger`) instead of getting a session of its own, and the
route's ``deliver`` / ``mirror_to_session`` options do not apply to it.

A trigger borrows no committed human input (a brand-new home session has none): its admission rides
``local_automation_v1`` on the home session's own source (:func:`snapshot_home_trigger`), and the home
session is created when the first trigger finds none (:func:`home_source`).
"""
from __future__ import annotations

import asyncio
import json
import logging
from copy import deepcopy
from typing import Any, Mapping, Optional

from agent.message_labels import INPUT_SOURCE, trigger_source
from gateway.session_home import home_key, is_home_key, namespace_of, settings_of

logger = logging.getLogger(__name__)

PRODUCER = 'home-trigger'
TRIGGER_METADATA = 'home_trigger'  # the trigger's input-source record, on the admitted event
# A run that ended before any input was made (a script's wakeAgent=false gate, an empty prompt): the
# receipt the firer polls names this, and status answers it from memory once.
_EARLY = 'home-trigger-early:'


def settings_for_authority(authority: Any) -> Any:
    return settings_of(namespace_of(authority))


def _home_key_of(authority: Any) -> Optional[str]:
    """The home key of *authority*'s profile, or None when it has no registered namespace."""
    namespace = namespace_of(authority)
    return home_key(namespace) if namespace else None


def trigger_name(job: Mapping[str, Any]) -> str:
    return 'cron:' + str(job.get('name') or job.get('id'))


def trigger_identity(key: str, request_id: str) -> str:
    """The admission identity of one fire (*request_id* is the cron admission's ``cron:<job>:<run>``),
    so a retried fire of the same run dedupes onto the input already queued."""
    return json.dumps([PRODUCER, key, request_id], separators=(',', ':'))


def is_trigger_identity(identity: Any) -> bool:
    try:
        parts = json.loads(identity) if isinstance(identity, str) else None
    except ValueError:
        return False
    return isinstance(parts, list) and len(parts) == 3 and parts[0] == PRODUCER


# ── admission ──────────────────────────────────────────────────────────────────

def _synthesized_source(authority: Any, settings: Any) -> Any:
    """A principal DM source for a home session no input has reached yet: the home channel's platform
    first, else the first mapped platform. A Telegram DM's chat is its user; on platforms where it is
    not, the chat id is only the session's recorded origin: every reply goes where the policy says."""
    from gateway.config import Platform
    from gateway.session import SessionSource
    config = getattr(authority.runner, 'config', None)
    names = [settings.home_channel] if settings.home_channel in settings.principals else []
    for name in [*names, *settings.principals]:
        try:
            platform = Platform(name)
        except ValueError:
            continue
        principal = settings.principals[name]
        channel = config.get_home_channel(platform) if config is not None else None
        chat_id = str(channel.chat_id) if channel is not None and channel.chat_id and name == 'telegram' else principal
        return SessionSource(platform=platform, chat_id=chat_id, chat_type='dm', user_id=principal)
    return None


def home_source(authority: Any, settings: Any, key: str) -> Any:
    """The source the home session's trigger turns run under: the live session's own, else its routing
    entry's recorded origin, else (no home session yet) a principal DM source that starts it."""
    entry = authority.runner.session_store.lookup_by_session_key(key)
    if entry is not None:
        live = authority.sessions.get(authority.logical_owner(entry.session_id))
        if live is not None and live.route == key:
            return live.source
        restored = authority.runner._restored_source(entry)
        if restored is not None:
            return restored
    return _synthesized_source(authority, settings)


async def admit_trigger(authority: Any, text: str, record: Mapping[str, Any], request_id: str,
                        replay: Any = None) -> Any:
    """Queue *text* into the profile's home session as an input from trigger *record*. Returns the
    admission row (an existing one for a retried fire; *replay*, an ``AdmissionReplay``, says which)."""
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.session_detached import route_entry
    from persistence.core.errors import AuthorityRefusal
    namespace = namespace_of(authority)
    settings = settings_of(namespace)
    if settings is None or not namespace:
        raise AuthorityRefusal('not_found')
    key = home_key(namespace)
    source = home_source(authority, settings, key)
    if source is None or authority.runner.session_store._generate_session_key(source) != key:
        raise AuthorityRefusal('not_found')  # no principal mapped on a platform this gateway serves
    sid, route = await asyncio.to_thread(authority._reserve_route, source)
    ref = authority._publish_route(source, sid, route)
    live = authority.sessions[ref.session_id]
    entry = route_entry(authority, key)
    identity = trigger_identity(key, request_id)
    event = MessageEvent(text=text, message_type=MessageType.TEXT, source=live.source, internal=True,
                         allow_gateway_control=False, message_id=identity,
                         metadata={'gateway_session_key': key, 'gateway_session_id': entry.session_id,
                                   TRIGGER_METADATA: dict(record)})
    return await authority.admit_automation(authority.runner._adapter_for_source(live.source), event, identity,
                                            replay=replay)


def snapshot_home_trigger(authority: Any, adapter: Any, event: Any, identity: str, entry: Any) -> tuple:
    """The admission payload of a trigger's input into the home session (``snapshot_automation``):
    ``local_automation_v1`` on the home session's own source, the trigger recorded in its descriptor.
    Nothing is borrowed from an earlier input, so a home session with none takes it too."""
    from persistence.core.errors import AuthorityRefusal
    record = event.metadata.get(TRIGGER_METADATA)
    if (not is_home_key(entry.session_key) or not is_trigger_identity(identity) or not isinstance(record, Mapping)
            or record.get('kind') != 'trigger' or not isinstance(record.get('trigger'), str)
            or adapter is None or authority.runner._adapter_for_source(event.source) is not adapter):
        raise AuthorityRefusal('invalid_params')
    descriptor = {'identity': identity, 'owner': authority.logical_owner(entry.session_id),
                  'route': entry.session_key, 'target': entry.session_id,
                  TRIGGER_METADATA: trigger_source(str(record.get('platform')), record['trigger'])}
    return {'text': event.text, 'local_automation_v1': descriptor}, entry


def restore_trigger(event: Any, descriptor: Mapping[str, Any]) -> Any:
    """A restored trigger admission's event carries its trigger again; it expects no reply, so a turn
    that ends on the silence marker stays silent."""
    record = descriptor.get(TRIGGER_METADATA)
    if isinstance(record, Mapping):
        event.metadata[TRIGGER_METADATA] = deepcopy(dict(record))
        event.reply_expected = False
    return event


# ── the input's source ─────────────────────────────────────────────────────────

def unprompted_source(event: Any) -> Optional[dict[str, Any]]:
    """The source record of an input on the home session that no principal sent: the trigger's own,
    or, for another producer's result (a background process, a delegation), one naming that
    producer. None for anything else (a principal's input, any other session)."""
    metadata = getattr(event, 'metadata', None) or {}
    if not getattr(event, 'internal', False) or not is_home_key(metadata.get('gateway_session_key')):
        return None
    record = metadata.get(TRIGGER_METADATA)
    if isinstance(record, Mapping) and record.get('kind') == 'trigger':
        return dict(record)
    origin = event.turn_origin() if hasattr(event, 'turn_origin') else None
    return trigger_source('background', f"background:{origin or 'notification'}")


def trigger_input_metadata(event: Any) -> dict[str, Any]:
    """The user row's display metadata an unprompted home input adds: its source."""
    record = unprompted_source(event)
    return {INPUT_SOURCE: record} if record is not None else {}


# ── cron ───────────────────────────────────────────────────────────────────────

def cron_trigger_job(authority: Any, job_id: str) -> Optional[dict[str, Any]]:
    """The job *job_id* when the owning profile runs it as a home-session trigger, else None. Read in
    the owner's scope (the jobs file is the owning profile's)."""
    settings = settings_for_authority(authority)
    if settings is None or not settings.cron_jobs:
        return None
    from cron.jobs import get_job
    from gateway.session_authorities import owner_scope
    with owner_scope(authority):
        job = get_job(job_id)
    if job is None or job.get('no_agent') or not settings.runs_cron_job(job):
        return None
    return job


def _prepare_prompt(authority: Any, job: dict, extra: Optional[str]) -> tuple:
    """``(early result, prompt)`` of one fire, built in the owning profile's runtime scope."""
    from cron.scheduler import _prepare_job_prompt
    from gateway.run import _profile_runtime_scope
    from gateway.session_persistence import authority_persistence
    with _profile_runtime_scope(authority_persistence(authority).scope.profile_dir):
        name = str(job.get('name') or job.get('prompt') or job['id'])
        return _prepare_job_prompt(job, job['id'], name, extra, None)


def _queued_result(job: Mapping[str, Any]) -> list[Any]:
    """The run result a trigger's fire books: done once queued, nothing for the scheduler to deliver."""
    from cron.scheduler import SILENT_MARKER
    from hermes_time import now
    doc = (f"# Cron Job: {job.get('name') or job.get('id')}\n\n**Job ID:** {job.get('id')}\n"
           f"**Run Time:** {now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
           "Queued into the home session as a trigger; the home session delivers its output.\n")
    return [True, doc, SILENT_MARKER, None]


def _early_results(authority: Any) -> dict[str, Any]:
    found = getattr(authority, '_home_trigger_early', None)
    if found is None:
        found = authority._home_trigger_early = {}
    return found


async def cron_trigger_fire(authority: Any, params: Mapping[str, Any]) -> Optional[dict]:
    """``cron.submit`` of a job the profile runs as a home-session trigger: its receipt, else None (the
    fire takes the ordinary path, which also refuses malformed params)."""
    if set(params) != {'job_id', 'request_id', 'extra_prompt'}:
        return None
    jid, run = params['job_id'], params['request_id']
    if (not isinstance(jid, str) or not jid or not isinstance(run, str) or not run or ':' in run
            or (params['extra_prompt'] is not None and not isinstance(params['extra_prompt'], str))):
        return None
    job = await asyncio.to_thread(cron_trigger_job, authority, jid)
    if job is None:
        return None
    from persistence.authority.bindings import cron_request_id
    return await submit_cron_trigger(authority, job, params, cron_request_id(jid, run))


async def submit_cron_trigger(authority: Any, job: dict, params: Mapping[str, Any], request_id: str) -> dict:
    """``cron.submit`` for a trigger job: build the prompt and queue it into the home session. The
    receipt names the home session and the input's admission (or an early result: no input made)."""
    early, prompt = await asyncio.to_thread(_prepare_prompt, authority, job, params['extra_prompt'])
    key = _home_key_of(authority)
    if early is not None:
        token = _EARLY + request_id
        _early_results(authority)[token] = list(early)
        entry = authority.runner.session_store.lookup_by_session_key(key) if key else None
        return {'session_id': entry.session_id if entry is not None else '', 'admission_id': token}
    row = await admit_trigger(authority, prompt, trigger_source('cron', trigger_name(job)), request_id)
    return {'session_id': row['target_session_id'], 'admission_id': row['admission_id']}


def trigger_status(authority: Any, params: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """``cron.status`` of a trigger's receipt: terminal once queued (the fire's work was the queueing).
    None for any other receipt."""
    admission_id = params.get('admission_id')
    if isinstance(admission_id, str) and admission_id.startswith(_EARLY):
        result = _early_results(authority).pop(admission_id, None)
        if result is None:
            return None
        return {'status': 'terminal', 'result': result, 'job_flags': {}, 'progress_at': None}
    row = _trigger_row(authority, admission_id=admission_id)
    if row is None or row['target_session_id'] != params.get('session_id'):
        return None
    return {'status': 'terminal', 'result': _queued_result(_row_job(row)), 'job_flags': {}, 'progress_at': None}


def _row_job(row: Mapping[str, Any]) -> dict[str, Any]:
    trigger = row['payload']['local_automation_v1'][TRIGGER_METADATA]['trigger']
    return {'name': trigger.removeprefix('cron:'), 'id': trigger.removeprefix('cron:')}


def _trigger_row(authority: Any, *, admission_id: Any = None, request_id: Any = None) -> Optional[dict]:
    from gateway.session_authority import admission_row
    from gateway.session_persistence import authority_persistence
    store = authority_persistence(authority)
    if admission_id is not None:
        row = admission_row(store.admissions.get(admission_id=admission_id)) if isinstance(admission_id, str) else None
    else:
        key = _home_key_of(authority)
        entry = authority.runner.session_store.lookup_by_session_key(key) if key else None
        rows = store.admissions.list(session_id=authority.logical_owner(entry.session_id),
                                     pending_only=False) if entry is not None else ()
        row = next((admission_row(r) for r in rows if r.request_id == request_id), None)
    descriptor = (row or {}).get('payload', {}).get('local_automation_v1') or {}
    if row is None or not is_trigger_identity(descriptor.get('identity')) or TRIGGER_METADATA not in descriptor:
        return None
    return row


async def recover_cron_trigger(authority: Any, params: Mapping[str, Any], request_id: str) -> Optional[dict]:
    """``cron.recover`` of a trigger's fire whose receipt the firer lost: its queued input, else None."""
    key = _home_key_of(authority)
    if key is None:
        return None
    row = await asyncio.to_thread(_trigger_row, authority, request_id=trigger_identity(key, request_id))
    if row is None:
        return None
    from cron.jobs import get_job
    from gateway.session_authorities import owner_scope
    with owner_scope(authority):
        job = get_job(params['job_id']) or _row_job(row)
    return {'status': 'terminal', 'result': _queued_result(job), 'job_flags': {}, 'progress_at': None,
            'job': job, 'session_id': row['target_session_id'], 'admission_id': row['admission_id']}


# ── webhooks ───────────────────────────────────────────────────────────────────

def webhook_trigger_name(route: str) -> str:
    return 'webhook:' + route


async def admit_webhook_trigger(adapter: Any, source: Any, prompt: str, route: str,
                                delivery_id: str) -> Optional[str]:
    """Queue one delivery of webhook *route* into its profile's home session when that profile opts the
    route in: ``"accepted"`` / ``"duplicate"`` (a provider retry of a queued delivery), else None (not
    a trigger: the delivery takes its ordinary path). *source* is the delivery's admission source;
    routing it (``producer_scope``) names the profile, exactly as the ordinary admission would.
    Refusals propagate (the caller answers a retryable error)."""
    from gateway.session_home import webhook_route_opted_in
    if not webhook_route_opted_in(route):
        return None
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.platforms.webhook_ingress import producer_scope
    from gateway.session_automation import AdmissionReplay
    probe = MessageEvent(text=prompt, message_type=MessageType.TEXT, source=source, message_id=delivery_id,
                         allow_gateway_control=False)
    async with producer_scope(adapter, probe) as authority:
        settings = settings_for_authority(authority)
        if settings is None or route not in settings.webhook_routes:
            return None
        replay = AdmissionReplay()
        name = webhook_trigger_name(route)
        await admit_trigger(authority, prompt, trigger_source('webhook', name), f'{name}:{delivery_id}', replay)
    logger.info("[webhook] delivery %s on route %s queued into the home session", delivery_id, route)
    return 'duplicate' if replay.created is False else 'accepted'

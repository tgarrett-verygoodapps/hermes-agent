"""Scheduled jobs as triggers into the home session.

A job is a trigger when the profile's ``home_session.cron_jobs`` names it: a config-only opt-in, so
the job definition, the ``cronjob`` tool schema and every job that is not named stay exactly as they
were. The fire still reaches the owner through ``cron.submit`` (``gateway.session_cron.operation``),
from the in-process ticker or a CLI ``hermes cron run`` alike; for a trigger the owner builds the
job's prompt (gates, script, skills, injection scan: the scheduler's own prompt preparation) and
queues it into the home session (``gateway.session_home.trigger``). The fire is done once the input
is queued: the firer books it as a silent success and delivers nothing itself.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Iterable, Mapping, Optional

from agent.message_labels import trigger_source
from cron.jobs import get_job, load_jobs
from cron.scheduler import SILENT_MARKER, prepare_job_prompt
from gateway.session_authorities import owner_scope
from gateway.session_authority import admission_row
from gateway.session_home.settings import authority_home_key, authority_settings
from gateway.session_home.trigger import TRIGGER_METADATA, admit_trigger, is_trigger_identity, trigger_identity
from gateway.session_persistence import authority_persistence
from hermes_time import now
from persistence.authority.bindings import cron_request_id

logger = logging.getLogger(__name__)
_WARNED: set[tuple[str, str]] = set()  # (entry, reason): each misconfigured entry is logged once

# A run that ended before any input was made (a script's wakeAgent=false gate, an empty prompt): the
# receipt the firer polls names this, and status answers it from memory once.
_EARLY = 'home-trigger-early:'


def trigger_name(job: Mapping[str, Any]) -> str:
    return 'cron:' + str(job.get('name') or job.get('id'))


def _warn_once(entry: str, reason: str, message: str, *args: Any) -> None:
    if (entry, reason) not in _WARNED:
        _WARNED.add((entry, reason))
        logger.warning(message, *args)


def runs_cron_job(cron_jobs: frozenset[str], job: Mapping[str, Any], jobs: Iterable[Mapping[str, Any]]) -> bool:
    """Whether scheduled *job* (one of *jobs*, the profile's jobs) is opted in: *cron_jobs* names its id,
    or its name while no other job has that name. An entry naming several jobs, or none (a renamed or
    deleted job), opts nothing in and is logged once."""
    ids = {str(j.get('id')) for j in jobs}
    by_name: dict[str, list[str]] = {}
    for j in jobs:
        if name := str(j.get('name') or '').strip():
            by_name.setdefault(name, []).append(str(j.get('id')))
    for entry in cron_jobs - ids:
        found = by_name.get(entry, [])
        if len(found) > 1:
            _warn_once(entry, 'ambiguous', "home_session.cron_jobs entry %r names %d jobs (%s): none of them runs as "
                       "a trigger; name the job by its id", entry, len(found), ", ".join(sorted(found)))
        elif not found:
            _warn_once(entry, 'missing', "home_session.cron_jobs entry %r names no job (renamed or deleted?); name "
                       "the job by its id, which a rename keeps", entry)
    if str(job.get('id')) in cron_jobs:
        return True
    name = str(job.get('name') or '').strip()
    return bool(name) and name in cron_jobs and len(by_name.get(name, [])) == 1


def cron_trigger_job(authority: Any, job_id: str) -> Optional[dict[str, Any]]:
    """The job *job_id* when the owning profile runs it as a home-session trigger, else None. Read in
    the owner's scope (the jobs file is the owning profile's)."""
    settings = authority_settings(authority)
    if settings is None or not settings.cron_jobs:
        return None
    with owner_scope(authority):
        job = get_job(job_id)
        jobs = load_jobs() if job is not None else []
    if job is None or job.get('no_agent') or not runs_cron_job(settings.cron_jobs, job, jobs):
        return None
    return job


def _prepare_prompt(authority: Any, job: dict, extra: Optional[str]) -> tuple:
    """``(early result, prompt)`` of one fire, built in the owning profile's runtime scope."""
    with owner_scope(authority):
        name = str(job.get('name') or job.get('prompt') or job['id'])
        return prepare_job_prompt(job, job['id'], name, extra, None)


def _queued_result(job: Mapping[str, Any]) -> list[Any]:
    """The run result a trigger's fire books: done once queued, nothing for the scheduler to deliver."""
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
    return await submit_cron_trigger(authority, job, params, cron_request_id(jid, run))


async def submit_cron_trigger(authority: Any, job: dict, params: Mapping[str, Any], request_id: str) -> dict:
    """``cron.submit`` for a trigger job: build the prompt and queue it into the home session. The
    receipt names the home session and the input's admission (or an early result: no input made)."""
    early, prompt = await asyncio.to_thread(_prepare_prompt, authority, job, params['extra_prompt'])
    key = authority_home_key(authority)
    if early is not None:
        token = _EARLY + request_id
        _early_results(authority)[token] = list(early)
        entry = authority.runner.session_store.lookup_by_session_key(key) if key else None
        return {'session_id': entry.session_id if entry is not None else '', 'admission_id': token}
    receipt = await admit_trigger(authority, prompt, trigger_source('cron', trigger_name(job)), request_id)
    return {'session_id': receipt.ref.session_id, 'admission_id': receipt.admission_id}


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
    store = authority_persistence(authority)
    if admission_id is not None:
        row = admission_row(store.admissions.get(admission_id=admission_id)) if isinstance(admission_id, str) else None
    else:
        key = authority_home_key(authority)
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
    key = authority_home_key(authority)
    if key is None:
        return None
    row = await asyncio.to_thread(_trigger_row, authority, request_id=trigger_identity(key, request_id))
    if row is None:
        return None
    with owner_scope(authority):
        job = get_job(params['job_id']) or _row_job(row)
    return {'status': 'terminal', 'result': _queued_result(job), 'job_flags': {}, 'progress_at': None,
            'job': job, 'session_id': row['target_session_id'], 'admission_id': row['admission_id']}

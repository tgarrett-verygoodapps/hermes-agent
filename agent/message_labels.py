"""Source and response-target labels: where a home-session input came from, where a response went.

Both are structured records stored on the message itself, inside ``display_metadata`` (the column
that already rides every writer, branch and compaction copy, and that never reaches the wire as
is). The message text is never changed. When a request is built, :func:`label_wire_message`
renders a short label from the record onto that message's wire copy only, so the label is a pure
function of the stored record: a message renders byte for byte the same on its live turn and on
every replay (the prompt-cache invariant), and the presentation can change without rewriting
history.

An input's source (``input_source``) is ``{kind, platform, surface, trigger}``:

* ``kind`` ``"surface"``: ``surface`` is the surface id (``"<platform>:<chat id>"``), ``trigger`` None;
* ``kind`` ``"trigger"``: ``trigger`` names the trigger (``"cron:<job>"``, ``"webhook:<route>"``),
  ``surface`` None;
* ``voice_note`` ``True`` (present only then): the principal spoke the input as a voice note, and its
  text is the shared transcription's.

A response's target (``response_target``) is ``{kind, platform, surface, chosen_by}``:

* ``kind`` ``"surface"``: the response was sent to ``surface``;
* ``kind`` ``"silent"``: nothing was sent (``platform`` / ``surface`` None);
* ``chosen_by`` is ``"policy"`` (the default target) or ``"agent"`` (the agent picked it).

The gateway stamps the source on the turn's user message (``persist_user_display_metadata``) and
arms the target before the turn (:func:`arm_response_target`); the target is stamped on the turn's
final assistant message when it is appended (:func:`stamp_response_target`), so anything that
changes the target during the turn (an agent's own choice, a silent end) only re-arms it.
"""
from __future__ import annotations

from typing import Any, Mapping, MutableMapping, Optional

INPUT_SOURCE = "input_source"
RESPONSE_TARGET = "response_target"
VOICE_NOTE = "voice_note"
LABEL_FIELDS = (INPUT_SOURCE, RESPONSE_TARGET)

SOURCE_KINDS = frozenset({"surface", "trigger"})
TARGET_KINDS = frozenset({"surface", "silent"})
CHOOSERS = frozenset({"policy", "agent"})

_PENDING_TARGET = "_response_target_pending"


def _name(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def surface_source(platform: str, surface: str, *, voice_note: bool = False) -> dict[str, Any]:
    """The source of an input the principal sent from *surface* on *platform* (*voice_note*: spoken
    as a voice note; the key is recorded only when true, so a typed input's record is unchanged)."""
    source = {"kind": "surface", "platform": platform, "surface": surface, "trigger": None}
    return {**source, VOICE_NOTE: True} if voice_note else source


def trigger_source(platform: str, trigger: str) -> dict[str, Any]:
    """The source of an input a trigger produced (*platform* is its mechanism, e.g. ``cron``)."""
    return {"kind": "trigger", "platform": platform, "surface": None, "trigger": trigger}


def surface_target(platform: str, surface: str, chosen_by: str = "policy") -> dict[str, Any]:
    """The target of a response sent to *surface*."""
    if chosen_by not in CHOOSERS:
        raise ValueError(f"chosen_by must be one of {sorted(CHOOSERS)}, got {chosen_by!r}")
    return {"kind": "surface", "platform": platform, "surface": surface, "chosen_by": chosen_by}


def silent_target(chosen_by: str = "policy") -> dict[str, Any]:
    """The target of a response that was sent nowhere."""
    if chosen_by not in CHOOSERS:
        raise ValueError(f"chosen_by must be one of {sorted(CHOOSERS)}, got {chosen_by!r}")
    return {"kind": "silent", "platform": None, "surface": None, "chosen_by": chosen_by}


def _record(message: Any, key: str) -> Optional[Mapping[str, Any]]:
    metadata = message.get("display_metadata") if isinstance(message, Mapping) else None
    record = metadata.get(key) if isinstance(metadata, Mapping) else None
    return record if isinstance(record, Mapping) else None


def input_source_of(message: Any) -> Optional[Mapping[str, Any]]:
    """The source recorded on *message*, else None."""
    return _record(message, INPUT_SOURCE)


def response_target_of(message: Any) -> Optional[Mapping[str, Any]]:
    """The response target recorded on *message*, else None."""
    return _record(message, RESPONSE_TARGET)


def source_label(source: Mapping[str, Any]) -> Optional[str]:
    """``[from <surface>]`` (``[voice note from <surface>]`` when spoken) / ``[from trigger <name>]``;
    None for a record that is not well formed."""
    kind = source.get("kind")
    if kind == "surface" and (surface := _name(source.get("surface"))):
        return f"[voice note from {surface}]" if source.get(VOICE_NOTE) is True else f"[from {surface}]"
    if kind == "trigger" and (trigger := _name(source.get("trigger"))):
        return f"[from trigger {trigger}]"
    return None


def target_label(target: Mapping[str, Any]) -> Optional[str]:
    """``[sent to <surface>]`` / ``[nothing sent]``, with ``, chosen by the agent`` when it chose;
    None for a record that is not well formed."""
    chosen_by, kind = target.get("chosen_by"), target.get("kind")
    if chosen_by not in CHOOSERS:
        return None
    suffix = ", chosen by the agent" if chosen_by == "agent" else ""
    if kind == "surface" and (surface := _name(target.get("surface"))):
        return f"[sent to {surface}{suffix}]"
    if kind == "silent":
        return f"[nothing sent{suffix}]"
    return None


def message_label(message: Any) -> Optional[str]:
    """The label *message* renders with: its source on a user message, its target on an
    assistant message, else None."""
    role = message.get("role") if isinstance(message, Mapping) else None
    if role == "user" and (source := input_source_of(message)) is not None:
        return source_label(source)
    if role == "assistant" and (target := response_target_of(message)) is not None:
        return target_label(target)
    return None


def label_wire_message(message: Any, wire: MutableMapping[str, Any]) -> None:
    """Prefix *wire* (the request copy of *message*) with *message*'s label. String content gets
    ``"<label>\\n"``; multimodal content gets a leading text part. Nothing else is touched."""
    label = message_label(message)
    if label is None:
        return
    content = wire.get("content")
    if isinstance(content, list):
        wire["content"] = [{"type": "text", "text": label}, *content]
    elif isinstance(content, str):
        wire["content"] = f"{label}\n{content}" if content else label


def arm_response_target(agent: Any, target: Optional[Mapping[str, Any]]) -> None:
    """Set the target this turn's response will record (None: record none). Assigned on every
    turn, so a reused agent never stamps a stale target; call again mid-turn to change it."""
    setattr(agent, _PENDING_TARGET, dict(target) if target is not None else None)


def stamp_response_target(agent: Any, message: MutableMapping[str, Any]) -> None:
    """Record the armed target on *message* (the turn's final assistant message), once."""
    target = getattr(agent, _PENDING_TARGET, None)
    if not isinstance(target, dict):
        return
    setattr(agent, _PENDING_TARGET, None)
    metadata = message.get("display_metadata")
    message["display_metadata"] = {**(metadata if isinstance(metadata, dict) else {}), RESPONSE_TARGET: target}


def label_replay_fields(message: Mapping[str, Any]) -> dict[str, Any]:
    """The label records on *message*, keyed as in ``display_metadata``, for a replay that keeps
    only whitelisted metadata."""
    metadata = message.get("display_metadata")
    if not isinstance(metadata, Mapping):
        return {}
    return {key: dict(metadata[key]) for key in LABEL_FIELDS if isinstance(metadata.get(key), Mapping)}

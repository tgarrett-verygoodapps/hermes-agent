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
  text is the shared transcription's;
* ``earlier`` (present only then): the surfaces (or triggers) of inputs joined into the same message
  before this one, oldest first: a mid-turn message that steering built from inputs on two surfaces.

A response's target (``response_target``) is ``{kind, platform, surface, chosen_by}``:

* ``kind`` ``"surface"``: the response was sent to ``surface``;
* ``kind`` ``"silent"``: a trigger's turn had nothing to say, so nothing was sent (``platform`` /
  ``surface`` None); only the policy records it;
* ``kind`` ``"undelivered"``: the response was owed to ``surface`` (None when there was nowhere to
  owe it) but nothing could take it, so it was not delivered;
* ``chosen_by`` is ``"policy"`` (the default target) or ``"agent"`` (the agent picked it).

The gateway stamps the source on the turn's user message (``persist_user_display_metadata``) and
arms the target before the turn (:func:`arm_response_target`); the target is stamped on the turn's
final assistant message when it is appended (:func:`stamp_response_target`), so anything that
changes the target during the turn (an agent's own choice, a silent end) only re-arms it. The agent
chooses among the surfaces the gateway lets it see this turn (:func:`arm_visible_surfaces`,
:func:`choose_response_target`).
"""
from __future__ import annotations

import re
from typing import Any, Mapping, MutableMapping, Optional

from session_rules.turns import MESSAGE_UID, message_uid_or_none, mint_uid

INPUT_SOURCE = "input_source"
RESPONSE_TARGET = "response_target"
VOICE_NOTE = "voice_note"
LABEL_FIELDS = (INPUT_SOURCE, RESPONSE_TARGET)

SOURCE_KINDS = frozenset({"surface", "trigger"})
TARGET_KINDS = frozenset({"surface", "silent", "undelivered"})
CHOOSERS = frozenset({"policy", "agent"})

EARLIER = "earlier"

_PENDING_TARGET = "_response_target_pending"
_STAMPED_TARGET = "_response_target_stamped"
_STAMPED_UID = "_response_target_message_uid"
_STAGED_SOURCES = "_input_sources_staged"
_VISIBLE_SURFACES = "_response_surfaces_visible"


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


def silent_target() -> dict[str, Any]:
    """The target of a trigger turn's response that had nothing to say: sent nowhere, by design."""
    return {"kind": "silent", "platform": None, "surface": None, "chosen_by": "policy"}


def undelivered_target(platform: Optional[str] = None, surface: Optional[str] = None) -> dict[str, Any]:
    """The target of a response owed to *surface* (None: nowhere to owe it) that nothing could take."""
    return {"kind": "undelivered", "platform": platform, "surface": surface, "chosen_by": "policy"}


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
        earlier = [name for name in source.get(EARLIER) or () if _name(name)]
        if earlier:
            surface = ", then ".join([*earlier, surface])
        return f"[voice note from {surface}]" if source.get(VOICE_NOTE) is True else f"[from {surface}]"
    if kind == "trigger" and (trigger := _name(source.get("trigger"))):
        return f"[from trigger {trigger}]"
    return None


def target_label(target: Mapping[str, Any]) -> Optional[str]:
    """``[sent to <surface>]`` / ``[nothing sent]`` / ``[not delivered to <surface>]`` (``[not
    delivered]`` when it was owed nowhere), with ``, chosen by the agent`` when it chose; None for a
    record that is not well formed."""
    chosen_by, kind = target.get("chosen_by"), target.get("kind")
    if chosen_by not in CHOOSERS:
        return None
    suffix = ", chosen by the agent" if chosen_by == "agent" else ""
    if kind == "surface" and (surface := _name(target.get("surface"))):
        return f"[sent to {surface}{suffix}]"
    if kind == "silent":
        return f"[nothing sent{suffix}]"
    if kind == "undelivered":
        surface = _name(target.get("surface"))
        return f"[not delivered to {surface}]" if surface else "[not delivered]"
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
    turn, so a reused agent never stamps a stale target; call again mid-turn to change it. The
    first call of a turn also forgets the previous turn's stamp and staged sources."""
    setattr(agent, _PENDING_TARGET, dict(target) if target is not None else None)


def start_turn_labels(agent: Any, target: Optional[Mapping[str, Any]]) -> None:
    """A new turn: arm *target* and forget everything the previous turn left on *agent*."""
    arm_response_target(agent, target)
    setattr(agent, _STAMPED_TARGET, None)
    setattr(agent, _STAMPED_UID, None)
    setattr(agent, _STAGED_SOURCES, [])
    setattr(agent, _VISIBLE_SURFACES, None)


def arm_visible_surfaces(agent: Any, surfaces: Mapping[str, str]) -> None:
    """The surfaces (surface id -> platform) the agent may name as this turn's target
    (:func:`choose_response_target`): the ones the conversation has used."""
    setattr(agent, _VISIBLE_SURFACES, dict(surfaces))


def visible_surfaces(agent: Any) -> Optional[dict[str, str]]:
    """This turn's nameable surfaces, or None when the turn has none to choose from (not labelled)."""
    surfaces = getattr(agent, _VISIBLE_SURFACES, None)
    return dict(surfaces) if isinstance(surfaces, dict) else None


def choose_response_target(agent: Any, surface: str) -> Optional[dict[str, Any]]:
    """The agent picked *surface* for this turn's reply: arm it as a target it chose and return it, or
    None (nothing armed) when *surface* is not one it can see."""
    platform = (visible_surfaces(agent) or {}).get(surface)
    if not platform:
        return None
    target = surface_target(platform, surface, chosen_by="agent")
    arm_response_target(agent, target)
    return target


def stamped_target(agent: Any) -> Optional[dict[str, Any]]:
    """The target this turn's final message recorded (an agent's own choice included), else None."""
    target = getattr(agent, _STAMPED_TARGET, None)
    return dict(target) if isinstance(target, dict) else None


def stamped_message_uid(agent: Any) -> Optional[str]:
    """The ``message_uid`` of the message this turn's target was stamped on, else None: the delivery
    records the target the reply actually reached on that message, and on no other."""
    uid = getattr(agent, _STAMPED_UID, None)
    return uid if isinstance(uid, str) and uid else None


def stamp_response_target(agent: Any, message: MutableMapping[str, Any]) -> None:
    """Record the armed target on *message* (the turn's final assistant message), once, and remember
    which message it is (its ``message_uid``, minted here when it has none yet). The delivery records
    the target it actually reached over it afterwards."""
    target = getattr(agent, _PENDING_TARGET, None)
    if not isinstance(target, dict):
        return
    setattr(agent, _PENDING_TARGET, None)
    setattr(agent, _STAMPED_TARGET, dict(target))
    uid = message_uid_or_none(message)
    if uid is None:
        uid = message[MESSAGE_UID] = mint_uid()
    setattr(agent, _STAMPED_UID, uid)
    metadata = message.get("display_metadata")
    message["display_metadata"] = {**(metadata if isinstance(metadata, dict) else {}), RESPONSE_TARGET: target}


def label_replay_fields(message: Mapping[str, Any]) -> dict[str, Any]:
    """The label records on *message*, keyed as in ``display_metadata``, for a replay that keeps
    only whitelisted metadata."""
    metadata = message.get("display_metadata")
    if not isinstance(metadata, Mapping):
        return {}
    return {key: dict(metadata[key]) for key in LABEL_FIELDS if isinstance(metadata.get(key), Mapping)}


def stage_input_source(agent: Any, source: Mapping[str, Any]) -> None:
    """An input joined *agent*'s running turn (steer, redirect): the next mid-turn user message built
    from the joined text records *source* (:func:`stamp_staged_sources`)."""
    staged = getattr(agent, _STAGED_SOURCES, None)
    setattr(agent, _STAGED_SOURCES, [*(staged if isinstance(staged, list) else []), dict(source)])


def withdraw_input_source(agent: Any, source: Mapping[str, Any]) -> None:
    """The input staged as *source* did not join the turn after all."""
    staged = getattr(agent, _STAGED_SOURCES, None)
    if isinstance(staged, list) and dict(source) in staged:
        staged.reverse()
        staged.remove(dict(source))
        staged.reverse()


def stamp_staged_sources(agent: Any, row: dict[str, Any]) -> dict[str, Any]:
    """Record the sources of the inputs staged so far on *row* (a mid-turn user message steering or a
    redirect built from them): the latest one, with every earlier one's surface under ``earlier``.
    Nothing staged: *row* is returned untouched."""
    staged = getattr(agent, _STAGED_SOURCES, None)
    if not isinstance(staged, list) or not staged:
        return row
    setattr(agent, _STAGED_SOURCES, [])
    *before, latest = staged
    names = [_name(s.get("surface")) or _name(s.get("trigger")) for s in before]
    record = {**latest, EARLIER: [n for n in names if n]} if any(names) else dict(latest)
    metadata = row.get("display_metadata")
    row["display_metadata"] = {**(metadata if isinstance(metadata, dict) else {}), INPUT_SOURCE: record}
    return row


# A leading label a model copied from its own history (``[sent to telegram:1]``) is never sent.
_ECHOED_LABEL = re.compile(
    r"\A(?:[ \t]*\[(?:sent to [^\]\n]+|nothing sent[^\]\n]*|not delivered[^\]\n]*|(?:voice note )?from [^\]\n]+)\]"
    r"(?!\()[ \t]*(?:\r?\n)?)+")


def strip_echoed_labels(text: Any) -> Any:
    """*text* without the source / target labels a model echoed at its start (labels belong to the
    request copy only); any other value is returned as is."""
    return _ECHOED_LABEL.sub("", text, count=1) if isinstance(text, str) else text


def strip_armed_echo(agent: Any, text: Any, changed: bool = False) -> tuple[Any, bool]:
    """``(text, changed)``: :func:`strip_echoed_labels` applied for a turn that records a target (a
    labelled conversation); *changed* becomes True when a label was removed."""
    if not isinstance(getattr(agent, _PENDING_TARGET, None), dict):
        return text, changed
    stripped = strip_echoed_labels(text)
    return stripped, changed or stripped != text

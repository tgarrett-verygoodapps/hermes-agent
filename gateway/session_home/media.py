"""Media of home-session inputs, normalized in the shared inbound pipeline (no adapter code).

Every messaging adapter already delivers a :class:`~gateway.platforms.event.MessageEvent` whose
``media_urls`` are local cached files. For a turn on the home key, :func:`normalize_home_media`
runs at the shared preprocessing choke point (``_prepare_inbound_message_text``), before vision,
transcription or the document notes read those paths:

* every attachment (voice, image, file, video) is copied into the profile's durable store,
  ``<HERMES_HOME>/home-session/media/<sha256>/<name>``, and the event is repointed at the copy, so
  every note the turn writes ("It is saved at: ...", ``[Image attached at: ...]``,
  ``[User sent audio: ...]``) names a path a later turn can still open. The adapter's cache and
  the retained native-input copy are swept within a day; this store is never swept;
* a voice note is marked on the event, so the input's recorded source says it was spoken
  (:func:`home_input_metadata`); the shared transcription turns it into text as for any session.

The store is content-addressed (the same bytes sent twice are kept once) and lives under the ACTIVE
profile's home, which the multiplexed gateway has already scoped to the routed profile. A copy that
fails leaves that attachment on its cached path, as with the switch off. Any other key is left
exactly as it was.
"""
from __future__ import annotations

import hashlib
import logging
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Optional

from agent.message_labels import INPUT_SOURCE, surface_source
from gateway.platforms.event import MessageType
from gateway.session_home.settings import is_home_key
from gateway.session_home.surface import messaging_surface_id
from hermes_constants import get_hermes_home
from hermes_dir_acl import make_user_dir
from terminal_backends.credential_files import to_agent_visible_cache_path
from utils import fsync_directory

logger = logging.getLogger(__name__)

_VOICE_NOTE_ATTR = "_home_voice_note"


def home_media_root() -> Path:
    """The active profile's durable store of home-session attachments."""
    return Path(get_hermes_home()) / "home-session" / "media"


def _open_regular(path: Path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"not a regular file: {path}")
    return os.fdopen(fd, "rb")


def _store(path: Path, root: Path) -> Path:
    """Copy *path* into *root* as ``<sha256>/<name>`` (atomic, fsynced) → the stored path. Bytes
    already stored under that digest are reused."""
    if path.parent.parent == root:
        return path  # already durable (a turn prepared again)
    make_user_dir(root, mode=0o700, parents=True, exist_ok=True)
    with _open_regular(path) as source:
        fd, name = tempfile.mkstemp(prefix=".store-", dir=root)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as output:
                digest = hashlib.sha256()
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            target = root / digest.hexdigest() / path.name
            if not target.is_file():
                make_user_dir(target.parent, mode=0o700, exist_ok=True)
                os.replace(temporary, target)
                fsync_directory(target.parent)
                fsync_directory(root)
            return target
        finally:
            temporary.unlink(missing_ok=True)


def _repoint(event: Any, old: str, new: str) -> None:
    """Swap *old* for *new* wherever the event already names it: a note an adapter baked into the
    text, or a busy voice note's transcript prepared before this turn (it carries the clip's path)."""
    for before, after in ((old, new), (to_agent_visible_cache_path(old), to_agent_visible_cache_path(new))):
        if event.text and before in event.text:
            event.text = event.text.replace(before, after)
        pending = getattr(event, "_gateway_pending_stt_text", None)
        if pending and before in pending:
            event._gateway_pending_stt_text = pending.replace(before, after)


def _store_media(event: Any) -> None:
    root = home_media_root()
    stored = list(event.media_urls)
    for i, raw in enumerate(event.media_urls):
        try:
            stored[i] = str(_store(Path(raw), root))
        except (OSError, ValueError):
            logger.warning("Could not store a home-session attachment durably; it stays at %s", raw, exc_info=True)
            continue
        if stored[i] != raw:
            _repoint(event, raw, stored[i])
    event.media_urls = stored


def _is_voice_note(event: Any) -> bool:
    """The input carries a clip the shared transcription treats as speech (an audio FILE or
    document is an attachment, never a voice note: ``_classify_inbound_media``)."""
    # Function-local, as in run_inbound / run_inbound_transcription: gateway.run imports the inbound
    # pipeline that imports this module.
    from gateway.run import _event_media_is_stt_input
    if getattr(event, "message_type", None) in {MessageType.AUDIO, MessageType.DOCUMENT}:
        return False
    return any(_event_media_is_stt_input(event, i) for i in range(len(getattr(event, "media_urls", None) or ())))


def normalize_home_media(event: Any, session_key: Optional[str]) -> None:
    """Normalize *event*'s media when it runs on the home key; a no-op on any other key."""
    if not is_home_key(session_key) or not getattr(event, "media_urls", None):
        return
    if _is_voice_note(event):
        setattr(event, _VOICE_NOTE_ATTR, True)
    _store_media(event)


def home_input_metadata(event: Any) -> dict[str, Any]:
    """The user row's display metadata this input's media adds: its source, marked as a voice note,
    when :func:`normalize_home_media` found one (``{}`` otherwise)."""
    if getattr(event, _VOICE_NOTE_ATTR, False) is not True:
        return {}
    source = getattr(event, "source", None)
    surface = messaging_surface_id(source)
    if source is None or surface is None:
        return {}
    return {INPUT_SOURCE: surface_source(source.platform.value, surface, voice_note=True)}

from __future__ import annotations

import hashlib
import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from app.core.config import settings
from app.domain.conversation_export import NOCTURNE_ONTOLOGY_IRI


_current_log_var: ContextVar["ActivityLog | None"] = ContextVar("nocturne_activity_log", default=None)


@contextmanager
def log_activity(
    *,
    activity_type: str,
    agent: str,
    component: str,
) -> Iterator["ActivityRecorder"]:
    """Context-scoped wrapper around ``ActivityLog.activity``.

    Resolves the ambient ``ActivityLog`` (bound via :meth:`ActivityLog.bind`) and
    yields a recorder. Outside a bound context a null recorder is yielded, so
    callers can instrument freely without checking whether logging is active.
    """
    log = ActivityLog.current()
    if log is None:
        yield ActivityRecorder.null()
        return
    with log.activity(activity_type=activity_type, agent=agent, component=component) as recorder:
        yield recorder


# JSON-LD @context envelope for every PROV-O entry appended by ActivityLog.
# The ``nocturne`` prefix resolves to NOCTURNE_ONTOLOGY_IRI so this file and
# domain/conversation_export.py agree on the ontology namespace.
PROV_CONTEXT: dict[str, str] = {
    "prov": "http://www.w3.org/ns/prov#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "nocturne": NOCTURNE_ONTOLOGY_IRI,
}


@dataclass
class ActivityRecorder:
    """Mutable scratch buffer for one in-flight PROV-O activity.

    Lifecycle: created inside :meth:`ActivityLog.activity`, handed to caller
    code via a context manager, flushed to disk once the block exits. Callers
    use :meth:`record_input` / :meth:`record_output` to attach PROV entities
    (used / generated), and :meth:`annotate` to tack arbitrary scalar extras
    onto the emitted JSON-LD entry under the ``nocturne:`` prefix.
    """

    activity_id: str
    activity_type: str
    agent: str
    component: str
    started_at: str
    started_at_monotonic: float = 0.0
    used: list[dict[str, Any]] = field(default_factory=list)
    generated: list[dict[str, Any]] = field(default_factory=list)
    informed_by: str | None = None
    extras: dict[str, Any] = field(default_factory=dict)

    def record_input(self, *, kind: str, value: str | None = None, payload: dict[str, Any] | None = None) -> None:
        """Append a ``prov:used`` entity for an input to this activity.

        Pass ``value`` for scalars (they become the content hashed) or
        ``payload`` for structured data (JSON-serialized, sorted keys).
        """
        self.used.append(ActivityRecorder._entity(kind=kind, value=value, payload=payload))

    def record_output(self, *, kind: str, value: str | None = None, payload: dict[str, Any] | None = None) -> None:
        """Append a ``prov:generated`` entity for an output of this activity.

        Same argument shape as :meth:`record_input`; content-addressed by
        SHA-256 for deduplication across log entries.
        """
        self.generated.append(ActivityRecorder._entity(kind=kind, value=value, payload=payload))

    def annotate(self, key: str, value: Any) -> None:
        """Add a scalar/dict extra to the emitted entry under ``nocturne:<key>``."""
        self.extras[key] = value

    @staticmethod
    def null() -> "ActivityRecorder":
        """Sentinel recorder used when no ActivityLog is bound to the current context.

        Callers still get the normal recorder API (record_input/output/annotate)
        but writes are discarded — nothing is persisted because no log path exists.
        """
        return ActivityRecorder(
            activity_id="",
            activity_type="",
            agent="",
            component="",
            started_at=ActivityLog.utc_now_iso(),
            started_at_monotonic=time.monotonic(),
        )

    @staticmethod
    def _entity(*, kind: str, value: str | None, payload: dict[str, Any] | None) -> dict[str, Any]:
        content = value if value is not None else json.dumps(payload or {}, sort_keys=True, ensure_ascii=False)
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        entity: dict[str, Any] = {
            "@id": f"urn:nocturne:entity:{kind}:{content_hash[:16]}",
            "@type": "prov:Entity",
            "nocturne:kind": kind,
            "nocturne:contentHash": content_hash,
        }
        if payload is not None:
            entity["nocturne:payload"] = payload
        return entity


class ActivityLog:
    """Newline-delimited PROV-O activity log scoped to (conversation, request).

    One log file per HTTP request: ``<logs_dir>/<conversation_id>/<request_id>.ndjson``.
    Each line is a JSON-LD :class:`dict` following PROV-O vocabulary — the
    envelope is intentionally mixed-type (``dict[str, Any]``) because it
    carries ``@context`` strings, nested ``prov:Agent`` and ``prov:Entity``
    objects, and arbitrary ``nocturne:*`` annotations.

    Bind a log to the current async/request context with :meth:`bind`, then
    use :meth:`activity` (or the module-level :func:`log_activity` helper) to
    open a scoped recorder. Chained activities are linked via
    ``prov:wasInformedBy`` pointing at the previous activity's id.
    """

    def __init__(self, *, conversation_id: str, request_id: str, log_root: Path | None = None) -> None:
        self.conversation_id = conversation_id
        self.request_id = request_id
        root = log_root or Path(settings.logs_dir)
        self.log_path = root / conversation_id / f"{request_id}.ndjson"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._last_activity_id: str | None = None

    @staticmethod
    def current() -> "ActivityLog | None":
        return _current_log_var.get()

    @contextmanager
    def bind(self) -> Iterator["ActivityLog"]:
        token = _current_log_var.set(self)
        try:
            yield self
        finally:
            _current_log_var.reset(token)

    @contextmanager
    def activity(
        self,
        *,
        activity_type: str,
        agent: str,
        component: str,
    ) -> Iterator[ActivityRecorder]:
        recorder = ActivityRecorder(
            activity_id=f"urn:nocturne:activity:{uuid4()}",
            activity_type=activity_type,
            agent=agent,
            component=component,
            started_at=ActivityLog.utc_now_iso(),
            started_at_monotonic=time.monotonic(),
            informed_by=self._last_activity_id,
        )
        try:
            yield recorder
        finally:
            entry = self._build_entry(recorder)
            self._append(entry)
            self._last_activity_id = recorder.activity_id

    def _build_entry(self, recorder: ActivityRecorder) -> dict[str, Any]:
        # The entry is a JSON-LD envelope: it mixes IRI strings, nested PROV
        # Agent / Entity dicts, timestamp strings, a list of used/generated
        # entities, and arbitrary nocturne:* annotations. A stricter TypedDict
        # would quickly devolve into unions, so dict[str, Any] is deliberate.
        entry: dict[str, Any] = {
            "@context": PROV_CONTEXT,
            "@id": recorder.activity_id,
            "@type": "prov:Activity",
            "prov:activityType": recorder.activity_type,
            "prov:wasAssociatedWith": {
                "@id": f"urn:nocturne:agent:{recorder.agent}",
                "@type": "prov:Agent",
                "nocturne:role": recorder.agent,
            },
            "prov:atLocation": {
                "nocturne:component": recorder.component,
                "nocturne:node": recorder.activity_type,
            },
            "prov:startedAtTime": recorder.started_at,
            "prov:endedAtTime": ActivityLog.utc_now_iso(),
            "prov:used": recorder.used,
            "prov:generated": recorder.generated,
            "nocturne:conversationId": self.conversation_id,
            "nocturne:requestId": self.request_id,
        }
        if recorder.informed_by is not None:
            entry["prov:wasInformedBy"] = {"@id": recorder.informed_by}
        duration_ms = int((time.monotonic() - recorder.started_at_monotonic) * 1000)
        entry["nocturne:durationMs"] = duration_ms
        for key, value in recorder.extras.items():
            entry[f"nocturne:{key}"] = value
        return entry

    def _append(self, entry: dict[str, Any]) -> None:
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @staticmethod
    def utc_now_iso() -> str:
        """UTC timestamp in ISO-8601, used for prov:startedAtTime / prov:endedAtTime.

        Exposed (non-underscore) because ActivityRecorder.null() needs it too —
        the PROV-O vocabulary is a stable public surface on this module."""
        return datetime.now(UTC).isoformat()

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from app.core.config import settings


_current_log_var: ContextVar["ActivityLog | None"] = ContextVar("nocturne_activity_log", default=None)


@contextmanager
def log_activity(
    *,
    activity_type: str,
    agent: str,
    component: str,
) -> Iterator["ActivityRecorder"]:
    log = ActivityLog.current()
    if log is None:
        yield _null_recorder()
        return
    with log.activity(activity_type=activity_type, agent=agent, component=component) as recorder:
        yield recorder


def _null_recorder() -> "ActivityRecorder":
    return ActivityRecorder(
        activity_id="",
        activity_type="",
        agent="",
        component="",
        started_at=_utc_now_iso(),
    )


PROV_CONTEXT = {
    "prov": "http://www.w3.org/ns/prov#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "nocturne": "http://ontology.city-explorer.org/nocturne#",
}


@dataclass
class ActivityRecorder:
    activity_id: str
    activity_type: str
    agent: str
    component: str
    started_at: str
    used: list[dict[str, Any]] = field(default_factory=list)
    generated: list[dict[str, Any]] = field(default_factory=list)
    informed_by: str | None = None
    extras: dict[str, Any] = field(default_factory=dict)

    def record_input(self, *, kind: str, value: str | None = None, payload: dict[str, Any] | None = None) -> None:
        self.used.append(_entity(kind=kind, value=value, payload=payload))

    def record_output(self, *, kind: str, value: str | None = None, payload: dict[str, Any] | None = None) -> None:
        self.generated.append(_entity(kind=kind, value=value, payload=payload))

    def annotate(self, key: str, value: Any) -> None:
        self.extras[key] = value


class ActivityLog:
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
            started_at=_utc_now_iso(),
            informed_by=self._last_activity_id,
        )
        try:
            yield recorder
        finally:
            entry = self._build_entry(recorder)
            self._append(entry)
            self._last_activity_id = recorder.activity_id

    def _build_entry(self, recorder: ActivityRecorder) -> dict[str, Any]:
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
            "prov:endedAtTime": _utc_now_iso(),
            "prov:used": recorder.used,
            "prov:generated": recorder.generated,
            "nocturne:conversationId": self.conversation_id,
            "nocturne:requestId": self.request_id,
        }
        if recorder.informed_by is not None:
            entry["prov:wasInformedBy"] = {"@id": recorder.informed_by}
        duration_ms = _duration_ms(recorder.started_at, entry["prov:endedAtTime"])
        entry["nocturne:durationMs"] = duration_ms
        for key, value in recorder.extras.items():
            entry[f"nocturne:{key}"] = value
        return entry

    def _append(self, entry: dict[str, Any]) -> None:
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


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


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _duration_ms(started_at_iso: str, ended_at_iso: str) -> int:
    started = datetime.fromisoformat(started_at_iso)
    ended = datetime.fromisoformat(ended_at_iso)
    return int((ended - started).total_seconds() * 1000)

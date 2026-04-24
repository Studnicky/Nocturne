from __future__ import annotations

import os
from typing import Any, Iterable

import pyoxigraph
from pyoxigraph import Literal, NamedNode, Quad

from app.core.config import settings


class UnifiedStore:
    """Singleton owning the pyoxigraph Store and the namespace/base IRIs.

    Exposes only low-level primitives: add_quad, add_quads, query, update
    (DELETE/ASK only), load_initial_data. No CRUD for domain types lives here —
    that belongs on aggregate repositories.
    """

    _instance: "UnifiedStore | None" = None

    def __new__(cls) -> "UnifiedStore":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance.store = cls._open_store(settings.oxigraph_path)
            cls._instance.ns = "http://ontology.city-explorer.org/"
            cls._instance.base = "urn:nocturne:"
        return cls._instance

    # ----- primitives -----

    def add_quad(self, quad: Quad) -> None:
        """Insert a single quad into the underlying pyoxigraph store."""
        self.store.add(quad)

    def add_quads(self, quads: Iterable[Quad]) -> None:
        """Bulk-insert an iterable of quads.

        Materializes the iterable into a list first — pyoxigraph's
        ``bulk_extend`` needs a sized sequence and generators would be exhausted
        by internal re-iteration.
        """
        self.store.bulk_extend(list(quads))

    def query(self, sparql: str) -> Any:
        """Execute a SPARQL SELECT/ASK/CONSTRUCT query and return the raw result.

        Pass-through to ``pyoxigraph.Store.query``. Repositories wrap this with
        the parsing they need (e.g. reading ``?payload`` bindings into pydantic
        models). SPARQL UPDATE goes through :meth:`update` instead.
        """
        return self.store.query(sparql)

    def update(self, sparql: str) -> None:
        """Execute a SPARQL UPDATE (DELETE or DELETE/INSERT).

        Writes to individual triples should always go through :meth:`add_quad`
        or :meth:`add_quads` with strongly-typed literals; this entry point is
        reserved for updates whose shape is naturally SPARQL (e.g. atomic
        DELETE-then-INSERT of a state payload).
        """
        self.store.update(sparql)

    def load_initial_data(self, ttl_path: str) -> None:
        """Load a Turtle file into the store if it exists. No-op otherwise."""
        if ttl_path and os.path.exists(ttl_path):
            with open(ttl_path, "rb") as ttl_file:
                self.store.load(ttl_file, pyoxigraph.RdfFormat.TURTLE, base_iri="http://example.org/")

    # ----- IRI helpers (available to repositories) -----

    def iri(self, suffix: str) -> NamedNode:
        return NamedNode(f"{self.base}{suffix}")

    def predicate(self, local_name: str) -> NamedNode:
        return NamedNode(f"{self.ns}{local_name}")

    # ----- literal safety for read-path SPARQL FILTERs -----

    @staticmethod
    def safe_literal(value: str) -> str:
        """Sanitize a Python string for safe interpolation into a SPARQL ``"..."`` literal.

        Applied transforms (in order):
          1. Remove null bytes and Unicode bidi/format markers (RLO, LRE, BOM,
             isolates, etc.) — these can fool visual inspection and some
             SPARQL parsers into misreading injection attempts.
          2. Strip C0/C1 control characters except ``\\t``, ``\\n``, ``\\r``.
          3. Escape ``\\``, ``"``, ``\\r``, ``\\n``, ``\\t`` for literal safety.

        Use only on the read path (``FILTER``/``ASK``/``SELECT`` string
        interpolation). Writes must go through :meth:`add_quad` /
        :meth:`add_quads` with a typed :class:`pyoxigraph.Literal`.
        """
        # Strip bidi/format characters that can fool visual inspection and some parsers.
        bidi_markers = (
            "‪",  # LEFT-TO-RIGHT EMBEDDING
            "‫",  # RIGHT-TO-LEFT EMBEDDING
            "‬",  # POP DIRECTIONAL FORMATTING
            "‭",  # LEFT-TO-RIGHT OVERRIDE
            "‮",  # RIGHT-TO-LEFT OVERRIDE
            "⁦",  # LEFT-TO-RIGHT ISOLATE
            "⁧",  # RIGHT-TO-LEFT ISOLATE
            "⁨",  # FIRST STRONG ISOLATE
            "⁩",  # POP DIRECTIONAL ISOLATE
            "‎",  # LEFT-TO-RIGHT MARK
            "‏",  # RIGHT-TO-LEFT MARK
            "﻿",  # ZERO WIDTH NO-BREAK SPACE / BOM
        )
        cleaned = value.replace("\x00", "")
        for marker in bidi_markers:
            cleaned = cleaned.replace(marker, "")
        # Strip other C0/C1 control chars apart from whitespace we explicitly escape.
        cleaned = "".join(
            ch
            for ch in cleaned
            if (ch >= " ") or ch in ("\t", "\n", "\r")
        )
        return (
            cleaned.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\r", "\\r")
            .replace("\n", "\\n")
            .replace("\t", "\\t")
        )

    # ----- XSD literal constructors -----

    @staticmethod
    def string_literal(value: str) -> Literal:
        return Literal(value)

    @staticmethod
    def boolean_literal(value: bool) -> Literal:
        return Literal(
            "true" if value else "false",
            datatype=NamedNode("http://www.w3.org/2001/XMLSchema#boolean"),
        )

    @staticmethod
    def integer_literal(value: int) -> Literal:
        return Literal(
            str(value),
            datatype=NamedNode("http://www.w3.org/2001/XMLSchema#integer"),
        )

    @staticmethod
    def double_literal(value: float) -> Literal:
        return Literal(
            repr(value),
            datatype=NamedNode("http://www.w3.org/2001/XMLSchema#double"),
        )

    # ----- private -----

    @staticmethod
    def _open_store(path: str) -> pyoxigraph.Store:
        if path:
            os.makedirs(path, exist_ok=True)
            return pyoxigraph.Store(path=path)
        return pyoxigraph.Store()

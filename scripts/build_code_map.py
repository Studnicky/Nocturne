#!/usr/bin/env python3
"""Build a Cytoscape.js code map for the app/ package.

Walks app/ recursively, parses each .py file with ast, and emits:
  - One node per module, class, top-level function, method
  - Edges:
      calls   : best-effort same-package symbol resolution
      imports : module->module edges from `from app.x import Y` / `import app.x`
      dag     : hand-annotated LangGraph topology edges

Output: docs/code-map.cytoscape.json
"""

from __future__ import annotations

import ast
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
APP_ROOT: Path = REPO_ROOT / "app"
OUTPUT_PATH: Path = REPO_ROOT / "docs" / "code-map.cytoscape.json"


@dataclass
class Node:
    """Cytoscape node record."""

    id: str
    label: str
    kind: str  # module|class|function|method
    module: str
    parent: str | None
    description: str

    def to_cyto(self) -> dict:
        data: dict = {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "module": self.module,
            "description": self.description,
        }
        if self.parent is not None:
            data["parent"] = self.parent
        else:
            data["parent"] = None
        return {"data": data}


@dataclass
class Edge:
    """Cytoscape edge record."""

    source: str
    target: str
    kind: str  # calls|imports|dag
    label: str | None = None

    def to_cyto(self) -> dict:
        data: dict = {
            "id": f"{self.source}->{self.target}:{self.kind}",
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
        }
        if self.label is not None:
            data["label"] = self.label
        return {"data": data}


@dataclass
class ModuleInfo:
    """Parsed metadata for a single module."""

    dotted: str
    path: Path
    tree: ast.Module
    # Mapping from local name -> dotted id of a known app-scope node, built
    # from imports and from locally defined classes/functions at module scope.
    symbol_map: dict[str, str] = field(default_factory=dict)


class CodeMapBuilder:
    """Orchestrates extraction of nodes + edges from the app/ package."""

    def __init__(self, app_root: Path, package_root: str = "app") -> None:
        self._app_root = app_root
        self._package_root = package_root
        self._nodes: dict[str, Node] = {}
        self._edges: list[Edge] = []
        self._modules: dict[str, ModuleInfo] = {}
        # All known node ids that qualify as call targets (functions + methods).
        self._callable_ids: set[str] = set()
        # Map from simple callable name -> set of dotted ids that share that name.
        self._callable_by_name: dict[str, set[str]] = {}
        # Map from class simple name -> dotted id for constructor resolution.
        self._class_by_name: dict[str, set[str]] = {}

    def build(self) -> dict:
        self._discover_modules()
        self._register_module_and_defs()
        self._register_packages()
        self._register_contains_edges()
        self._register_imports()
        self._register_calls()
        self._register_dag_edges()
        return {
            "elements": {
                "nodes": [n.to_cyto() for n in self._nodes.values()],
                "edges": [e.to_cyto() for e in self._edges],
            }
        }

    # ------------------------------------------------------------------
    # Package synthesis

    def _register_packages(self) -> None:
        """Synthesize package nodes for every dotted prefix of each module.

        Ensures every module has a chain of package ancestors back to the root
        package so the tree has a small set of roots rather than dozens of
        disconnected modules.
        """
        package_ids: set[str] = set()
        for dotted in self._modules.keys():
            parts = dotted.split(".")
            # Drop the last part (the module leaf itself); every prefix above it
            # is a package.
            for depth in range(1, len(parts)):
                package_ids.add(".".join(parts[:depth]))
        for pkg_id in sorted(package_ids):
            if pkg_id in self._nodes:
                # A module with the same dotted name already exists (e.g.,
                # `app/__init__.py` registered as a module). Skip — the module
                # node is the owner and will serve as the tree node.
                continue
            label = pkg_id.rsplit(".", 1)[-1] or pkg_id
            parent = pkg_id.rsplit(".", 1)[0] if "." in pkg_id else None
            self._nodes[pkg_id] = Node(
                id=pkg_id,
                label=label,
                kind="package",
                module=pkg_id,
                parent=parent,
                description=f"Package {pkg_id}.",
            )

    def _register_contains_edges(self) -> None:
        """Emit structural tree edges: package -> module -> class/function -> method."""
        seen: set[tuple[str, str]] = set()

        def add(parent: str, child: str) -> None:
            if parent not in self._nodes or child not in self._nodes:
                return
            key = (parent, child)
            if key in seen:
                return
            seen.add(key)
            self._edges.append(Edge(source=parent, target=child, kind="contains"))

        # package -> package | module
        for node in list(self._nodes.values()):
            if node.kind == "package" and node.parent:
                add(node.parent, node.id)
            elif node.kind == "module" and node.parent:
                add(node.parent, node.id)

        # module -> class / top-level function, class -> method
        for info in self._modules.values():
            for stmt in info.tree.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add(info.dotted, f"{info.dotted}.{stmt.name}")
                elif isinstance(stmt, ast.ClassDef):
                    class_id = f"{info.dotted}.{stmt.name}"
                    add(info.dotted, class_id)
                    for body_item in stmt.body:
                        if isinstance(body_item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            add(class_id, f"{class_id}.{body_item.name}")

    # ------------------------------------------------------------------
    # Discovery

    def _discover_modules(self) -> None:
        for py_path in sorted(self._app_root.rglob("*.py")):
            dotted = self._dotted_for(py_path)
            try:
                source = py_path.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=str(py_path))
            except (OSError, SyntaxError) as exc:  # pragma: no cover - defensive
                print(f"skip {py_path}: {exc}", file=sys.stderr)
                continue
            self._modules[dotted] = ModuleInfo(dotted=dotted, path=py_path, tree=tree)

    def _dotted_for(self, py_path: Path) -> str:
        rel = py_path.relative_to(self._app_root.parent).with_suffix("")
        parts = list(rel.parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    # ------------------------------------------------------------------
    # Node registration

    def _register_module_and_defs(self) -> None:
        for info in self._modules.values():
            self._register_module(info)
            self._register_top_level_defs(info)

    def _register_module(self, info: ModuleInfo) -> None:
        description = self._first_docline(ast.get_docstring(info.tree)) or self._auto_summary_module(info)
        label = info.dotted.rsplit(".", 1)[-1] or info.dotted
        # A package is a module backed by an __init__.py with at least one
        # sub-module beneath it. Reclassify those as kind="package" so the
        # tree has a clean root cluster above module leaves.
        kind = "package" if self._is_package(info) else "module"
        self._nodes[info.dotted] = Node(
            id=info.dotted,
            label=label,
            kind=kind,
            module=info.dotted,
            parent=self._parent_module_id(info.dotted),
            description=description,
        )

    def _is_package(self, info: ModuleInfo) -> bool:
        if info.path.name != "__init__.py":
            return False
        prefix = f"{info.dotted}."
        return any(other.startswith(prefix) for other in self._modules if other != info.dotted)

    def _parent_module_id(self, dotted: str) -> str | None:
        # The parent of a module is its dotted prefix. That prefix will be
        # either an existing `__init__.py`-backed module or a synthetic
        # package node registered later.
        if "." not in dotted:
            return None
        return dotted.rsplit(".", 1)[0]

    def _register_top_level_defs(self, info: ModuleInfo) -> None:
        for stmt in info.tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._register_function(info, stmt, parent_id=info.dotted, kind="function")
            elif isinstance(stmt, ast.ClassDef):
                self._register_class(info, stmt)

    def _register_class(self, info: ModuleInfo, node: ast.ClassDef) -> None:
        class_id = f"{info.dotted}.{node.name}"
        description = self._first_docline(ast.get_docstring(node)) or f"Class {node.name} in {info.dotted}."
        self._nodes[class_id] = Node(
            id=class_id,
            label=node.name,
            kind="class",
            module=info.dotted,
            parent=info.dotted,
            description=description,
        )
        info.symbol_map[node.name] = class_id
        self._class_by_name.setdefault(node.name, set()).add(class_id)
        for body_item in node.body:
            if isinstance(body_item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._register_function(
                    info,
                    body_item,
                    parent_id=class_id,
                    kind="method",
                    class_name=node.name,
                )

    def _register_function(
        self,
        info: ModuleInfo,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        parent_id: str,
        kind: str,
        class_name: str | None = None,
    ) -> None:
        fn_id = f"{parent_id}.{node.name}"
        description = self._first_docline(ast.get_docstring(node)) or self._auto_summary_callable(
            node=node, module=info.dotted, class_name=class_name
        )
        self._nodes[fn_id] = Node(
            id=fn_id,
            label=node.name,
            kind=kind,
            module=info.dotted,
            parent=parent_id,
            description=description,
        )
        self._callable_ids.add(fn_id)
        self._callable_by_name.setdefault(node.name, set()).add(fn_id)
        if kind == "function":
            info.symbol_map[node.name] = fn_id

    # ------------------------------------------------------------------
    # Imports

    def _register_imports(self) -> None:
        for info in self._modules.values():
            for stmt in ast.walk(info.tree):
                if isinstance(stmt, ast.ImportFrom):
                    self._handle_import_from(info, stmt)
                elif isinstance(stmt, ast.Import):
                    self._handle_import(info, stmt)

    def _handle_import_from(self, info: ModuleInfo, stmt: ast.ImportFrom) -> None:
        module = self._resolve_import_module(info, stmt)
        if module is None or not module.startswith(f"{self._package_root}."):
            return
        if module in self._modules and module != info.dotted:
            self._add_edge(info.dotted, module, "imports")
        for alias in stmt.names:
            if alias.name == "*":
                continue
            candidate = f"{module}.{alias.name}"
            local_name = alias.asname or alias.name
            if candidate in self._modules:
                info.symbol_map[local_name] = candidate
                if candidate != info.dotted:
                    self._add_edge(info.dotted, candidate, "imports")
            elif candidate in self._nodes:
                info.symbol_map[local_name] = candidate

    def _handle_import(self, info: ModuleInfo, stmt: ast.Import) -> None:
        for alias in stmt.names:
            name = alias.name
            if not name.startswith(f"{self._package_root}."):
                continue
            if name in self._modules and name != info.dotted:
                self._add_edge(info.dotted, name, "imports")
                local = alias.asname or name
                info.symbol_map[local] = name

    def _resolve_import_module(self, info: ModuleInfo, stmt: ast.ImportFrom) -> str | None:
        if stmt.level == 0:
            return stmt.module
        base_parts = info.dotted.split(".")
        # For packages (dotted refers to the package module), `from . import x`
        # resolves relative to the package itself, not its parent.
        if info.path.name == "__init__.py":
            current = base_parts
        else:
            current = base_parts[:-1]
        if stmt.level > len(current):
            return None
        anchor = current[: len(current) - (stmt.level - 1)]
        pieces = list(anchor)
        if stmt.module:
            pieces.extend(stmt.module.split("."))
        return ".".join(pieces) if pieces else None

    # ------------------------------------------------------------------
    # Calls

    def _register_calls(self) -> None:
        seen: set[tuple[str, str]] = set()
        for info in self._modules.values():
            for enclosing_id, call_node in self._iter_calls(info):
                target = self._resolve_call_target(info, call_node)
                if target is None or target == enclosing_id:
                    continue
                key = (enclosing_id, target)
                if key in seen:
                    continue
                seen.add(key)
                self._add_edge(enclosing_id, target, "calls")

    def _iter_calls(self, info: ModuleInfo):
        # Yield (enclosing_callable_id, Call node) for each call inside a
        # function/method body belonging to this module.
        def walk(owner_id: str, body: list[ast.stmt]) -> list[tuple[str, ast.Call]]:
            found: list[tuple[str, ast.Call]] = []
            for stmt in body:
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.Call):
                        found.append((owner_id, sub))
            return found

        out: list[tuple[str, ast.Call]] = []
        for stmt in info.tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_id = f"{info.dotted}.{stmt.name}"
                out.extend(walk(fn_id, stmt.body))
                self._collect_nested_callables(info, stmt, fn_id, out)
            elif isinstance(stmt, ast.ClassDef):
                class_id = f"{info.dotted}.{stmt.name}"
                for body_item in stmt.body:
                    if isinstance(body_item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        method_id = f"{class_id}.{body_item.name}"
                        out.extend(walk(method_id, body_item.body))
                        self._collect_nested_callables(info, body_item, method_id, out)
        return out

    def _collect_nested_callables(
        self,
        info: ModuleInfo,
        parent: ast.FunctionDef | ast.AsyncFunctionDef,
        parent_id: str,
        sink: list[tuple[str, ast.Call]],
    ) -> None:
        # Treat calls inside nested functions as calls by the enclosing named
        # definition — LangGraph worker factories rely on closures.
        for stmt in parent.body:
            for sub in ast.walk(stmt):
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub is not parent:
                    for inner in sub.body:
                        for maybe_call in ast.walk(inner):
                            if isinstance(maybe_call, ast.Call):
                                sink.append((parent_id, maybe_call))

    def _resolve_call_target(self, info: ModuleInfo, call: ast.Call) -> str | None:
        func = call.func
        # Simple name: foo(...)
        if isinstance(func, ast.Name):
            return self._resolve_symbol(info, func.id)
        # Attribute: a.b(...), a.b.c(...)
        if isinstance(func, ast.Attribute):
            root, chain = self._flatten_attribute(func)
            if root is None:
                return None
            base = self._resolve_symbol(info, root)
            if base is not None:
                candidate = ".".join([base, *chain])
                if candidate in self._callable_ids:
                    return candidate
            # Fall back to method-name-only match if attribute's tail matches a
            # known method in a single class.
            if chain:
                tail = chain[-1]
                matches = self._callable_by_name.get(tail, set())
                if len(matches) == 1:
                    only = next(iter(matches))
                    if self._nodes[only].kind == "method":
                        return only
        return None

    def _flatten_attribute(self, node: ast.Attribute) -> tuple[str | None, list[str]]:
        chain: list[str] = [node.attr]
        current: ast.AST = node.value
        while isinstance(current, ast.Attribute):
            chain.insert(0, current.attr)
            current = current.value
        if isinstance(current, ast.Name):
            return current.id, chain
        return None, chain

    def _resolve_symbol(self, info: ModuleInfo, name: str) -> str | None:
        mapped = info.symbol_map.get(name)
        if mapped is not None:
            return mapped
        # Local class constructor call `Foo()` inside same module may hit here
        # if we used a different ordering, guard anyway.
        if name in self._class_by_name:
            local = f"{info.dotted}.{name}"
            if local in self._nodes:
                return local
        return None

    # ------------------------------------------------------------------
    # DAG

    def _register_dag_edges(self) -> None:
        orch = "app.services.orchestrator.NocturneOrchestrator"
        scout = "app.services.scout_subgraph.ScoutGraph"
        scout_as = "app.services.scout_subgraph.scout_as_node"
        dag_edges: list[tuple[str, str, str]] = [
            # top-level orchestrator DAG
            (f"{orch}.intake_node", f"{orch}.specialist_plan_node", "handoff.ready"),
            (
                f"{orch}.specialist_plan_node",
                f"{orch}._build_scout_node",
                "Send[] per retrieval_plan.tasks",
            ),
            (f"{orch}._build_scout_node", scout_as, "subgraph-as-node wrapper"),
            (scout_as, f"{scout}.invoke", "compiled ScoutGraph entry"),
            # scout subgraph internal pipeline
            (f"{scout}.build_query", f"{scout}.search", ""),
            (f"{scout}.search", f"{scout}.fetch", ""),
            (f"{scout}.fetch", f"{scout}.qualify", ""),
            (f"{scout}.qualify", f"{scout}.aggregate", ""),
            # fan-in back into the top-level graph
            (
                f"{orch}._build_scout_node",
                f"{orch}.specialist_node",
                "fan-in via append_worker_results",
            ),
        ]
        for source, target, label in dag_edges:
            if source not in self._nodes or target not in self._nodes:
                print(
                    f"warning: dag edge references unknown node: {source} -> {target}",
                    file=sys.stderr,
                )
                continue
            self._edges.append(Edge(source=source, target=target, kind="dag", label=label))

    # ------------------------------------------------------------------
    # Helpers

    def _add_edge(self, source: str, target: str, kind: str) -> None:
        if source not in self._nodes or target not in self._nodes:
            return
        self._edges.append(Edge(source=source, target=target, kind=kind))

    @staticmethod
    def _first_docline(docstring: str | None) -> str:
        if not docstring:
            return ""
        for line in docstring.splitlines():
            stripped = line.strip()
            if stripped:
                return stripped
        return ""

    @staticmethod
    def _auto_summary_module(info: ModuleInfo) -> str:
        n_cls = sum(1 for s in info.tree.body if isinstance(s, ast.ClassDef))
        n_fn = sum(1 for s in info.tree.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)))
        return f"Module {info.dotted} ({n_cls} classes, {n_fn} top-level functions)."

    @staticmethod
    def _auto_summary_callable(
        *,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        module: str,
        class_name: str | None,
    ) -> str:
        args = [a.arg for a in node.args.args]
        sig = ", ".join(args)
        if class_name is not None:
            return f"Method {class_name}.{node.name}({sig}) in {module}."
        return f"Function {node.name}({sig}) in {module}."


def main() -> int:
    builder = CodeMapBuilder(APP_ROOT)
    elements = builder.build()
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(elements, indent=2) + "\n", encoding="utf-8")

    n_nodes = len(elements["elements"]["nodes"])
    n_edges = len(elements["elements"]["edges"])
    kinds_n: dict[str, int] = {}
    for node in elements["elements"]["nodes"]:
        kinds_n[node["data"]["kind"]] = kinds_n.get(node["data"]["kind"], 0) + 1
    kinds_e: dict[str, int] = {}
    for edge in elements["elements"]["edges"]:
        kinds_e[edge["data"]["kind"]] = kinds_e.get(edge["data"]["kind"], 0) + 1

    print(f"wrote {OUTPUT_PATH.relative_to(REPO_ROOT)}")
    print(f"  nodes: {n_nodes} {kinds_n}")
    print(f"  edges: {n_edges} {kinds_e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

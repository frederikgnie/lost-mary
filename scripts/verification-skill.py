#!/usr/bin/env python3
"""verification-skill: find a project's real entry points and keep a verification skill in step with them.

Why this exists
---------------
`/validate` stops at lint, types and tests. A change can pass all three and still break the path a user takes:
the console script, the endpoint, the dashboard callback. Lauren Tan's practice (github.com/poteto/
verification-skill-example) is a project-local skill that drives the production user path, plus a feature map
an agent reads one file of. This CLI is the deterministic half of that: it finds the entry points, writes the
skill's skeleton, and later says when the skill no longer matches the code. Driving the paths and filling the
map is the agent's half (skills/create-verification-skill/SKILL.md).

Subcommands (ROOT defaults to the project this file sits in when copied into one, else the cwd):

  scan     [ROOT] [--json]          list the entry points: Python console scripts, `python -m` modules and
                                    scripts with a `__main__` guard (argparse / click / typer), web services
                                    (FastAPI, Flask, Starlette) with their routes, dashboards (Dash, Streamlit,
                                    Panel, Gradio) with their callbacks and component ids, and package.json
                                    scripts. Side-effect hints (to_parquet, to_sql, open(..., "w"), ...) are
                                    read from each entry file and the project modules it imports.
  scaffold [ROOT] --name N [--force] [--dest DIR]
                                    write `.claude/skills/verify-N/` (or DIR): SKILL.md, the feature index,
                                    one feature file per entry point, manifest.json and a copy of this file as
                                    verify.py, so the project needs nothing from the agent library to run it.
  doctor   [ROOT] [--skill DIR]     run before driving anything: the map against a fresh scan (NEW, GONE and
                                    DRIFT entry points, ORPHAN feature files), feature files still holding
                                    TODO, a module installed as a stale non-editable copy, and ports already
                                    taken by a server that may predate the last edit.
  refresh  [ROOT] [--skill DIR]     after a DRIFT / NEW / GONE: rewrite the manifest and each feature file's
                                    detected block, add stubs for new entry points; hand-written text is kept
                                    and a GONE feature file is named, not deleted.

Nothing here launches the project: what runs it is the agent, path by path, under the project's own rules.

Exit codes: 0 ok; 1 doctor or refresh found a problem (each on a `FAIL` line, with what to do next); 2 usage
or unreadable input. Stdlib only, Python 3.11+, so the copy runs on the project's own interpreter.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".tox",
        ".nox",
        "build",
        "dist",
        "site-packages",
        "tests",
        "test",
        "docs",
    }
)
MANIFEST = "manifest.json"
FEATURES = Path("references") / "features"
DETECTED_BEGIN = "<!-- detected: begin (verify.py refresh rewrites this block) -->"
DETECTED_END = "<!-- detected: end -->"
INDEX_BEGIN = "<!-- entries: begin (verify.py refresh rewrites this block) -->"
INDEX_END = "<!-- entries: end -->"
TABLE_BEGIN = "<!-- launch table: begin (verify.py refresh rewrites this block) -->"
TABLE_END = "<!-- launch table: end -->"
TODO = re.compile(r"\bTODO\b")
SHOW_COMPONENTS = 40  # a large Dash app has hundreds of ids; the manifest keeps them all for drift
ANSI = re.compile(r"\x1b\[[0-9;]*m")
DEFAULT_PORTS = {"fastapi": 8000, "starlette": 8000, "flask": 5000, "dash": 8050, "streamlit": 8501, "panel": 5006}
DEFAULT_PORTS["gradio"] = 7860
ROUTE_METHODS = frozenset({"get", "post", "put", "delete", "patch", "head", "options", "route", "websocket"})
WRITE_ATTRS = frozenset(
    {
        "to_parquet",
        "to_csv",
        "to_sql",
        "to_excel",
        "to_json",
        "to_pickle",
        "to_feather",
        "write_text",
        "write_bytes",
        "savefig",
        "write_html",
        "write_image",
        "commit",
        "executemany",
    }
)
WRITE_CALLS = frozenset({"connect", "create_engine"})  # sqlite3.connect, sqlalchemy.create_engine
STREAMLIT_WIDGETS = frozenset(
    {"button", "selectbox", "multiselect", "slider", "date_input", "text_input", "number_input", "radio", "checkbox"}
)
SERVICE_FRAMEWORKS = {"FastAPI": "fastapi", "Flask": "flask", "Starlette": "starlette"}
DASHBOARD_FRAMEWORKS = {"Dash": "dash", "Blocks": "gradio", "Interface": "gradio"}


@dataclass
class Entry:
    id: str
    kind: str  # cli | service | dashboard | web
    name: str
    source: str  # posix path relative to the root
    launch: str
    detected_by: str
    framework: str = ""
    module: str | None = None  # importable module behind it, for the install check
    port: int | None = None
    url: str | None = None
    surface: list[str] = field(default_factory=list)  # routes, subcommands, options, callbacks, component ids
    writes: list[str] = field(default_factory=list)  # side-effect hints, `call @ file:line`


@dataclass
class FileFacts:
    path: Path
    rel: str
    module: str | None
    imports: set[str] = field(default_factory=set)
    project_imports: set[str] = field(default_factory=set)
    apps: dict[str, str] = field(default_factory=dict)  # variable -> framework
    routes: list[str] = field(default_factory=list)
    callbacks: list[str] = field(default_factory=list)
    component_ids: list[str] = field(default_factory=list)
    widgets: list[str] = field(default_factory=list)
    cli_commands: list[str] = field(default_factory=list)
    cli_options: list[str] = field(default_factory=list)
    cli_framework: str = ""
    has_main: bool = False
    servable: bool = False
    run_receivers: set[str] = field(default_factory=set)  # `x` of each `x.run()`, `.launch()`, `.serve()`
    ports: list[int] = field(default_factory=list)
    constants: dict[str, int] = field(default_factory=dict)  # module-level `NAME = <int>`, for ports
    port_default: int | None = None  # `add_argument("--port", default=...)`
    writes: list[str] = field(default_factory=list)


# --- scanning -----------------------------------------------------------------------------------


def _name(node: ast.AST) -> str:
    """`a.b.c` for an attribute chain, `c` for a name, "" otherwise."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _name(node.value)
        return f"{head}.{node.attr}" if head else node.attr
    return ""


def _str_arg(call: ast.Call, index: int = 0) -> str | None:
    arg = call.args[index] if len(call.args) > index else None
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    return None


def _kw(call: ast.Call, key: str) -> Any:
    for keyword in call.keywords:
        if keyword.arg == key and isinstance(keyword.value, ast.Constant):
            return keyword.value.value
    return None


def module_of(rel: Path, root: Path) -> str | None:
    """Dotted module name of a file when every directory up to its import root is a package, else None."""
    parts = list(rel.with_suffix("").parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    if not parts:
        return None
    base = root / "src" if rel.parts[0] == "src" else root
    for depth in range(1, len(parts)):
        if not (base.joinpath(*parts[:depth]) / "__init__.py").is_file():
            return None
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) or None


def _is_main_guard(node: ast.stmt) -> bool:
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return False
    sides = [node.test.left, *node.test.comparators]
    names = {_name(side) for side in sides}
    consts = {side.value for side in sides if isinstance(side, ast.Constant)}
    return "__name__" in names and "__main__" in consts


def read_facts(path: Path, root: Path) -> FileFacts | None:
    rel = path.relative_to(root)
    facts = FileFacts(path=path, rel=rel.as_posix(), module=module_of(rel, root))
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError, OSError):
        return None
    facts.has_main = any(_is_main_guard(node) for node in tree.body)
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and type(node.value.value) is int:
            facts.constants.update({t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)})
    if rel.name == "__main__.py":
        facts.has_main = True
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            facts.imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            facts.imports.add(node.module)
            facts.imports.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            ctor = _name(node.value.func).rsplit(".", 1)[-1]
            framework = SERVICE_FRAMEWORKS.get(ctor) or DASHBOARD_FRAMEWORKS.get(ctor)
            if ctor == "Typer":
                facts.cli_framework = "typer"
            for target in node.targets:
                if framework and isinstance(target, ast.Name):
                    facts.apps[target.id] = framework
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            _read_decorators(node, facts)
        if isinstance(node, ast.Call):
            _read_call(node, facts)
    if not _imports(facts, "gradio"):
        facts.apps = {var: fw for var, fw in facts.apps.items() if fw != "gradio"}
    if not _imports(facts, "dash"):
        facts.callbacks.clear()  # Typer's @app.callback() is no Dash callback
    if _imports(facts, "streamlit"):
        facts.apps.setdefault("st", "streamlit")
    if not facts.ports and facts.port_default is not None:
        facts.ports.append(facts.port_default)
    if facts.servable and not any(fw == "panel" for fw in facts.apps.values()):
        facts.apps.setdefault("pn", "panel")
    return facts


def _imports(facts: FileFacts, package: str) -> bool:
    return any(name == package or name.startswith(f"{package}.") for name in facts.imports)


def _runs(importer: FileFacts, app_file: FileFacts) -> bool:
    """Whether `importer` runs an app it imported from `app_file`: `from app import app; app.run()` or
    `import app; app.app.run()`."""
    mod = app_file.module
    if not mod:
        return False
    for receiver in importer.run_receivers:
        head = receiver.split(".", 1)[0]
        if f"{mod}.{head}" in importer.imports or receiver.startswith(f"{mod}.") or mod.endswith(f".{head}"):
            return True
    return False


def _constructed_apps(facts: FileFacts) -> dict[str, str]:
    """The apps a constructor call made, without the Streamlit and Panel module stand-ins read_facts adds."""
    return {v: fw for v, fw in facts.apps.items() if (v, fw) not in {("st", "streamlit"), ("pn", "panel")}}


def _read_decorators(node: ast.FunctionDef | ast.AsyncFunctionDef, facts: FileFacts) -> None:
    for decorator in node.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        full = _name(call.func if call else decorator)
        attr = full.rsplit(".", 1)[-1]
        if call and attr in ROUTE_METHODS and "." in full and not full.startswith(("click.", "typer.")):
            path = _str_arg(call)
            if path is not None and (path.startswith("/") or path == ""):
                methods = [attr.upper()] if attr != "route" else ["GET"]
                listed = next((kw.value for kw in call.keywords if kw.arg == "methods"), None)
                if isinstance(listed, ast.List | ast.Tuple):
                    methods = [elt.value for elt in listed.elts if isinstance(elt, ast.Constant)]
                facts.routes.extend(f"{method} {path or '/'}" for method in methods)
                continue
        if attr == "callback" and call is not None:
            outputs: list[str] = []
            inputs: list[str] = []
            for arg in [*call.args, *(kw.value for kw in call.keywords)]:
                for sub in ast.walk(arg):
                    if isinstance(sub, ast.Call):
                        kind = _name(sub.func).rsplit(".", 1)[-1]
                        cid, prop = _str_arg(sub), _str_arg(sub, 1)
                        if cid and kind == "Output":
                            outputs.append(f"{cid}.{prop or '?'}")
                        elif cid and kind in {"Input", "State"}:
                            inputs.append(f"{cid}.{prop or '?'}")
            facts.callbacks.append(f"callback {node.name}: {', '.join(outputs) or '?'} <- {', '.join(inputs) or '?'}")
            continue
        if attr in {"command", "group"} and (full.startswith(("click.", "typer.")) or "." in full):
            name = (_str_arg(call) if call else None) or node.name.replace("_", "-")
            facts.cli_commands.append(name)
            if full.startswith("click."):
                facts.cli_framework = facts.cli_framework or "click"
            elif not facts.cli_framework and full.split(".", 1)[0] != "click":
                facts.cli_framework = "click/typer"
        elif attr in {"option", "argument"} and full.startswith("click.") and call is not None:
            opt = _str_arg(call)
            if opt:
                facts.cli_options.append(opt)


def _port_value(node: ast.expr | None, facts: FileFacts) -> int | None:
    """A port given as a literal, a module constant (`DEFAULT_PORT`) or the CLI's `--port` default."""
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.Name):
        return facts.constants.get(node.id)
    if isinstance(node, ast.Attribute) and node.attr == "port":
        return facts.port_default
    return None


def _read_call(node: ast.Call, facts: FileFacts) -> None:
    full = _name(node.func)
    attr = full.rsplit(".", 1)[-1]
    if attr == "ArgumentParser":
        facts.cli_framework = facts.cli_framework or "argparse"
    elif attr == "add_parser":
        name = _str_arg(node)
        if name:
            facts.cli_commands.append(name)
    elif attr == "add_argument":
        name = _str_arg(node)
        if name:
            facts.cli_options.append(name)
        if name == "--port":
            facts.port_default = _port_value(next((k.value for k in node.keywords if k.arg == "default"), None), facts)
    elif attr == "servable" or (attr == "serve" and full.startswith(("pn.", "panel."))):
        facts.servable = True
    if attr in {"run", "run_server", "launch", "serve"}:
        if "." in full:
            facts.run_receivers.add(full.rsplit(".", 1)[0])
        given = next((k.value for k in node.keywords if k.arg in {"port", "server_port"}), None)
        port = _port_value(given, facts)
        if port is not None:
            facts.ports.append(port)
    if full.startswith("st.") and attr in STREAMLIT_WIDGETS:
        label = _str_arg(node)
        if label:
            facts.widgets.append(f"st.{attr} {label!r}")
    cid = _kw(node, "id")
    if isinstance(cid, str) and full.split(".", 1)[0] in {"dcc", "html", "dbc", "dash_table", "dmc"}:
        facts.component_ids.append(f"{attr}#{cid}")
    line = getattr(node, "lineno", 0)
    if attr in WRITE_ATTRS and "." in full:
        facts.writes.append(f"{attr} @ {facts.rel}:{line}")
    elif attr in WRITE_CALLS and full.split(".", 1)[0] in {"sqlite3", "sqlalchemy", "duckdb", "create_engine"}:
        facts.writes.append(f"{full} @ {facts.rel}:{line}")
    elif full == "open":
        mode = _str_arg(node, 1) or _kw(node, "mode")
        if isinstance(mode, str) and set(mode) & set("wax"):
            facts.writes.append(f"open(..., {mode!r}) @ {facts.rel}:{line}")


def python_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            if name.endswith(".py") and not name.startswith(("test_", "conftest")) and not name.endswith("_test.py"):
                found.append(Path(dirpath) / name)
    return found


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "entry"


def _entry_id(kind: str, name: str) -> str:
    """`cli-eupf`, `service-api`; a file named after its kind (`dashboard.py`) is just `dashboard`."""
    slug = _slug(name)
    return kind if slug == kind else f"{kind}-{slug}"


def _runner(root: Path) -> str:
    return "uv run " if (root / "uv.lock").is_file() else ""


def _module_file(module: str, facts_by_module: dict[str, FileFacts]) -> FileFacts | None:
    return facts_by_module.get(module) or facts_by_module.get(f"{module}.__init__")


def _writes_reached(facts: FileFacts, facts_by_module: dict[str, FileFacts]) -> list[str]:
    """Side-effect hints in the file and in the project modules it imports (one level)."""
    hints = list(facts.writes)
    for name in sorted(facts.imports):
        target = None
        probe = name
        while probe and target is None:
            target = _module_file(probe, facts_by_module)
            probe = probe.rpartition(".")[0]
        if target is not None and target is not facts:
            hints.extend(hint for hint in target.writes if hint not in hints)
    return hints


def _project_imports(facts: FileFacts, by_module: dict[str, FileFacts]) -> set[str]:
    """The project files (by rel path) a file imports: each import name resolved to its longest project module."""
    found: set[str] = set()
    for name in facts.imports:
        probe = name
        while probe:
            target = _module_file(probe, by_module)
            if target is not None and target is not facts:
                found.add(target.rel)
                break
            probe = probe.rpartition(".")[0]
    return found


def _ui_surface(facts: FileFacts) -> list[str]:
    return (
        [f"route {r}" for r in facts.routes]
        + facts.callbacks
        + [f"component {c}" for c in facts.component_ids]
        + [f"widget {w}" for w in facts.widgets]
    )


def scan(root: Path) -> list[Entry]:
    root = root.resolve()
    home = Path.home().resolve()
    if root == home or root in home.parents:
        raise SystemExit("scan: refusing to walk the home directory or one above it; pass the project path")
    runner = _runner(root)
    all_facts = [facts for path in python_files(root) if (facts := read_facts(path, root)) is not None]
    by_module = {facts.module: facts for facts in all_facts if facts.module}
    imported_by: dict[str, set[str]] = {}
    for facts in all_facts:
        for rel in _project_imports(facts, by_module):
            imported_by.setdefault(rel, set()).add(facts.rel)
    entries: list[Entry] = []
    used_files: set[str] = set()

    def add(entry: Entry) -> None:
        entries.append(entry)

    pyproject = root / "pyproject.toml"
    scripts: dict[str, str] = {}
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError):
            data = {}
        scripts.update(data.get("project", {}).get("scripts", {}) or {})
        scripts.update(data.get("tool", {}).get("poetry", {}).get("scripts", {}) or {})
    for name, target in sorted(scripts.items()):
        if not isinstance(target, str) or ":" not in target:
            continue
        module = target.split(":", 1)[0].strip()
        facts = _module_file(module, by_module)
        entry = Entry(
            id=_entry_id("cli", name),
            kind="cli",
            name=name,
            source=facts.rel if facts else module,
            launch=f"{runner}{name}",
            detected_by="pyproject [project.scripts]",
            module=module,
        )
        if facts:
            used_files.add(facts.rel)
            entry.framework = facts.cli_framework
            entry.surface = [f"command {c}" for c in facts.cli_commands] + [f"option {o}" for o in facts.cli_options]
            entry.writes = _writes_reached(facts, by_module)
        add(entry)

    services = []
    dashboards = []
    components: list[FileFacts] = []  # UI pieces another project module imports: tabs, pages, routers
    for facts in all_facts:
        frameworks = set(facts.apps.values())
        # Only a file whose sole "app" is the Streamlit or Panel module (a tab, a page) is a piece: a constructed
        # app (`app = Dash()`, `api = FastAPI()`) another module imports and runs is still the entry point.
        if (
            facts.apps
            and not _constructed_apps(facts)
            and not facts.has_main
            and facts.rel in imported_by
            and not facts.servable
        ):
            components.append(facts)
            continue
        service_fw = next((fw for fw in ("fastapi", "flask", "starlette") if fw in frameworks), None)
        dash_fw = next((fw for fw in ("dash", "streamlit", "panel", "gradio") if fw in frameworks), None)
        if service_fw:
            services.append((facts, service_fw))
        elif dash_fw:
            dashboards.append((facts, dash_fw))
        elif facts.has_main and facts.cli_framework and facts.rel not in used_files:
            mod = facts.module
            if mod and mod.endswith(".__main__"):
                mod = mod[: -len(".__main__")]  # `python -m pkg`; the install probe keeps pkg.__main__
            launch = f"{runner}python -m {mod}" if mod else f"{runner}python {facts.rel}"
            add(
                Entry(
                    id=_entry_id("cli", mod.rsplit(".", 1)[-1] if mod else Path(facts.rel).stem),
                    kind="cli",
                    name=mod or facts.rel,
                    source=facts.rel,
                    launch=launch,
                    detected_by=f"__main__ guard + {facts.cli_framework}",
                    framework=facts.cli_framework,
                    module=facts.module,
                    surface=[f"command {c}" for c in facts.cli_commands] + [f"option {o}" for o in facts.cli_options],
                    writes=_writes_reached(facts, by_module),
                )
            )

    # Routes declared on routers in other files belong to the service when there is exactly one.
    loose_routes = [r for facts in all_facts if not facts.apps for r in facts.routes]
    for facts, framework in services:
        var = next(v for v, fw in facts.apps.items() if fw == framework)
        port = facts.ports[0] if facts.ports else DEFAULT_PORTS[framework]
        target = f"{facts.module}:{var}" if facts.module else f"{Path(facts.rel).stem}:{var}"
        if facts.has_main:
            launch = f"{runner}python -m {facts.module}" if facts.module else f"{runner}python {facts.rel}"
        elif framework == "flask":
            launch = f"{runner}flask --app {target} run --port {port}"
        else:
            launch = f"{runner}uvicorn {target} --port {port}"
        routes = facts.routes + (loose_routes if len(services) == 1 else [])
        add(
            Entry(
                id=_entry_id("service", Path(facts.rel).stem),
                kind="service",
                name=target,
                source=facts.rel,
                launch=launch,
                detected_by=f"{framework} app `{var}`",
                framework=framework,
                module=facts.module,
                port=port,
                url=f"http://127.0.0.1:{port}/",
                surface=[f"route {r}" for r in routes],
                writes=_writes_reached(facts, by_module),
            )
        )

    # Pages, tabs and callback modules belong to the dashboard that imports them (directly or through another
    # piece), else to the only dashboard there is.
    pieces = components + [f for f in all_facts if not f.apps and (f.callbacks or f.component_ids or f.widgets)]

    def owners(piece: FileFacts) -> set[str]:
        seen, todo, found = {piece.rel}, [piece.rel], set()
        dash_rels = {d.rel for d, _ in dashboards}
        while todo:
            for parent in imported_by.get(todo.pop(), set()):
                if parent in dash_rels:
                    found.add(parent)
                elif parent not in seen:
                    seen.add(parent)
                    todo.append(parent)
        return found

    attached: dict[str, list[str]] = {}
    for piece in pieces:
        homes = owners(piece) or ({dashboards[0][0].rel} if len(dashboards) == 1 else set())
        for home in homes:
            attached.setdefault(home, []).extend(_ui_surface(piece))
    by_rel = {f.rel: f for f in all_facts}
    for facts, framework in dashboards:
        port = facts.ports[0] if facts.ports else DEFAULT_PORTS[framework]
        # Streamlit runs a script as __main__, so a main guard around st.* calls is no launcher of its own; only
        # a file that starts the server itself (it imports streamlit.web: `cli.main`, `bootstrap.run`) is.
        own_launcher = facts.has_main and (framework != "streamlit" or _imports(facts, "streamlit.web"))
        # `app = Dash()` in app.py, run by `index.py` under its main guard: launch the runner - one that runs
        # the imported app (`app.run()`, `demo.launch()`), not an export script that only borrows it.
        runners = sorted(r for r in imported_by.get(facts.rel, set()) if by_rel[r].has_main and _runs(by_rel[r], facts))
        if framework == "streamlit" and not own_launcher:
            launch = f"{runner}streamlit run {facts.rel} --server.port {port} --server.headless true"
        elif framework == "panel" and not facts.has_main:
            launch = f"{runner}panel serve {facts.rel} --port {port}"
        elif not facts.has_main and len(runners) == 1:
            importer = by_rel[runners[0]]
            launch = f"{runner}python -m {importer.module}" if importer.module else f"{runner}python {importer.rel}"
        elif facts.module:
            launch = f"{runner}python -m {facts.module}"
        else:
            launch = f"{runner}python {facts.rel}"
        add(
            Entry(
                id=_entry_id("dashboard", Path(facts.rel).stem),
                kind="dashboard",
                name=facts.rel,
                source=facts.rel,
                launch=launch,
                detected_by=f"{framework} app",
                framework=framework,
                module=facts.module,
                port=port,
                url=f"http://127.0.0.1:{port}/",
                surface=list(dict.fromkeys(_ui_surface(facts) + attached.get(facts.rel, []))),
                writes=_writes_reached(facts, by_module),
            )
        )

    package_json = root / "package.json"
    if package_json.is_file():
        try:
            npm_scripts = json.loads(package_json.read_text(encoding="utf-8")).get("scripts", {}) or {}
        except (json.JSONDecodeError, OSError):
            npm_scripts = {}
        for name in ("dev", "start", "serve", "preview"):
            if name in npm_scripts:
                add(
                    Entry(
                        id=f"web-{name}",
                        kind="web",
                        name=f"npm run {name}",
                        source="package.json",
                        launch=f"npm run {name}",
                        detected_by=f"package.json scripts.{name}: {npm_scripts[name]}",
                        framework="node",
                    )
                )
    _unique_ids(entries)
    return entries


def _unique_ids(entries: list[Entry]) -> None:
    """Make clashing ids unique from each entry's own path, never from scan order: a counter would renumber
    `service-main-2` when a new `main.py` sorts earlier, and refresh would then write one service's map into
    the feature file whose prose describes another. Every member of a clash is qualified - by its directory,
    then by its name - so an id is a function of the entry alone; only a residue that still clashes after
    both falls back to a counter, in (source, name) order."""
    groups: dict[str, list[Entry]] = {}
    for entry in entries:
        groups.setdefault(entry.id, []).append(entry)
    for base, group in groups.items():
        if len(group) < 2:
            continue
        for entry in group:
            parent = Path(entry.source).parent.as_posix()
            entry.id = f"{base}-{_slug(parent)}" if parent not in {"", "."} else base
        ids = [e.id for e in group]
        for entry in group:
            if ids.count(entry.id) > 1:
                entry.id = f"{entry.id}-{_slug(entry.name)}"
    seen: set[str] = set()
    for entry in sorted(entries, key=lambda e: (e.source, e.name)):
        base, n = entry.id, 2
        while entry.id in seen:
            entry.id = f"{base}-{n}"
            n += 1
        seen.add(entry.id)


# --- the skill files ------------------------------------------------------------------------


def _hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def _git_head(root: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


def manifest_for(root: Path, name: str, entries: list[Entry]) -> dict[str, Any]:
    return {
        "version": 1,
        "skill": f"verify-{name}",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": _git_head(root),
        "entries": [{**asdict(e), "sha256": _hash(root / e.source)} for e in entries],
    }


def detected_block(entry: Entry) -> str:
    lines = [DETECTED_BEGIN, "", f"- Source: `{entry.source}` ({entry.detected_by})", f"- Launch: `{entry.launch}`"]
    if entry.url:
        lines.append(f"- URL: {entry.url}")
    if entry.surface:
        lines.append("- Surface:")
        components = [item for item in entry.surface if item.startswith("component ")]
        shown = [item for item in entry.surface if not item.startswith("component ")] + components[:SHOW_COMPONENTS]
        lines.extend(f"  - `{item}`" for item in shown)
        if len(components) > SHOW_COMPONENTS:
            lines.append(f"  - ... {len(components) - SHOW_COMPONENTS} more component ids (manifest.json)")
    lines.append("- Side-effect hints:" if entry.writes else "- Side-effect hints: none found by the scan")
    lines.extend(f"  - `{hint}`" for hint in entry.writes)
    lines += ["", DETECTED_END]
    return "\n".join(lines)


DRIVE = {
    "cli": (
        "Run the installed command from the project root, exactly as a user or a scheduler does - "
        "`{launch} <args>` - never by importing the function. Read the exit code, stdout/stderr, and every file "
        "it writes (open it: row count, columns, the date range it claims). Use a scratch output directory the "
        "suite owns."
    ),
    "service": (
        "Start `{launch}` from this checkout in the background (after your last edit), wait until {url} answers, "
        "then call each route the change touches with real HTTP (`curl -s -w '%{{http_code}}'`; `curl.exe` from "
        "PowerShell): status code, body fields, and what the call persisted. Stop the server at the end."
    ),
    "dashboard": (
        "Start `{launch}` from this checkout in the background (after your last edit) and wait until {url} "
        "answers. The lead drives it in the browser tools (navigate, read_page / find, click and type like a "
        "user, then read_network_requests for the callback responses). A subagent with only Bash drives the same "
        "callbacks over HTTP (Dash: POST `/_dash-update-component`) and says that the page itself was not "
        "rendered. Assert on component state and callback payloads, not on screenshots. Stop the server at the "
        "end."
    ),
    "web": "Start `{launch}`, open the URL it prints in the browser tools, and drive the page the change touches.",
}


def feature_file(entry: Entry) -> str:
    drive = DRIVE[entry.kind].format(launch=entry.launch, url=entry.url or "the URL it prints")
    return f"""# {entry.name} ({entry.kind})

{detected_block(entry)}

## Sub-features

- TODO: group the detected surface into what a user does with it (one line each); drop internal plumbing.

## How a user reaches it

- TODO: who runs it and how - a scheduler, an analyst at the CLI, a dashboard tab - and with which inputs.

## Driving it

{drive}

## Paths to cover

Fill each line after running it once: the exact command, request or interaction, and the end state you saw.

- success: TODO
- error: TODO (bad input - unknown area, a date outside the data, a missing file - and what the user is told)
- empty: TODO (a day or area with no data: what is shown or written; never a crash or a silent empty file)
- persistence: TODO (what it writes, and how you read it back after a restart; "none" if it writes nothing)
- unreachable: TODO (each path this harness cannot reach - credentials, a live exchange or production database -
  with the reason and the closest real path covered; "none" if every path is reachable)

## Gotchas

- TODO: what lies here - stale caches, timezone (CET/CEST vs UTC delivery periods), DST days with 23 or 25 hours,
  a server left running from an earlier checkout. "none" once you have looked.
"""


def index_block(entries: list[Entry]) -> str:
    lines = [INDEX_BEGIN, ""]
    for kind in ("cli", "service", "dashboard", "web"):
        group = [e for e in entries if e.kind == kind]
        if group:
            lines.append(f"### {kind}")
            lines.append("")
            lines.extend(f"- [{e.id}]({e.id}.md): `{e.launch}`" for e in group)
            lines.append("")
    lines.append(INDEX_END)
    return "\n".join(lines)


def readme(entries: list[Entry]) -> str:
    return f"""# Feature map

One file per entry point; each says what exists, how a user reaches it, how to drive it, which paths a change
must cover, and what usually lies. Open only the files the change under test touches.

## Baseline

- `verify.py doctor` exits 0 before anything is driven.
- Servers and dashboards are started from this checkout after the last edit and stopped afterwards.
- Never drive a path that writes to production or reaches a live exchange: use the project's dry-run or sandbox
  flag, or list the path as unreachable.

## Entry points

{index_block(entries)}

## Full sweep

For a broad regression, walk the files above top to bottom, success path first, then error, empty and
persistence.
"""


SKILL_TEMPLATE = """---
name: verify-{name}
description: {description}
disable-model-invocation: true
---

# Verify {name}

Generated by `/create-verification-skill`; `/maintain-verification-skill` keeps it in step with the code.

## 1. Doctor first

```bash
python .claude/skills/verify-{name}/verify.py doctor
```

Fix every `FAIL` before driving: a map that lags the code, a stale non-editable install or a server started
before your last edit is not evidence.

## 2. Pick the feature files

`references/features/README.md` indexes one file per entry point. Read the ones the change touches, not all.

## 3. Drive the production path

{entry_table}

For each file: launch it as the file says, then run every path it lists that the change can affect - success,
error, empty, persistence. Verify side effects, not pixels: exit codes, response bodies, callback payloads,
the rows of a file it wrote, a value read back after a restart. A mock counts only behind the same boundary a
missing external service would use (an exchange API, a market-data vendor), never in place of the code under
test.

## 4. Report the grade

State the strongest level the runs support, with the commands:

- `live-verified` - the entry point itself was driven in this session and its side effects checked.
- `unit-test-verified` - tests passed, the entry point was not driven.
- `static-only` - only lint, type or format checks ran.
- `blocked` - the environment stopped the drive (port taken, credentials, a vendor down): never a thinner pass.
- `failed` - the drive ran and the product misbehaved.

Name every path you could not reach and why, beside the closest path you did drive.

## 5. Clean up

Stop every server you started; delete outputs the drive wrote into its scratch directory.
"""


def entry_table(entries: list[Entry]) -> str:
    rows = [TABLE_BEGIN, "", "| Entry | Kind | Launch | URL |", "|---|---|---|---|"]
    rows += [f"| [{e.id}](references/features/{e.id}.md) | {e.kind} | `{e.launch}` | {e.url or '-'} |" for e in entries]
    return "\n".join([*rows, "", TABLE_END])


def skill_md(name: str, entries: list[Entry]) -> str:
    kinds = ", ".join(sorted({e.kind for e in entries})) or "no entry points found"
    description = (
        f"Drive {name}'s real entry points ({kinds}) and prove a change on the production user path - doctor "
        "first, then success, error, empty and persistence paths, side effects checked, unreachable paths named. "
        f"Use before reporting a change to {name} as live-verified, and for a regression sweep."
    )
    return SKILL_TEMPLATE.format(name=name, description=description, entry_table=entry_table(entries))


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def scaffold(root: Path, name: str, force: bool, dest: Path | None = None) -> int:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        print(f"scaffold: --name must be lowercase letters, digits and dashes, got {name!r}", file=sys.stderr)
        return 2
    skill_dir = dest or root / ".claude" / "skills" / f"verify-{name}"
    if skill_dir.exists() and not force:
        print(f"scaffold: {skill_dir} exists; use `verify.py refresh` to update it, or --force", file=sys.stderr)
        return 2
    entries = scan(root)
    old_manifest = load_manifest(skill_dir) if (skill_dir / MANIFEST).is_file() else None
    old_entries = {
        e["id"]: e
        for e in (old_manifest or {}).get("entries", [])
        if isinstance(e, dict) and isinstance(e.get("id"), str)
    }
    write_text(skill_dir / "SKILL.md", skill_md(name, entries))
    write_text(skill_dir / FEATURES / "README.md", readme(entries))
    kept: list[str] = []
    for entry in entries:
        feature = skill_dir / FEATURES / f"{entry.id}.md"
        if feature.is_file():  # --force rebuilds the map, never the prose someone wrote in a feature file
            text = feature.read_text(encoding="utf-8")
            updated = _replace_block(text, DETECTED_BEGIN, DETECTED_END, detected_block(entry))
            if updated is not None:
                todos = drift_todos(old_entries.get(entry.id, {}), entry)
                if todos:
                    at = updated.index(DETECTED_END) + len(DETECTED_END)
                    updated = updated[:at] + "\n\n" + "\n".join(todos) + updated[at:]
                write_text(feature, updated)
            kept.append(feature.name if updated is not None else f"{feature.name} (markers broken, left as is)")
            continue
        write_text(feature, feature_file(entry))
    write_text(skill_dir / MANIFEST, json.dumps(manifest_for(root, name, entries), indent=2) + "\n")
    target = skill_dir / "verify.py"
    if not (target.is_file() and target.resolve() == Path(__file__).resolve()):  # run as the project's own copy
        shutil.copyfile(Path(__file__).resolve(), target)
    if kept:
        print(f"kept {len(kept)} existing feature file(s), detected blocks refreshed: {', '.join(kept)}")
    print(f"wrote {skill_dir.as_posix()}/ - {len(entries)} entry points:")
    for entry in entries:
        print(f"  {entry.id:<28} {entry.kind:<10} {entry.launch}")
    print("next: drive each entry point and replace every TODO in its feature file, then `verify.py doctor`")
    return 0


# --- doctor and refresh -------------------------------------------------------------------


def find_skill_dir(root: Path, given: str | None) -> Path | None:
    if given:
        return Path(given).resolve()
    here = Path(__file__).resolve().parent
    if (here / MANIFEST).is_file():
        return here
    found = sorted((root / ".claude" / "skills").glob(f"verify-*/{MANIFEST}"))
    return found[0].parent if len(found) == 1 else None


def load_manifest(skill_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((skill_dir / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"cannot read {skill_dir / MANIFEST}: {exc}", file=sys.stderr)
        return None
    if not (isinstance(data, dict) and isinstance(data.get("entries"), list)):
        return None
    if not all(isinstance(e, dict) and isinstance(e.get("id"), str) for e in data["entries"]):
        print(
            f"{skill_dir / MANIFEST}: an entry has no id - rebuild it with `verify.py scaffold --force`",
            file=sys.stderr,
        )
        return None
    return data


def venv_python(root: Path) -> Path | None:
    """The project's own `.venv`, else a shared `<workspace>/<name>env/.venv` beside it - never $VIRTUAL_ENV,
    which may belong to another project."""
    venvs = [root / ".venv", *sorted(root.parent.glob("*env/.venv"))]
    for venv in venvs:
        for candidate in (venv / "Scripts" / "python.exe", venv / "bin" / "python"):
            if candidate.is_file():
                return candidate
    return None


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# Where a dotted module would load from, found without importing anything. importlib.util.find_spec("a.b")
# imports `a` first - that runs the project's own __init__.py, which doctor must never do. Walking the name
# one level at a time over sys.meta_path asks each finder (editable-install finders included) for the spec
# alone. Run with -B, so not even a __pycache__ lands in the project.
PROBE = """import sys
import types
path = None
spec = None
parts = sys.argv[1].split(".")
for i in range(len(parts)):
    name = ".".join(parts[: i + 1])
    spec = None
    for finder in sys.meta_path:
        find = getattr(finder, "find_spec", None)
        if find is None:
            continue
        try:
            spec = find(name, path)
        except Exception:
            spec = None
        if spec is not None:
            break
    if spec is None:
        break
    path = spec.submodule_search_locations
    if path is not None and name not in sys.modules:  # a bare stub: a namespace child reads its parent here
        stub = types.ModuleType(name)
        stub.__path__ = list(path)
        sys.modules[name] = stub
    if path is None and i < len(parts) - 1:
        spec = None
        break
print(spec.origin if spec else "")
"""


def install_check(root: Path, python: Path, entry: dict[str, Any]) -> tuple[str, str] | None:
    """(level, line) for an importable entry module: stale or missing installs fail."""
    module = entry.get("module")
    if not module or entry.get("kind") == "web":
        return None
    source = (root / entry["source"]).resolve()
    if not source.is_file():
        return None  # a console-script target the scan did not find: nothing to compare
    # Probe from where the entry really imports. A console script runs without the root on sys.path, so its
    # probe runs from an empty cwd: with cwd=root a flat-layout package would be found in the tree while the
    # script runs a stale installed copy. Everything else (`python -m`, uvicorn, streamlit) launches from the
    # root, which an uninstalled `uv init` app relies on, so its probe runs there.
    probe = PROBE
    console_script = str(entry.get("detected_by", "")).startswith("pyproject")
    try:
        with tempfile.TemporaryDirectory() as empty:  # an empty cwd: nothing there can shadow the module
            out = subprocess.run(
                [str(python), "-B", "-c", probe, module],
                capture_output=True,
                text=True,
                timeout=60,
                cwd=empty if console_script else root,
                stdin=subprocess.DEVNULL,
                check=False,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        return ("WARN", f"{entry['id']}: could not ask {python} where {module} comes from ({exc})")
    origin = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ""
    if origin in {"None", "namespace", "built-in", "frozen"}:
        return ("WARN", f"{entry['id']}: {module} has no single source file to compare ({origin})")
    if out.returncode != 0 or not origin:
        return ("FAIL", f"{entry['id']}: {module} is not importable from {python} - install the project (uv sync)")
    installed = Path(origin).resolve()
    if installed == source:
        return ("OK", f"{entry['id']}: {module} runs from the source tree")
    if _hash(installed) != _hash(source):
        return (
            "FAIL",
            f"STALE INSTALL {entry['id']}: {module} loads {installed}, which differs from {entry['source']} - "
            "reinstall editable (uv sync / pip install -e .) before driving",
        )
    return ("WARN", f"{entry['id']}: {module} loads a non-editable copy; it goes stale on the next edit")


def doctor(root: Path, skill_dir: Path, check_ports: bool = True) -> int:
    manifest = load_manifest(skill_dir)
    if manifest is None:
        return 2
    results: list[tuple[str, str]] = []
    recorded = {e["id"]: e for e in manifest["entries"]}
    current = {e.id: e for e in scan(root)}
    for eid in sorted(current.keys() - recorded.keys()):
        results.append(
            ("FAIL", f"NEW {eid}: `{current[eid].launch}` has no feature file - /maintain-verification-skill")
        )
    for eid in sorted(recorded.keys() - current.keys()):
        results.append(("FAIL", f"GONE {eid}: no longer found in the code - /maintain-verification-skill"))
    for eid in sorted(recorded.keys() & current.keys()):
        old, new = set(recorded[eid].get("surface", [])), set(current[eid].surface)
        if old != new or recorded[eid].get("launch") != current[eid].launch:
            added, removed = sorted(new - old), sorted(old - new)
            detail = "; ".join(
                part
                for part in (
                    f"added {', '.join(added)}" if added else "",
                    f"removed {', '.join(removed)}" if removed else "",
                    f"launch now `{current[eid].launch}`" if recorded[eid].get("launch") != current[eid].launch else "",
                )
                if part
            )
            results.append(("FAIL", f"DRIFT {eid}: {detail} - /maintain-verification-skill"))
        elif recorded[eid].get("sha256") != _hash(root / recorded[eid]["source"]):
            results.append(("INFO", f"{eid}: {recorded[eid]['source']} changed since the map - re-drive its paths"))
    features = skill_dir / FEATURES
    for eid in sorted(recorded):
        path = features / f"{eid}.md"
        if not path.is_file():
            results.append(("FAIL", f"MISSING {eid}: {path.relative_to(skill_dir).as_posix()} does not exist"))
            continue
        todos = [n for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if TODO.search(line)]
        if todos:
            where = ", ".join(map(str, todos))
            results.append(("FAIL", f"INCOMPLETE {eid}: {len(todos)} TODO line(s) ({where}) - drive it, fill them in"))
    for path in sorted(features.glob("*.md")):
        if path.stem != "README" and path.stem not in recorded:
            results.append(("FAIL", f"ORPHAN {path.name}: no entry point - remove it, or refresh the map"))
    python = venv_python(root)
    if python is None:
        results.append(("WARN", "no project venv (.venv or $VIRTUAL_ENV): install checks skipped"))
    else:
        results.extend(r for e in manifest["entries"] if (r := install_check(root, python, e)) is not None)
    if check_ports:
        for entry in manifest["entries"]:
            port = entry.get("port")
            if port and port_open(port):
                results.append(
                    (
                        "WARN",
                        f"{entry['id']}: port {port} is already taken - unless you started it from this checkout "
                        "after your last edit, it is a stale server: stop it and launch fresh",
                    )
                )
    head = _git_head(root)
    if manifest.get("commit") and head and head != manifest["commit"]:
        results.append(("INFO", f"map written at {manifest['commit'][:10]}, HEAD is {head[:10]}"))
    for level, line in results:
        print(f"{level:<4} {line}")
    failed = sum(1 for level, _ in results if level == "FAIL")
    print(f"doctor: {'FAIL' if failed else 'OK'} - {failed} problem(s), {len(recorded)} entry point(s)")
    return 1 if failed else 0


def _replace_block(text: str, begin: str, end: str, block: str) -> str | None:
    """The text with the block between the markers replaced; None when the markers are not exactly one pair in
    order - writing then could swallow hand-written text, so the caller refuses instead."""
    if text.count(begin) != 1 or text.count(end) != 1:
        return None
    start = text.find(begin)
    stop = text.find(end, start)
    if stop == -1:
        return None
    return text[:start] + block + text[stop + len(end) :]


def drift_todos(old: dict[str, Any], entry: Entry) -> list[str]:
    """One TODO per surface item added or removed and for a changed launch: doctor stays red until each is driven."""
    before = set(old.get("surface", []))
    todos: list[str] = []
    for item in entry.surface:
        if item not in before:
            todos.append(f"- TODO: new since the last map - `{item}`: drive it, then add it to Sub-features and Paths.")
    for item in sorted(before - set(entry.surface)):
        todos.append(f"- TODO: gone since the last map - `{item}`: remove it from Sub-features and Paths.")
    if old.get("launch") and old["launch"] != entry.launch:
        todos.append(f"- TODO: launch is now `{entry.launch}` (was `{old['launch']}`): re-drive and fix Driving it.")
    return todos


def _renames(old_entries: dict[str, dict[str, Any]], entries: list[Entry]) -> dict[str, str]:
    """new id -> old id, for an entry the map knew under another id (a clash qualified it): same source, kind
    and name, and the old id is gone from the scan. A match ambiguous on either side is left alone."""
    current = {e.id for e in entries}
    renamed: dict[str, str] = {}
    for entry in entries:
        if entry.id in old_entries:
            continue
        matches = [
            oid
            for oid, old in old_entries.items()
            if oid not in current
            and old.get("source") == entry.source
            and old.get("kind") == entry.kind
            and old.get("name") == entry.name
        ]
        if len(matches) == 1:
            renamed[entry.id] = matches[0]
    claimed = list(renamed.values())  # an old id two new entries both match is ambiguous on the new side too
    return {new: old for new, old in renamed.items() if claimed.count(old) == 1}


def _ambiguous(old_entries: dict[str, dict[str, Any]], entries: list[Entry]) -> dict[str, list[str]]:
    """old id -> the new ids that all match it, for the vanished ids _renames leaves alone as ambiguous."""
    current = {e.id for e in entries}
    out: dict[str, list[str]] = {}
    for oid, old in old_entries.items():
        if oid in current:
            continue
        news = [
            e.id
            for e in entries
            if e.id not in old_entries
            and (old.get("source"), old.get("kind"), old.get("name")) == (e.source, e.kind, e.name)
        ]
        if len(news) > 1:
            out[oid] = news
    return out


def refresh(root: Path, skill_dir: Path) -> int:
    manifest = load_manifest(skill_dir)
    if manifest is None:
        return 2
    name = str(manifest.get("skill", "verify-project")).removeprefix("verify-")
    entries = scan(root)
    old_entries = {e["id"]: e for e in manifest["entries"]}
    recorded = set(old_entries)
    features = skill_dir / FEATURES
    # Every rewrite is planned first: one file with broken markers stops the whole refresh, nothing half-written.
    writes: list[tuple[Path, str, str]] = []
    broken: list[str] = []
    renamed = _renames(old_entries, entries)
    moves: list[tuple[Path, Path]] = []
    for entry in entries:
        path = features / f"{entry.id}.md"
        previous = old_entries.get(entry.id, {})
        source_path = path
        if not path.is_file() and entry.id in renamed and (features / f"{renamed[entry.id]}.md").is_file():
            # A clash qualified this entry's id: its hand-written prose lives under the old id - move it.
            source_path = features / f"{renamed[entry.id]}.md"
            previous = old_entries[renamed[entry.id]]
            moves.append((source_path, path))
        if not source_path.is_file():
            writes.append((path, feature_file(entry), f"added   {path.name} - drive it and replace its TODO lines"))
            continue
        text = _replace_block(
            source_path.read_text(encoding="utf-8"), DETECTED_BEGIN, DETECTED_END, detected_block(entry)
        )
        if text is None:
            broken.append(source_path.name)
            continue
        todos = drift_todos(previous, entry)
        if todos:
            at = text.index(DETECTED_END) + len(DETECTED_END)
            text = text[:at] + "\n\n" + "\n".join(todos) + text[at:]
        note = f", {len(todos)} TODO for what moved" if todos else ""
        writes.append((path, text, f"updated {path.name} (detected block{note})"))
    for target, begin, end, block in (
        (features / "README.md", INDEX_BEGIN, INDEX_END, index_block(entries)),
        (skill_dir / "SKILL.md", TABLE_BEGIN, TABLE_END, entry_table(entries)),
    ):
        if not target.is_file() and target.name == "README.md":
            writes.append((target, readme(entries), "added   README.md (the index was missing)"))
            continue
        text = _replace_block(target.read_text(encoding="utf-8"), begin, end, block) if target.is_file() else None
        if text is None:
            broken.append(target.name)
        else:
            writes.append((target, text, f"updated {target.name}"))
    if broken:
        for name_ in broken:
            print(
                f"FAIL {name_}: its `<!-- ... begin/end -->` markers are missing, repeated or out of order - restore "
                "exactly one pair around the generated block; nothing was written"
            )
        return 1
    for path, text, line in writes:
        write_text(path, text)
        print(line)
    for was, now in moves:
        was.unlink()
        print(f"renamed {was.name} -> {now.name} (an id clash qualified it; its prose moved with it)")
    ambiguous = _ambiguous(old_entries, entries)
    for oid, news in sorted(ambiguous.items()):
        print(
            f"split   {oid}.md - its entry is now {' and '.join(news)}: "
            "carry its prose into them by hand, then remove it"
        )
    for gone in sorted(recorded - {e.id for e in entries} - {was.stem for was, _ in moves} - set(ambiguous)):
        print(f"gone    {gone}.md - the entry point is no longer in the code: remove the file (git rm)")
    write_text(skill_dir / MANIFEST, json.dumps(manifest_for(root, name, entries), indent=2) + "\n")
    print(f"manifest rewritten: {len(entries)} entry points; run `verify.py doctor` next")
    return 0


# --- command line -------------------------------------------------------------------------------


def default_root() -> Path:
    here = Path(__file__).resolve()
    if len(here.parents) > 3 and here.parent.parent.name == "skills" and here.parents[2].name == ".claude":
        return here.parents[3]
    return Path.cwd()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify.py", description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="backslashreplace")  # widget labels carry emoji
    for cmd in ("scan", "scaffold", "doctor", "refresh"):
        p = sub.add_parser(cmd)
        p.add_argument("root", nargs="?", default=None)
        if cmd == "scan":
            p.add_argument("--json", action="store_true")
        if cmd == "scaffold":
            p.add_argument("--name", required=True)
            p.add_argument("--force", action="store_true")
            p.add_argument("--dest", default=None, help="write the skill here instead of <root>/.claude/skills/")
        if cmd in {"doctor", "refresh"}:
            p.add_argument("--skill", default=None, help="the verify-<name> skill directory")
        if cmd == "doctor":
            p.add_argument("--no-ports", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else default_root()
    if not root.is_dir():
        print(f"{args.cmd}: {root} is not a directory", file=sys.stderr)
        return 2
    if args.cmd == "scan":
        entries = scan(root)
        if args.json:
            print(json.dumps([asdict(e) for e in entries], indent=2))
        else:
            for e in entries:
                print(f"{e.kind:<10} {e.id:<28} {e.source:<36} {e.launch}" + (f"  :{e.port}" if e.port else ""))
                for item in e.surface:
                    print(f"{'':<11}{item}")
                for hint in e.writes:
                    print(f"{'':<11}writes: {hint}")
            print(f"scan: {len(entries)} entry point(s) under {root}")
        return 0
    if args.cmd == "scaffold":
        return scaffold(root, args.name, args.force, Path(args.dest).resolve() if args.dest else None)
    skill_dir = find_skill_dir(root, args.skill)
    if skill_dir is None:
        print(f"{args.cmd}: no single .claude/skills/verify-*/{MANIFEST} under {root}; pass --skill", file=sys.stderr)
        return 2
    if args.cmd == "doctor":
        return doctor(root, skill_dir, check_ports=not args.no_ports)
    return refresh(root, skill_dir)


if __name__ == "__main__":
    sys.exit(main())

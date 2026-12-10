#!/usr/bin/env python3
"""Behavioural tests for scripts/verification-skill.py. Exit 0 = all passed.

Every case builds a small project in a throwaway temp dir and runs the script's functions in-process; nothing
under the real home is read or written (the script never touches ~/.claude, and HOME is not consulted). No
third-party package is needed: the scanner reads source with `ast`, it never imports the project.

Usage: python tests/test-verification-skill.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "verification-skill.py"
spec = importlib.util.spec_from_file_location("verification_skill", SCRIPT)
assert spec and spec.loader
vs = importlib.util.module_from_spec(spec)
sys.modules["verification_skill"] = vs  # dataclasses looks the module up here (AGENTS.md, 2026-09-17)
spec.loader.exec_module(vs)

failures: list[str] = []
os.environ.pop("VIRTUAL_ENV", None)  # the doctor would probe an activated venv instead of the sandbox
TMP = Path(tempfile.mkdtemp(prefix="verification-skill-")).resolve()
REAL_HOME = Path.home().resolve()
if TMP == REAL_HOME or TMP in REAL_HOME.parents:
    sys.exit(f"refusing to run: sandbox {TMP} is or contains the real home {REAL_HOME}")


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + (f" - {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(label)


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def run(fn, *args) -> tuple[int, str]:  # noqa: ANN001 - a test helper over the script's entry points
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = fn(*args)
    return code, out.getvalue()


PYPROJECT = """[project]
name = "pf"
version = "0"
[project.scripts]
pf = "pf.cli:main"
"""
CLI = """import argparse
from pf.store import save

def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers()
    run = sub.add_parser("forecast")
    run.add_argument("--area")
    save()
"""
STORE = """def save(df=None, path="x.parquet"):
    df.to_parquet(path)
    with open("log.txt", "a") as fh:
        fh.write("x")
"""
API = """from fastapi import FastAPI
from pf.routes import router
app = FastAPI()

@app.get("/health")
def health():
    return {}

@app.post("/forecast/{area}")
def run(area: str):
    return {}
"""
ROUTES = """from fastapi import APIRouter
router = APIRouter()

@router.get("/areas")
def areas():
    return []
"""
DASH = """from dash import Dash, Input, Output, dcc, html
app = Dash(__name__)
app.layout = html.Div([dcc.Dropdown(id="area"), dcc.Graph(id="price-graph")])

@app.callback(Output("price-graph", "figure"), Input("area", "value"))
def update(area):
    return {}

if __name__ == "__main__":
    app.run(port=8060)
"""
STREAMLIT = """import streamlit as st
area = st.selectbox("Area", ["NL", "DE"])
st.button("Refresh")
"""
TOOL = """import argparse

def main():
    argparse.ArgumentParser().add_argument("--day")

if __name__ == "__main__":
    main()
"""
FLASK = """from flask import Flask
web = Flask(__name__)

@web.route("/report", methods=["GET", "POST"])
def report():
    return ""
"""


def make_project(name: str) -> Path:
    root = TMP / name
    write(root, "pyproject.toml", PYPROJECT)
    write(root, "src/pf/__init__.py", "")
    write(root, "src/pf/cli.py", CLI)
    write(root, "src/pf/store.py", STORE)
    write(root, "src/pf/api.py", API)
    write(root, "src/pf/routes.py", ROUTES)
    write(root, "src/pf/dashboard.py", DASH)
    write(root, "apps/board.py", STREAMLIT)
    write(root, "scripts/backfill.py", TOOL)
    write(root, "tests/test_cli.py", "def test_x():\n    assert True\n")
    write(root, ".venv/lib/site.py", "from fastapi import FastAPI\nskip = FastAPI()\n")
    write(root, "uv.lock", "")
    return root


def fill_todos(skill: Path) -> None:
    for path in (skill / "references" / "features").glob("*.md"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("TODO", "done"), encoding="utf-8")


# --- scan ------------------------------------------------------------------------------------------

root = make_project("scan")
entries = {e.id: e for e in vs.scan(root)}
check("scan: the console script is a cli entry", "cli-pf" in entries, str(sorted(entries)))
cli = entries.get("cli-pf")
check("scan: console script launched through uv when uv.lock exists", bool(cli) and cli.launch == "uv run pf")
check(
    "scan: argparse subcommand and option read from the console-script module",
    bool(cli) and {"command forecast", "option --area"} <= set(cli.surface),
    str(cli and cli.surface),
)
check(
    "scan: side effects of an imported project module are hinted",
    bool(cli)
    and any(h.startswith("to_parquet @ src/pf/store.py") for h in cli.writes)
    and any("open(..., 'a')" in h for h in cli.writes),
    str(cli and cli.writes),
)
api = entries.get("service-api")
check("scan: FastAPI app is a service on 8000", bool(api) and api.port == 8000 and "uvicorn pf.api:app" in api.launch)
check(
    "scan: routes of the app and of a router module in another file",
    bool(api) and {"route GET /health", "route POST /forecast/{area}", "route GET /areas"} <= set(api.surface),
    str(api and api.surface),
)
dash = entries.get("dashboard")
check("scan: Dash app with __main__ launches as a module on its own port", bool(dash) and dash.port == 8060)
check(
    "scan: Dash callback and component ids",
    bool(dash)
    and "callback update: price-graph.figure <- area.value" in dash.surface
    and "component Dropdown#area" in dash.surface,
    str(dash and dash.surface),
)
board = entries.get("dashboard-board")
check(
    "scan: Streamlit script is a dashboard with its widgets",
    bool(board) and "streamlit run apps/board.py" in board.launch and "widget st.selectbox 'Area'" in board.surface,
    str(board and (board.launch, board.surface)),
)
check(
    "scan: a __main__ argparse script outside a package is a cli run by path",
    "cli-backfill" in entries and entries["cli-backfill"].launch == "uv run python scripts/backfill.py",
)
check(
    "scan: .venv and tests are never read",
    not any(".venv" in e.source or e.source.startswith("tests/") for e in entries.values()),
)

flask_root = TMP / "flask"
write(flask_root, "web.py", FLASK)
flask = vs.scan(flask_root)
check(
    "scan: Flask app with methods= routes",
    len(flask) == 1
    and flask[0].launch == "flask --app web:web run --port 5000"
    and {"route GET /report", "route POST /report"} <= set(flask[0].surface),
    str([(e.launch, e.surface) for e in flask]),
)
write(flask_root, "package.json", json.dumps({"scripts": {"dev": "vite", "build": "vite build"}}))
check("scan: package.json dev script is a web entry", any(e.id == "web-dev" for e in vs.scan(flask_root)))
write(TMP / "broken", "bad.py", "def (:\n")
check("scan: a file that does not parse is skipped, not fatal", vs.scan(TMP / "broken") == [])

# --- scaffold and doctor ---------------------------------------------------------------------------------

root = make_project("doctor")
code, out = run(vs.scaffold, root, "pf", False)
skill = root / ".claude" / "skills" / "verify-pf"
check("scaffold: exit 0", code == 0, out)
features = skill / "references" / "features"
check(
    "scaffold: SKILL.md, index, manifest, verify.py and one feature file per entry",
    all((skill / p).is_file() for p in ("SKILL.md", "manifest.json", "verify.py"))
    and (features / "README.md").is_file()
    and {p.stem for p in features.glob("*.md")} - {"README"} == set(entries),
    str(sorted(p.name for p in features.glob("*.md"))),
)
skill_text = (skill / "SKILL.md").read_text(encoding="utf-8")
check(
    "scaffold: the generated skill names the grades and the doctor",
    all(word in skill_text for word in ("live-verified", "unit-test-verified", "static-only", "blocked", "doctor")),
)
check(
    "scaffold: each feature file asks for success, error, empty, persistence and unreachable paths",
    all(
        f"- {path}:" in (features / "service-api.md").read_text(encoding="utf-8")
        for path in ("success", "error", "empty", "persistence", "unreachable")
    ),
)
code, out = run(vs.scaffold, root, "pf", False)
check("scaffold: refuses to overwrite an existing skill", code == 2, out)
code, out = run(vs.scaffold, root, "Bad Name", True)
check("scaffold: rejects a name that is not a slug", code == 2, out)

code, out = run(vs.doctor, root, skill, False)
check("doctor: unfilled feature files are INCOMPLETE and fail", code == 1 and "INCOMPLETE service-api" in out, out)
fill_todos(skill)
code, out = run(vs.doctor, root, skill, False)
check("doctor: a filled map that matches the code passes", code == 0 and "doctor: OK" in out, out)
check("doctor: no venv is a warning, not a failure", "WARN no project venv" in out, out)

api_path = root / "src/pf/api.py"
api_path.write_text(API + '\n@app.delete("/forecast/{area}")\ndef drop(area: str):\n    return {}\n', "utf-8")
code, out = run(vs.doctor, root, skill, False)
drift = "DRIFT service-api: added route DELETE /forecast/{area}"
check("doctor: a new route is DRIFT", code == 1 and drift in out, out)
code, out = run(vs.refresh, root, skill)
check("refresh: exit 0 and says what moved", code == 0 and "1 TODO for what moved" in out, out)
service_md = (features / "service-api.md").read_text(encoding="utf-8")
check(
    "refresh: the detected block is rewritten and hand-written text kept",
    "`route DELETE /forecast/{area}`" in service_md and "- success: done" in service_md,
)
code, out = run(vs.doctor, root, skill, False)
check("doctor: after refresh the new route stays red until driven", code == 1 and "INCOMPLETE service-api" in out, out)
fill_todos(skill)
code, out = run(vs.doctor, root, skill, False)
check("doctor: green once the new route is filled in", code == 0, out)

(root / "apps/board.py").unlink()
write(root, "src/pf/admin.py", "from flask import Flask\nadmin = Flask(__name__)\n")
code, out = run(vs.doctor, root, skill, False)
check("doctor: a removed entry is GONE", "GONE dashboard-board" in out, out)
check("doctor: an unmapped entry is NEW", "NEW service-admin" in out, out)
code, out = run(vs.refresh, root, skill)
check("refresh: names the gone file and adds a stub for the new one", "gone    dashboard-board.md" in out, out)
check("refresh: new entry gets a stub", (features / "service-admin.md").is_file())
code, out = run(vs.doctor, root, skill, False)
check(
    "doctor: the leftover file is ORPHAN and the stub INCOMPLETE",
    "ORPHAN dashboard-board.md" in out and "INCOMPLETE service-admin" in out,
    out,
)

# --- the stale-install check (the "stale bundle" of a Python project) -------------------------------------

root = TMP / "install"
write(root, "src/pf/__init__.py", "")
write(root, "src/pf/mod.py", "VALUE = 2\n")
site = TMP / "install-site"
write(site, "pf/__init__.py", "")
write(site, "pf/mod.py", "VALUE = 1\n")
entry = {"id": "cli-pf", "kind": "cli", "module": "pf.mod", "source": "src/pf/mod.py"}
old = os.environ.get("PYTHONPATH")
os.environ["PYTHONPATH"] = str(site)
try:
    result = vs.install_check(root, Path(sys.executable), entry)
    stale = bool(result) and result[0] == "FAIL" and "STALE INSTALL" in result[1]
    check("install: a non-editable copy that differs from the source is STALE INSTALL", stale, str(result))
    shutil.copyfile(root / "src/pf/mod.py", site / "pf/mod.py")
    result = vs.install_check(root, Path(sys.executable), entry)
    check("install: an identical non-editable copy is a warning", bool(result) and result[0] == "WARN", str(result))
    os.environ["PYTHONPATH"] = str(root / "src")
    result = vs.install_check(root, Path(sys.executable), entry)
    check("install: running from the source tree is OK", bool(result) and result[0] == "OK", str(result))
    result = vs.install_check(root, Path(sys.executable), {**entry, "module": "pf.missing"})
    check("install: a module the venv cannot import fails", bool(result) and result[0] == "FAIL", str(result))
finally:
    if old is None:
        os.environ.pop("PYTHONPATH", None)
    else:
        os.environ["PYTHONPATH"] = old

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)

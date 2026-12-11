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
import subprocess
import sys
import tempfile
from collections.abc import Callable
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


def run(fn: Callable[..., int], *args: object) -> tuple[int, str]:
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
    sentinel = TMP / "pf-init-ran"
    write(root, "src/pf/__init__.py", f"open({str(sentinel)!r}, 'w').close()\n")
    result = vs.install_check(root, Path(sys.executable), entry)
    check(
        "install: the probe never runs the package's __init__.py or writes __pycache__",
        bool(result) and result[0] == "OK" and not sentinel.exists() and not any(root.rglob("__pycache__")),
        f"{result} sentinel={sentinel.exists()} pycache={[str(c) for c in root.rglob('__pycache__')]}",
    )
    write(root, "src/pf/__init__.py", "")
finally:
    if old is None:
        os.environ.pop("PYTHONPATH", None)
    else:
        os.environ["PYTHONPATH"] = old

MAIN_GUARD = "if __name__ == '__main__':\n    main()\n"

# --- shapes from private forecast repos (a Streamlit orchestrator, a Dash ops app) and the review of PR #52 -

root = TMP / "tabs"
write(root, "src/orch/__init__.py", "")
write(root, "src/orch/app.py", "import streamlit as st\nfrom orch import registry_tab\nst.set_page_config()\n")
write(root, "src/orch/registry_tab.py", "import streamlit as st\n\ndef render():\n    st.button('Promote')\n")
write(root, "src/orch/pill_colors.py", "import streamlit as st\nRED = '#f00'\n")
write(root, "src/orch/views.py", "from orch import pill_colors\n")
write(
    root,
    "src/orch/serve.py",
    "from streamlit.web import cli\n\ndef main():\n    cli.main(args=['run', 'app.py'])\n\n" + MAIN_GUARD,
)
found = {e.id: e for e in vs.scan(root)}
check(
    "real shape: a Streamlit tab another module imports is no dashboard of its own",
    "dashboard-registry-tab" not in found and "dashboard-pill-colors" not in found,
    str(sorted(found)),
)
check(
    "real shape: the tab's widgets belong to the app that imports it",
    "widget st.button 'Promote'" in found.get("dashboard-app", vs.Entry("", "", "", "", "", "")).surface,
    str(found.get("dashboard-app")),
)
serve = found.get("dashboard-serve")
check(
    "real shape: a Streamlit launcher with its own __main__ runs as a module",
    bool(serve) and serve.launch == "python -m orch.serve",
    str(serve and serve.launch),
)

root = TMP / "typer"
write(root, "tool.py", "import typer\napp = typer.Typer()\n\n@app.callback()\ndef main():\n    pass\n")
write(root, "board.py", "from dash import Dash\napp = Dash(__name__)\n")
board = {e.id: e for e in vs.scan(root)}.get("dashboard-board")
check("a Typer @app.callback() is no Dash callback", bool(board) and not board.surface, str(board and board.surface))

root = TMP / "mainpkg"
write(root, "src/mp/__init__.py", "")
write(root, "src/mp/__main__.py", "import argparse\nargparse.ArgumentParser().parse_args()\n")
mp = {e.id: e for e in vs.scan(root)}.get("cli-mp")
check(
    "a package's __main__ CLI launches as -m pkg but probes pkg.__main__",
    bool(mp) and mp.launch == "python -m mp" and mp.module == "mp.__main__",
    str(mp and (mp.launch, mp.module)),
)
old = os.environ.get("PYTHONPATH")
os.environ["PYTHONPATH"] = str(root / "src")
try:
    result = vs.install_check(root, Path(sys.executable), vs.asdict(mp)) if mp else None
    check(
        "install: a __main__ CLI run from the source tree is OK, not STALE",
        bool(result) and result[0] == "OK",
        str(result),
    )
finally:
    if old is None:
        os.environ.pop("PYTHONPATH", None)
    else:
        os.environ["PYTHONPATH"] = old
result = vs.install_check(root, Path(sys.executable), {"id": "x", "kind": "cli", "module": "gone", "source": "gone"})
check("install: a target whose source file is missing is skipped, not failed", result is None, str(result))

# --- review round 2: constructed apps another module imports stay entry points ------------------------------

root = TMP / "dashindex"
write(root, "app.py", "from dash import Dash\napp = Dash(__name__)\n")
write(
    root,
    "index.py",
    "from dash import Input, Output, html\nfrom app import app\n"
    "app.layout = html.Div(id='out')\n\n@app.callback(Output('out', 'children'), Input('out', 'id'))\n"
    "def show(x):\n    return x\n\nif __name__ == '__main__':\n    app.run()\n",
)
board = {e.id: e for e in vs.scan(root)}.get("dashboard-app")
check(
    "a Dash app.py run by index.py is a dashboard launched through index.py",
    bool(board) and board.launch == "python -m index" and "component Div#out" in board.surface,
    str(board and (board.launch, board.surface)),
)

root = TMP / "apimain"
write(root, "api.py", "from fastapi import FastAPI\napi = FastAPI()\n\n@api.get('/health')\ndef health():\n    pass\n")
write(root, "main.py", "import uvicorn\nfrom api import api\n\nif __name__ == '__main__':\n    uvicorn.run(api)\n")
write(root, "board.py", "from dash import Dash\napp = Dash(__name__)\n")
write(
    root,
    "export.py",
    "import subprocess\nfrom board import app\n\ndef main():\n    subprocess.run(['git', 'status'])\n"
    "    print(app.layout)\n\n" + MAIN_GUARD,
)
found = {e.id: e for e in vs.scan(root)}
svc = found.get("service-api")
exported = found.get("dashboard-board")
write(root, "ui.py", "import gradio as gr\ndemo = gr.Blocks()\n")
write(root, "run_ui.py", "from ui import demo\n\ndef main():\n    demo.launch()\n\n" + MAIN_GUARD)
gradio = {e.id: e for e in vs.scan(root)}.get("dashboard-ui")
check(
    "a split-file Gradio app launches through the file that calls demo.launch()",
    bool(gradio) and gradio.launch == "python -m run_ui",
    str(gradio and gradio.launch),
)
check(
    "a script that only borrows a Dash app (and shells out) is not its launcher",
    bool(exported) and exported.launch == "python -m board",
    str(exported and exported.launch),
)
check(
    "a FastAPI app main.py imports is still a service with its routes",
    bool(svc) and "route GET /health" in svc.surface,
    str(svc and svc.surface),
)

root = TMP / "stguard"
write(root, "board.py", "import streamlit as st\n\ndef main():\n    st.button('Go')\n\n" + MAIN_GUARD)
st_board = {e.id: e for e in vs.scan(root)}.get("dashboard-board")
write(root, "report.py", "import streamlit as st\n\ndef main():\n    st.title('Report')\n\n" + MAIN_GUARD)
report = {e.id: e for e in vs.scan(root)}.get("dashboard-report")
check(
    "a display-only Streamlit app with a main guard runs under streamlit run",
    bool(report) and report.launch.startswith("streamlit run report.py"),
    str(report and report.launch),
)
check(
    "a Streamlit app with a main guard around its widgets runs under streamlit run",
    bool(st_board) and st_board.launch.startswith("streamlit run board.py"),
    str(st_board and st_board.launch),
)

root = TMP / "flatapp"
write(root, "flatpkg/__init__.py", "")
write(root, "flatpkg/main.py", "from fastapi import FastAPI\napp = FastAPI()\n")
flat = {e.id: e for e in vs.scan(root)}.get("service-main")
old = os.environ.pop("PYTHONPATH", None)
try:
    result = vs.install_check(root, Path(sys.executable), vs.asdict(flat)) if flat else None
    check(
        "install: an uninstalled `uv init` app launched from its root is OK, not 'not importable'",
        bool(result) and result[0] == "OK",
        str(result),
    )
finally:
    if old is not None:
        os.environ["PYTHONPATH"] = old

root = make_project("readme-gone")
run(vs.scaffold, root, "pf", False)
skill = root / ".claude/skills/verify-pf"
(skill / "references/features/README.md").unlink()
rc, out = run(vs.refresh, root, skill)
check(
    "refresh regenerates a deleted features index instead of stopping",
    rc == 0 and (skill / "references/features/README.md").is_file(),
    out,
)

root = make_project("markers")
dest = TMP / "elsewhere" / "verify-pf"
code, out = run(vs.scaffold, root, "pf", False, dest)
check(
    "scaffold --dest writes outside the project",
    code == 0 and (dest / "manifest.json").is_file() and not (root / ".claude").exists(),
    out,
)
fill_todos(dest)
service_md = dest / "references" / "features" / "service-api.md"
text = service_md.read_text(encoding="utf-8")
service_md.write_text(text.replace(vs.DETECTED_END, ""), encoding="utf-8")
before = {p.name: p.read_text(encoding="utf-8") for p in (dest / "references" / "features").glob("*.md")}
code, out = run(vs.refresh, root, dest)
after = {p.name: p.read_text(encoding="utf-8") for p in (dest / "references" / "features").glob("*.md")}
check(
    "refresh: a lost end marker stops the refresh and writes nothing",
    code == 1 and before == after and "FAIL service-api.md" in out,
    out,
)
service_md.write_text(text, encoding="utf-8")
(root / "src/pf/api.py").write_text(API.replace('"/health"', '"/healthz"'), "utf-8")
code, out = run(vs.refresh, root, dest)
check("refresh: with the markers back it runs", code == 0, out)
code, out = run(vs.doctor, root, dest, False)
check("doctor: the renamed route is a TODO until driven", code == 1 and "INCOMPLETE service-api" in out, out)
(root / "src/pf/cli.py").write_text(CLI, "utf-8")
write(root, "pyproject.toml", PYPROJECT.replace('pf = "pf.cli:main"', 'pfx = "pf.cli:main"'))
code, out = run(vs.refresh, root, dest)
check(
    "refresh: the SKILL.md launch table follows a renamed console script",
    "`uv run pfx`" in (dest / "SKILL.md").read_text(encoding="utf-8"),
    out,
)

root = TMP / "port"
write(
    root,
    "web.py",
    "import argparse\nimport uvicorn\nfrom fastapi import FastAPI\nDEFAULT_PORT = 8503\napp = FastAPI()\n\n"
    "def main():\n    p = argparse.ArgumentParser()\n    p.add_argument('--port', type=int, default=DEFAULT_PORT)\n"
    "    a = p.parse_args()\n    uvicorn.run(app, port=a.port)\n\nif __name__ == '__main__':\n    main()\n",
)
web = vs.scan(root)
check(
    "real shape: a port from a module constant via --port's default (a P&L app serves on 8503)",
    len(web) == 1 and web[0].port == 8503,
    str([(e.id, e.port) for e in web]),
)

home_root = Path.home()
try:
    vs.scan(home_root)
    refused = False
except SystemExit:
    refused = True
check("scan refuses the home directory as a project root (it would write a global skill)", refused)

# --- review round 3: clash ids from paths, scaffold --force from the project's own copy -------------------

SVC = "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/health')\ndef health():\n    pass\n"
root = TMP / "clash"
write(root, "services/ops/main.py", SVC)
write(root, "services/pay/main.py", SVC)
before = sorted(e.id for e in vs.scan(root))
write(root, "services/abc/main.py", SVC)  # sorts before both
after = sorted(e.id for e in vs.scan(root))
check(
    "ids: a clash is qualified by path, so a new file that sorts earlier renames nothing",
    set(before) <= set(after) and len(set(after)) == 3 and not any(i[-2:] in {"-2", "-3"} for i in after),
    f"{before} -> {after}",
)

root = make_project("selfcopy")
code, out = run(vs.scaffold, root, "selfcopy", False)
skill = root / ".claude/skills/verify-selfcopy"
feature = sorted((skill / vs.FEATURES).glob("cli-*.md"))[0]
feature.write_text("hand-filled\n", encoding="utf-8")
proc = subprocess.run(
    [sys.executable, str(skill / "verify.py"), "scaffold", str(root), "--name", "selfcopy", "--force"],
    capture_output=True,
    text=True,
    check=False,
)
check(
    "scaffold --force run as the project's own verify.py: no SameFileError, feature files kept",
    proc.returncode == 0 and feature.read_text(encoding="utf-8") == "hand-filled\n" and "kept" in proc.stdout,
    proc.stdout + proc.stderr,
)

root = TMP / "oneclash"
write(root, "services/ops/main.py", SVC)
code, out = run(vs.scaffold, root, "oc", False)
skill = root / ".claude/skills/verify-oc"
only = skill / vs.FEATURES / "service-main.md"
only.write_text(only.read_text(encoding="utf-8").replace("TODO", "DRIVEN-BY-HAND", 1), encoding="utf-8")
write(root, "services/pay/main.py", SVC)
code, out = run(vs.refresh, root, skill)
moved = skill / vs.FEATURES / "service-main-services-ops.md"
check(
    "refresh: the entry a new clash renamed keeps its prose under the new id, and is not called gone",
    moved.is_file()
    and "DRIVEN-BY-HAND" in moved.read_text(encoding="utf-8")
    and not only.exists()
    and "gone    service-main.md" not in out
    and "renamed service-main.md -> service-main-services-ops.md" in out,
    out,
)

root = TMP / "nspkg"
sentinel = TMP / "ns-init-ran"
write(root, "src/nsx/inner/__init__.py", f"open({str(sentinel)!r}, 'w').close()\n")
write(root, "src/nsx/inner/mod.py", "V = 1\n")
write(root, "src/nsa/nsb/mod.py", "V = 1\n")  # a namespace inside a namespace: no __init__.py at either level
old = os.environ.get("PYTHONPATH")
os.environ["PYTHONPATH"] = str(root / "src")
try:
    result = vs.install_check(
        root,
        Path(sys.executable),
        {"id": "x", "kind": "cli", "module": "nsx.inner.mod", "source": "src/nsx/inner/mod.py"},
    )
    check(
        "install: a module under a namespace package is found, still without running any __init__.py",
        bool(result) and result[0] == "OK" and not sentinel.exists(),
        f"{result} sentinel={sentinel.exists()}",
    )
    result = vs.install_check(
        root, Path(sys.executable), {"id": "y", "kind": "cli", "module": "nsa.nsb.mod", "source": "src/nsa/nsb/mod.py"}
    )
    check(
        "install: a module in a namespace inside a namespace is found", bool(result) and result[0] == "OK", str(result)
    )
finally:
    if old is None:
        os.environ.pop("PYTHONPATH", None)
    else:
        os.environ["PYTHONPATH"] = old

root = TMP / "forcekeep"
write(root, "services/ops/main.py", SVC)
code, out = run(vs.scaffold, root, "fk", False)
skill = root / ".claude/skills/verify-fk"
feat = skill / vs.FEATURES / "service-main.md"
feat.write_text(feat.read_text(encoding="utf-8").replace("TODO", "DRIVEN-BY-HAND", 1), encoding="utf-8")
write(root, "services/ops/main.py", SVC + "\n@app.get('/ready')\ndef ready():\n    pass\n")
code, out = run(vs.scaffold, root, "fk", True)
text = feat.read_text(encoding="utf-8")
check(
    "scaffold --force with intact markers: prose kept, detected block refreshed, drift TODO for the new route",
    "DRIVEN-BY-HAND" in text and any("/ready" in ln and "new since the last map" in ln for ln in text.splitlines()),
    text[:600],
)
(skill / vs.MANIFEST).write_text('{"entries": [{"no-id": 1}]}', encoding="utf-8")
code, out = run(vs.scaffold, root, "fk", True)
check("scaffold --force over a damaged manifest still rebuilds the map", code == 0, out)

twins = [
    vs.Entry(id=i, kind="service", name="app", source="svc/main.py", launch="x", detected_by="t")
    for i in ("service-main-svc", "service-main-svc-2")
]
old_map = {"service-main": {"source": "svc/main.py", "kind": "service", "name": "app"}}
check("refresh: an old id two new entries both match is left alone", vs._renames(old_map, twins) == {}, "")
check(
    "refresh: ... and is reported as split between them, not as gone",
    vs._ambiguous(old_map, twins) == {"service-main": ["service-main-svc", "service-main-svc-2"]},
    str(vs._ambiguous(old_map, twins)),
)
(skill / vs.MANIFEST).write_text('{"entries": [{"no-id": 1}]}', encoding="utf-8")
code, out = run(vs.doctor, root, skill, False)
check("doctor over a manifest entry without an id: a clean refusal, no KeyError", code == 2, out)
code, out = run(vs.refresh, root, skill)
check("refresh over a manifest entry without an id: a clean refusal, no KeyError", code == 2, out)

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)

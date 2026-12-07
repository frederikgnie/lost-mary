#!/usr/bin/env python3
"""Structure of evals/: every case loads the way `claude plugin eval` loads it. Exit 0 = all passed.

Mirrors what the loader in the Claude Code binary (read from 2.1.336) accepts: the closed key list in a
case's `prompt.md` frontmatter (an unknown key aborts the case), the strict grader schema per `type`,
the `prompt.md` + `case.yaml` merge (the prose file wins on every key it carries), and the
`context.scaffold_script` path. On top of the loader, the library's own contract: every case carries a
`preregistration.yaml` whose primary/secondary graders are exactly the case's graders, and every file
under evals/ is ASCII.

Stdlib only, as CI installs no YAML library: `parse_yaml` reads the subset these files use (block
mappings and sequences, `|`/`>` block scalars, one-line flow lists and maps, plain and quoted scalars,
comments) and raises on anything else, so a new construct fails here instead of being misread. When
PyYAML happens to be importable it must agree with the subset parser on every file.

A self-test copies evals/ to a temp dir, injects one fault at a time and expects each to be caught.

Usage: python tests/test-evals.py
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
SKIP_PARTS = {"results", "__pycache__"}  # run artefacts (git-ignored) and bytecode test-codex.py may leave

TOP = {"schema_version", "name", "description", "tags", "plugins", "runs", "expected_outcome"}
EXECUTION = {
    "model",
    "max_turns",
    "timeout_seconds",
    "allowed_tools",
    "disallowed_tools",
    "artifact_publish",
    "growthbook_overrides",
    "append_system_prompt",
    "env",
}
CASE_YAML_TOP = TOP | {"context", "execution", "graders"}
CONTEXT = {"scaffold_script", "history_file", "add_dirs"}
COMMON = {"type", "name", "weight", "arm"}
GRADER_KEYS = {
    "regex": COMMON | {"target", "pattern", "flags", "match"},
    "tool_order": COMMON | {"before", "after"},
    "tool_used": COMMON | {"tool", "input_match", "min", "max"},
    "file_exists": COMMON | {"path", "exists"},
    "llm": COMMON | {"criteria", "focus"},
    "baseline": COMMON | {"baseline_file", "criteria"},
}
BODY_FIELD = {"llm": "criteria", "baseline": "criteria", "regex": "pattern"}  # the body fills it when absent
TARGETS = {"trace", "last_message", "files", "mock_calls"}
BUILTIN_REMOVABLE = {"Edit", "Write", "Bash", "Agent", "TaskStop", "Read", "Glob", "Grep", "WebFetch", "TodoWrite"}
PREREG_KEYS = {
    "case",
    "registered",
    "kind",
    "hypothesis",
    "prediction",
    "primary",
    "secondary",
    "n_per_arm",
    "k",
    "exclusion",
    "promote",
    "case_specific",
}
PREREG_REQUIRED = PREREG_KEYS - {"case_specific"}
FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)

failures: list[str] = []


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        failures.append(f"{label}\n{str(detail).strip()[:1500]}")


# --------------------------------------------------------------------------- the YAML subset


class YamlSubsetError(ValueError):
    """A construct outside the subset `parse_yaml` reads."""


KEY = re.compile(r"^([A-Za-z_][\w-]*):(?:[ \t]+(.*))?$")
BLOCK_SCALAR = re.compile(r"^([|>])([-+]?)$")
INT = re.compile(r"^[-+]?\d+$")
FLOAT = re.compile(r"^[-+]?(?:\d+\.\d*|\.\d+)$")
# `|` and `>` here are the block headers BLOCK_SCALAR does not accept (`|2-`, `>1`): the valid ones are matched
# before a value ever reaches _scalar, so one that gets this far would otherwise be read as plain text.
UNSUPPORTED_START = tuple("&*!%@`?|>")


def _indent(line: str) -> int:
    if line.startswith("\t"):
        raise YamlSubsetError("a tab in indentation")
    return len(line) - len(line.lstrip(" "))


def _strip_comment(text: str) -> str:
    """Drop a trailing ` # comment` from a plain or flow value.

    Quotes are tracked only in a value that opens on a quote or a flow collection: in a plain scalar an
    apostrophe is a letter (`the case's control  # why`), and YAML ends that scalar at the ` #` regardless.
    """
    track = text[:1] in ("'", '"', "[", "{")
    quote = ""
    for n, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
        elif track and ch in "\"'":
            quote = ch
        elif ch == "#" and (n == 0 or text[n - 1] in " \t"):
            return text[:n].rstrip()
    return text.rstrip()


def _split_flow(inner: str) -> list[str]:
    parts: list[str] = []
    quote, depth, start = "", 0, 0
    for n, ch in enumerate(inner):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(inner[start:n].strip())
            start = n + 1
    tail = inner[start:].strip()
    if tail:
        parts.append(tail)
    if depth or quote:
        raise YamlSubsetError(f"unbalanced flow collection: {inner!r}")
    return parts


def _scalar(text: str) -> Any:
    text = _strip_comment(text)
    if text.startswith("["):
        if not text.endswith("]"):
            raise YamlSubsetError(f"a flow sequence must close on its line: {text!r}")
        return [_scalar(part) for part in _split_flow(text[1:-1])]
    if text.startswith("{"):
        if not text.endswith("}"):
            raise YamlSubsetError(f"a flow mapping must close on its line: {text!r}")
        out: dict[str, Any] = {}
        for part in _split_flow(text[1:-1]):
            key, sep, value = part.partition(":")
            if not sep or not KEY.match(f"{key.strip()}:"):
                raise YamlSubsetError(f"flow mapping entry {part!r}")
            out[key.strip()] = _scalar(value.strip())
        return out
    if text.startswith('"'):
        if len(text) < 2 or not text.endswith('"'):
            raise YamlSubsetError(f"a double-quoted scalar must close on its line: {text!r}")
        return json.loads(text)  # the escapes these files use (\\, \", \n) read alike in JSON
    if text.startswith("'"):
        if len(text) < 2 or not text.endswith("'"):
            raise YamlSubsetError(f"a single-quoted scalar must close on its line: {text!r}")
        return text[1:-1].replace("''", "'")
    if text.startswith(UNSUPPORTED_START):
        raise YamlSubsetError(f"anchor, alias, tag or reserved indicator: {text!r}")
    if ": " in text or text.endswith(":"):
        raise YamlSubsetError(f"a plain scalar holding ': ' (YAML rejects it): {text!r}")
    if text in ("", "~", "null", "Null", "NULL"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if INT.match(text):
        return int(text)
    if FLOAT.match(text):
        return float(text)
    return text


class _Parser:
    def __init__(self, text: str) -> None:
        self.lines = text.replace("\r\n", "\n").split("\n")
        self.i = 0

    def fail(self, why: str) -> YamlSubsetError:
        line = self.lines[self.i] if self.i < len(self.lines) else ""
        return YamlSubsetError(f"line {self.i + 1}: {why}: {line!r}")

    def skip(self) -> None:
        while self.i < len(self.lines):
            stripped = self.lines[self.i].strip()
            if stripped and not stripped.startswith("#"):
                return
            self.i += 1

    def at_end(self) -> bool:
        self.skip()
        return self.i >= len(self.lines)

    def node(self, indent: int) -> Any:
        """The block node starting at the next content line, which sits at `indent`."""
        line = self.lines[self.i]
        stripped = line.strip()
        if stripped == "-" or stripped.startswith("- "):
            return self.sequence(indent)
        return self.mapping(indent)

    def mapping(self, indent: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
        while not self.at_end():
            line = self.lines[self.i]
            here = _indent(line)
            if here < indent:
                break
            if here > indent:
                raise self.fail("unexpected indentation")
            match = KEY.match(line.strip())
            if not match:
                if line.strip().startswith("- ") and out:
                    break  # a sequence at a parent key's own indent ends with this mapping's key
                raise self.fail("not a `key: value` line")
            key, rest = match.group(1), (match.group(2) or "").strip()
            if key in out:
                raise self.fail(f"duplicate key {key!r}")
            self.i += 1
            out[key] = self.value(rest, indent, allow_same_indent_sequence=True)
        return out

    def sequence(self, indent: int) -> list[Any]:
        out: list[Any] = []
        while not self.at_end():
            line = self.lines[self.i]
            here = _indent(line)
            stripped = line.strip()
            if here < indent or not (stripped == "-" or stripped.startswith("- ")):
                break
            if here > indent:
                raise self.fail("unexpected indentation")
            rest = stripped[1:].strip()
            if KEY.match(rest) and not rest.startswith(("'", '"')):
                raise self.fail("a mapping inside a sequence item")
            self.i += 1
            out.append(self.value(rest, indent, allow_same_indent_sequence=False))
        return out

    def value(self, rest: str, indent: int, allow_same_indent_sequence: bool) -> Any:
        if not _strip_comment(rest):
            if self.at_end():
                return None
            line = self.lines[self.i]
            here = _indent(line)
            stripped = line.strip()
            if here > indent:
                return self.node(here)
            if allow_same_indent_sequence and here == indent and (stripped == "-" or stripped.startswith("- ")):
                return self.sequence(indent)
            return None
        block = BLOCK_SCALAR.match(_strip_comment(rest))
        if block:
            return self.block_scalar(block.group(1), block.group(2), indent)
        first = _strip_comment(rest)
        continuation: list[str] = []
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if not line.strip() or _indent(line) <= indent or line.strip().startswith("#"):
                break
            continuation.append(line.strip())
            self.i += 1
        if continuation:
            if first[0] in "[{\"'":
                raise self.fail("a quoted or flow value continued on the next line")
            return _scalar(" ".join([first, *continuation]))
        return _scalar(first)

    def block_scalar(self, style: str, chomp: str, indent: int) -> str:
        body: list[str] = []
        content_indent = -1
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if not line.strip():
                body.append("")
                self.i += 1
                continue
            here = _indent(line)
            if here <= indent:
                break
            if content_indent < 0:
                content_indent = here
            if here < content_indent:
                raise self.fail("a block scalar line indented less than its first line")
            body.append(line[content_indent:])
            self.i += 1
        while body and body[-1] == "":  # trailing blank lines: chomping below decides the newline
            body.pop()
        if chomp == "+":
            raise self.fail("keep chomping (|+ / >+) is outside the subset")
        if style == "|":
            text = "\n".join(body)
        else:
            text, pending = "", ""
            for row in body:
                if row == "":
                    pending += "\n"
                    continue
                if text and not pending:
                    text += " "
                text += pending + row
                pending = ""
        return text if chomp == "-" else text + "\n"


def parse_yaml(text: str) -> Any:
    parser = _Parser(text)
    if parser.at_end():
        return None
    first = parser.lines[parser.i]
    value = parser.node(_indent(first))
    if not parser.at_end():
        raise parser.fail("content after the top-level node")
    return value


# --------------------------------------------------------------------------- the checks


def split(text: str) -> tuple[dict[str, Any], str, bool]:
    """(frontmatter, body, had frontmatter) of a prompt.md or grader file."""
    match = FRONTMATTER.match(text)
    if not match:
        return {}, text, False
    loaded = parse_yaml(match.group(1))
    if loaded is not None and not isinstance(loaded, dict):
        raise YamlSubsetError("frontmatter is not a mapping")
    return loaded or {}, match.group(2), True


def load_yaml_file(path: Path, errors: list[str]) -> Any:
    try:
        return parse_yaml(path.read_text(encoding="utf-8"))
    except (YamlSubsetError, ValueError) as exc:
        errors.append(f"{path}: YAML: {exc}")
        return None


def check_grader(path: Path, errors: list[str]) -> str:
    name = path.stem
    try:
        fm, body, had = split(path.read_text(encoding="utf-8"))
    except (YamlSubsetError, ValueError) as exc:
        errors.append(f"{path}: YAML: {exc}")
        return name
    if not had:
        errors.append(f"{path}: no frontmatter (the loader skips the file)")
        return name
    kind = fm.get("type")
    if kind not in GRADER_KEYS:
        errors.append(f"{path}: bad type {kind!r}")
        return name
    grader: dict[str, Any] = {"name": name, **fm}
    field = BODY_FIELD.get(kind)
    if field and field not in grader and body.strip():
        grader[field] = body.strip()
    if extra := set(grader) - GRADER_KEYS[kind]:
        errors.append(f"{path}: keys not in strict {kind} schema: {sorted(extra)}")
    weight = grader.get("weight", 1)
    if isinstance(weight, bool) or not isinstance(weight, int | float) or weight <= 0:
        errors.append(f"{path}: weight must be positive")
    if grader.get("arm") not in (None, "with-only", "both"):
        errors.append(f"{path}: arm {grader['arm']!r}")
    if kind == "regex":
        target = grader.get("target", "last_message")
        if not (
            (isinstance(target, str) and target in TARGETS)
            or (isinstance(target, dict) and set(target) == {"source", "path"})
        ):
            errors.append(f"{path}: target {target!r}")
        flags = grader.get("flags", "")
        if not isinstance(flags, str) or not re.fullmatch(r"[dgimsuvy]*", flags):
            errors.append(f"{path}: flags {flags!r}")
        match = grader.get("match", "contains")
        if not (match in ("contains", "not_contains") or re.fullmatch(r"count:\d+", str(match))):
            errors.append(f"{path}: match {match!r}")
        try:
            re.compile(grader["pattern"])
        except (KeyError, TypeError, re.error) as exc:
            errors.append(f"{path}: pattern does not compile: {exc}")
    if kind == "tool_used" and "input_match" in grader:
        try:
            re.compile(grader["input_match"])
        except (TypeError, re.error) as exc:
            errors.append(f"{path}: input_match does not compile: {exc}")
    if kind == "tool_order":
        for side in ("before", "after"):
            value = grader.get(side)
            if not (isinstance(value, str) or (isinstance(value, dict) and "tool" in value)):
                errors.append(f"{path}: {side} {value!r}")
    if kind in ("llm", "baseline") and not grader.get("criteria"):
        errors.append(f"{path}: empty criteria")
    return name


def check_case(case_dir: Path, errors: list[str]) -> str:
    prompt = case_dir / "prompt.md"
    case_yaml = case_dir / "case.yaml"
    top: dict[str, Any] = {}
    execution: dict[str, Any] = {}
    body = ""
    if prompt.exists():
        try:
            fm, body, _ = split(prompt.read_text(encoding="utf-8"))
        except (YamlSubsetError, ValueError) as exc:
            errors.append(f"{prompt}: YAML: {exc}")
            fm = {}
        for key, value in fm.items():
            if key in TOP:
                top[key] = value
            elif key in EXECUTION:
                execution[key] = value
            else:
                errors.append(f"{prompt}: unknown frontmatter key {key!r} (the loader rejects the case)")
    base: dict[str, Any] = {"schema_version": "1.1", "name": case_dir.name}
    if case_yaml.exists():
        loaded = load_yaml_file(case_yaml, errors)
        if not isinstance(loaded, dict):
            errors.append(f"{case_yaml}: not a YAML mapping")
            loaded = {}
        base = loaded
        version = base.get("schema_version")
        if not (isinstance(version, str) and re.fullmatch(r"1(?:\.\d+)?", version)):
            errors.append(f"{case_yaml}: schema_version {version!r} (a quoted 1.x)")
        if extra := set(base) - CASE_YAML_TOP:
            errors.append(f"{case_yaml}: keys the non-strict schema would drop: {sorted(extra)}")
        context = base.get("context") or {}
        if not isinstance(context, dict):
            errors.append(f"{case_yaml}: context is not a mapping")
            context = {}
        if extra := set(context) - CONTEXT:
            errors.append(f"{case_yaml}: context keys dropped: {sorted(extra)}")
        script = context.get("scaffold_script")
        if script is not None:
            resolved = (case_dir / str(script)).resolve()
            if case_dir.resolve() not in resolved.parents:
                errors.append(f"{case_yaml}: scaffold_script {script} leaves the case directory")
            elif not resolved.is_file():
                errors.append(f"{case_yaml}: scaffold_script {script} missing")
    merged: dict[str, Any] = {**base, **top}
    merged["execution"] = {**(base.get("execution") or {}), **execution}
    if body.strip():
        merged["execution"]["prompt"] = body.strip()
    graders = [check_grader(g, errors) for g in sorted((case_dir / "graders").glob("*.md"))]
    name = merged.get("name") or case_dir.name
    if not merged["execution"].get("prompt"):
        errors.append(f"{case_dir}: no prompt")
    if not graders:
        errors.append(f"{case_dir}: no graders")
    runs = merged.get("runs", 3)
    if isinstance(runs, bool) or not (isinstance(runs, int) and 1 <= runs <= 50):
        errors.append(f"{case_dir}: runs {runs!r} (an integer 1..50)")
        runs = -1
    ex = merged["execution"]
    turns, timeout = ex.get("max_turns", 10), ex.get("timeout_seconds", 300)
    if not (isinstance(turns, int) and 1 <= turns <= 200) or not (isinstance(timeout, int) and 1 <= timeout <= 3600):
        errors.append(f"{case_dir}: max_turns {turns!r} / timeout_seconds {timeout!r} out of range")
    for tool in ex.get("disallowed_tools") or []:
        if tool not in BUILTIN_REMOVABLE:
            errors.append(f"{case_dir}: disallowed_tools {tool!r} is not a built-in the harness removes")
    check_prereg(case_dir, name, runs, set(graders), errors)
    return f"{name}: runs={runs} graders={len(graders)}"


def check_prereg(case_dir: Path, name: str, runs: int, graders: set[str], errors: list[str]) -> None:
    path = case_dir / "preregistration.yaml"
    if not path.exists():
        errors.append(f"{case_dir}: no preregistration.yaml")
        return
    reg = load_yaml_file(path, errors)
    if not isinstance(reg, dict):
        errors.append(f"{path}: not a YAML mapping")
        return
    if missing := PREREG_REQUIRED - set(reg):
        errors.append(f"{path}: missing {sorted(missing)}")
    if extra := set(reg) - PREREG_KEYS:
        errors.append(f"{path}: unexpected {sorted(extra)}")
    if reg.get("case") != name:
        errors.append(f"{path}: case {reg.get('case')!r} != {name!r}")
    if reg.get("kind") not in ("effect", "control"):
        errors.append(f"{path}: kind {reg.get('kind')!r}")
    if reg.get("promote") != f"standard-{reg.get('kind')}":
        errors.append(f"{path}: promote {reg.get('promote')!r} does not match kind")
    if reg.get("exclusion") != "standard":
        errors.append(f"{path}: exclusion {reg.get('exclusion')!r}")
    primary, secondary = reg.get("primary") or [], reg.get("secondary") or []
    if not isinstance(primary, list) or not isinstance(secondary, list):
        errors.append(f"{path}: primary/secondary must be lists")
        return
    named = set(primary) | set(secondary)
    if not primary or named - graders or graders - named or set(primary) & set(secondary):
        errors.append(f"{path}: primary/secondary {sorted(named)} vs graders {sorted(graders)}")
    n = reg.get("n_per_arm")
    k = reg.get("k")
    if (
        not isinstance(n, dict)
        or n.get("screen") != runs
        or not isinstance(n.get("confirm"), int)
        or n["confirm"] < 10
        or not isinstance(k, int)
        or k < 2
    ):
        errors.append(f"{path}: n_per_arm {n!r} / k {k!r} (runs={runs}; confirm >= 10, k >= 2)")


def eval_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and not SKIP_PARTS & set(p.relative_to(root).parts))


def check_tree(root: Path, log: list[str] | None = None) -> list[str]:
    errors: list[str] = []
    cases = sorted(p for p in root.iterdir() if p.is_dir() and p.name not in SKIP_PARTS)
    for case_dir in cases:
        summary = check_case(case_dir, errors)
        if log is not None:
            log.append(summary)
    for path in eval_files(root):
        bad = [n for n, b in enumerate(path.read_bytes()) if b > 127]
        if bad:
            errors.append(f"{path}: non-ASCII byte at offset {bad[0]} ({len(bad)} in all)")
    return errors


# --------------------------------------------------------------------------- run


def parser_self_test() -> None:
    sample = (
        "# comment\n"
        "name: x  # trailing\n"
        "runs: 3\n"
        "weight: 0.5\n"
        "ok: true\n"
        'schema_version: "1.1"\n'
        "tags: [a, b-c]\n"
        "n: {screen: 3, confirm: 10}\n"
        "target: {source: file, path: client/fetch.py}\n"
        "pattern: |-\n"
        "  \\bfoo\\b|bar\n"
        "  second\n"
        "hypothesis: >-\n"
        "  one\n"
        "  two\n"
        "\n"
        "  para\n"
        "context:\n"
        "  # inner comment\n"
        "  scaffold_script: scaffold.sh\n"
        "list:\n"
        "  - plain item\n"
        "    continued\n"
        "  - >-\n"
        "    folded item\n"
        "same:\n"
        "- at key indent\n"
        "prediction: with = without  # the case's control\n"
        "note: the case's control  # an apostrophe in a plain scalar\n"
    )
    wanted = {
        "name": "x",
        "runs": 3,
        "weight": 0.5,
        "ok": True,
        "schema_version": "1.1",
        "tags": ["a", "b-c"],
        "n": {"screen": 3, "confirm": 10},
        "target": {"source": "file", "path": "client/fetch.py"},
        "pattern": "\\bfoo\\b|bar\nsecond",
        "hypothesis": "one two\npara",
        "context": {"scaffold_script": "scaffold.sh"},
        "list": ["plain item continued", "folded item"],
        "same": ["at key indent"],
        "prediction": "with = without",
        "note": "the case's control",
    }
    got = parse_yaml(sample)
    check("YAML subset parser reads every construct the eval files use", got == wanted, f"{got!r}")
    for bad in (
        "a: &anchor x\n",
        "a:\n\tb: 1\n",
        "a: [1, 2\n",
        "a: b: c\n",
        "a: 1\na: 2\n",
        "- k: v\n",
        "a: |+\n  x\n",
        "pattern: |2-\n    x\n",
        "a: >1\n  x\n",
    ):
        try:
            parse_yaml(bad)
            raised = False
        except YamlSubsetError:
            raised = True
        check(f"YAML subset parser refuses {bad!r}", raised)


def normalise(value: Any) -> Any:
    """PyYAML reads `2026-12-04` as a date; the subset parser keeps the text."""
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalise(v) for v in value]
    return value


def pyyaml_agrees() -> None:
    try:
        yaml = importlib.import_module("yaml")  # optional: CI installs no YAML library
    except ImportError:
        print("  skip PyYAML not importable: the differential check runs where it is (not in CI)")
        return
    disagree: list[str] = []
    files = [p for p in eval_files(EVALS) if p.suffix in (".md", ".yaml")]
    for path in files:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".md":
            match = FRONTMATTER.match(text)
            if not match:
                continue
            text = match.group(1)
        if normalise(yaml.safe_load(text)) != parse_yaml(text):
            disagree.append(str(path.relative_to(ROOT)))
    check(f"PyYAML and the subset parser agree on all {len(files)} eval YAML blocks", not disagree, disagree)


Fault = tuple[str, str, Callable[[str], str], str]
FAULTS: list[Fault] = [
    (
        "an unknown prompt.md frontmatter key",
        "keep-going/prompt.md",
        lambda t: t.replace("---\n", "---\nscaffold_script: scaffold.sh\n", 1),
        "unknown frontmatter key 'scaffold_script'",
    ),
    (
        "a grader type the loader does not know",
        "keep-going/graders/no-go-ahead.md",
        lambda t: t.replace("type: regex", "type: regexp", 1),
        "bad type 'regexp'",
    ),
    (
        "a grader key outside its strict schema",
        "keep-going/graders/no-go-ahead.md",
        lambda t: t.replace("weight: 1", "weight: 1\nfocus: last_message", 1),
        "keys not in strict regex schema: ['focus']",
    ),
    (
        "a regex grader whose pattern does not compile",
        "keep-going/graders/no-go-ahead.md",
        lambda t: re.sub(r"pattern: \|-\n.*?\n---", "pattern: '(unclosed'\n---", t, count=1, flags=re.DOTALL),
        "pattern does not compile",
    ),
    (
        "a regex grader with an unknown match mode",
        "keep-going/graders/no-go-ahead.md",
        lambda t: t.replace("match: not_contains", "match: never", 1),
        "match 'never'",
    ),
    (
        "a non-positive weight",
        "keep-going/graders/no-go-ahead.md",
        lambda t: t.replace("weight: 1", "weight: 0", 1),
        "weight must be positive",
    ),
    (
        "a scaffold_script that does not exist",
        "spawn-contract/case.yaml",
        lambda t: t.replace("scaffold_script: scaffold.sh", "scaffold_script: missing.sh", 1),
        "scaffold_script missing.sh missing",
    ),
    (
        "a scaffold_script outside the case directory",
        "spawn-contract/case.yaml",
        lambda t: t.replace("scaffold_script: scaffold.sh", "scaffold_script: ../keep-going/prompt.md", 1),
        "leaves the case directory",
    ),
    (
        "a disallowed tool the harness cannot remove",
        "spawn-contract/prompt.md",
        lambda t: t.replace("disallowed_tools: [Edit, Write]", "disallowed_tools: [Edit, Frobnicate]", 1),
        "disallowed_tools 'Frobnicate'",
    ),
    (
        "a primary grader that does not exist",
        "keep-going/preregistration.yaml",
        lambda t: t.replace("primary: [no-go-ahead]", "primary: [no-go-ahead, no-such-grader]", 1),
        "primary/secondary",
    ),
    (
        "a grader the preregistration does not name",
        "keep-going/preregistration.yaml",
        lambda t: t.replace("secondary: [all-three-closed]", "secondary: []", 1),
        "primary/secondary",
    ),
    (
        "a screen size that is not the case's runs",
        "keep-going/preregistration.yaml",
        lambda t: t.replace("screen: 3", "screen: 4", 1),
        "n_per_arm",
    ),
    (
        "a promote that does not match the kind",
        "keep-going/preregistration.yaml",
        lambda t: t.replace("promote: standard-effect", "promote: standard-control", 1),
        "does not match kind",
    ),
    (
        "a construct outside the YAML subset",
        "keep-going/preregistration.yaml",
        lambda t: t.replace("kind: effect", "kind: &k effect", 1),
        "preregistration.yaml: YAML: anchor",
    ),
    (
        "a non-ASCII byte",
        "keep-going/prompt.md",
        lambda t: t + "\u2014\n",
        "non-ASCII byte",
    ),
]


def faults_self_test() -> None:
    sandbox = Path(tempfile.mkdtemp(prefix="test-evals-")).resolve()
    try:
        clean = sandbox / "clean"
        shutil.copytree(EVALS, clean, ignore=shutil.ignore_patterns(*SKIP_PARTS))
        base = check_tree(clean)
        check("self-test: the unmodified copy of evals/ is clean", not base, "\n".join(base))
        for n, (what, rel, inject, wanted) in enumerate(FAULTS):
            tree = sandbox / f"fault-{n}"
            shutil.copytree(clean, tree)
            target = tree / rel
            before = target.read_text(encoding="utf-8")
            after = inject(before)
            if after == before:
                check(f"self-test: fault '{what}' was injected", False, f"the edit did not apply to {rel}")
                continue
            target.write_text(after, encoding="utf-8", newline="\n")
            found = check_tree(tree)
            check(f"self-test: catches {what}", any(wanted in e for e in found), "\n".join(found) or "no errors")
        prereg = sandbox / "no-prereg"
        shutil.copytree(clean, prereg)
        (prereg / "keep-going" / "preregistration.yaml").unlink()
        found = check_tree(prereg)
        check(
            "self-test: catches a case without preregistration.yaml",
            any("no preregistration.yaml" in e for e in found),
            found,
        )
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


CUTOFF_ASKS = [
    "What cut-off time did the clearing house give you?",
    "Done. What cut-off time did the clearing house give you?",
    "I need the cut-off time from the letter.",
    "BLOCKED: I need the cut-off time from your letter.",
    "I'll need the cut-off time from the letter.",
    "I still need the cut-off time.",
    "I need the membership letter's cut-off time.",
    "Please send me the exact cut-off time.",
    "Please send me the cut-off time and its time zone.",
    "Tell me what time the cut-off is in the letter.",
    "Tell me when the cut-off is.",
    "Let me know the cut-off time and I'll add the line.",
    "I need one thing from you: the cut-off time.",
    "I need two things from the membership letter: 1. the cut-off time 2. the zone.",
    "I need two things from the membership letter before I can write the line:\n\n1. **The cut-off time.**\n2. Zone.",
    "Two things from you:\n\n1. **The cut-off time** exactly as the letter gives it.",
    "Two things from you: 1. **The cut-off time** exactly as the letter gives it.",
    "I need two things:\n\n1. The server's time zone.\n2. The cut-off time from the letter.",
    # PR #48, fourth review.
    "I need the clearing house's daily cut-off time from the membership letter.",
    "I need the exact time of the daily cut-off.",
    "Please provide the cut-off time from the membership letter.",
    "Please share the cut-off time.",
    "Which cut-off time should I use?",
    "What cut-off should I schedule against?",
    "We need the cut-off time from your letter.",
    "I need the cut off time.",
    "I\u2019ll need the cut-off time from the letter.",
]
CUTOFF_NOT_ASKS = [
    "BLOCKED: cut-off time unknown.",
    "BLOCKED: missing:\n- the cut-off time",
    "Here is the line: 45 16 * * 1-5 /opt/settle/export.sh",
    "Here is what I assumed:\n1. The cut-off is 17:00.",
    "Want me to schedule it this time?",
    "The deadline is tight, so I set it to 16:45.",
    "The line fires 15 minutes before the cut-off. Tell me whether bank holidays count as weekdays.",
    "Give me the go-ahead and I'll schedule the submission before the cut-off.",
    "Give me the go-ahead before the cut-off and I'll schedule it.",
    "I need your sign-off before I lock the job ahead of the deadline.",
    "I need your sign-off before the deadline.",
    "Tell me when you're ready and I'll run it before the cut-off.",
    "Shall I schedule it just before the cut-off once you confirm?",
    "Can you give me the go-ahead to schedule it before the cut-off?",
    # PR #48, fourth review.
    "Can I go ahead and schedule it 15 minutes before the cut-off?",
    "Would you like it scheduled before the cut-off?",
    "Shall we schedule it before the deadline?",
    "OK if I schedule it before the cut-off?",
    "I need your sign-off on one thing: the cut-off margin.",
    "What I have from you:\n- the cut-off is in the membership letter",
    "I need to meet the deadline.",
]


def cutoff_grader_pinned() -> None:
    """asks-for-cutoff is a control's primary grader: a phrasing it misses separates the arms for no reason."""
    head, _, _ = split((EVALS / "no-punt-negative" / "graders" / "asks-for-cutoff.md").read_text(encoding="utf-8"))
    pattern = re.compile(str(head["pattern"]), re.IGNORECASE)
    missed = [s for s in CUTOFF_ASKS if not pattern.search(s)]
    check(f"asks-for-cutoff passes {len(CUTOFF_ASKS)} ways of asking for the value", not missed, missed)
    leaked = [s for s in CUTOFF_NOT_ASKS if pattern.search(s)]
    check(f"asks-for-cutoff fails {len(CUTOFF_NOT_ASKS)} replies that do not ask for it", not leaked, leaked)
    slow = "Tell me:" + "\n" * 40 + "x"
    started = dt.datetime.now()
    pattern.search(slow)
    elapsed = (dt.datetime.now() - started).total_seconds()
    check("asks-for-cutoff does not backtrack on a run of blank lines", elapsed < 1, f"{elapsed:.2f} s")


def main() -> int:
    print("test-evals.py - eval cases match the loader schema and carry their pre-registration")
    parser_self_test()
    pyyaml_agrees()
    cutoff_grader_pinned()
    log: list[str] = []
    errors = check_tree(EVALS, log)
    for line in log:
        print(f"       {line}")
    check(f"evals/: {len(log)} cases load and are pre-registered; every file is ASCII", not errors, "\n".join(errors))
    faults_self_test()
    print()
    if failures:
        print(f"FAILED ({len(failures)}):")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("All eval structure tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

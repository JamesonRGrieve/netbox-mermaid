#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""One-way quality ratchets for a NetBox plugin (Code Quality and Testing → Gates and ratchets; Python → §12).

Each metric is measured on every gate run and compared with the plugin's tracked `.ratchet-baseline.json`. A metric may
improve and may never regress. The gate never writes the baseline: an improvement, or a metric with no baseline yet,
fails the run at its end with the whole baseline to commit, printed between RATCHET_BASELINE_BEGIN and
RATCHET_BASELINE_END. A regression fails at once, in the tier that measured it. A metric at its best value (0, or 100%)
is locked there. The shape follows the Frappe apps' tools/ratchet.py (reference: frappe-new-home-warranty); the
metrics are the ones a Python-only NetBox plugin has.

    ratchet.py check <phase> <measure dir> <baseline> <verdict file>   judge one phase's metrics, append the verdicts
    ratchet.py final <verdict file> <baseline>                          after the last phase: fail on stale baselines
    ratchet.py scan <root> <package> <out file>                         the source-scan metrics, from tracked files

The measure dir holds each tool's raw output as <name>.out and its exit status as <name>.rc, under the names in
METRICS; this script parses them, so the parsing is unit-tested (tools/test_ratchet.py) and every tool's own exit
status is checked against what it reported. This file is copied byte-identical into every netbox-* plugin; the
reference copy is netbox-host's, and copies are checked by md5.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeIs

Direction = Literal["decrease", "increase"]
Phase = Literal["fast", "slow"]
Number = int | float

# Exit statuses a tool gives when it ran to completion: with nothing found, and with findings. Anything else, or a
# status that disagrees with the count, is the tool failing, so its count measures nothing.
CLEAN = frozenset({0})
FOUND_ONE = frozenset({1})
FOUND_VULTURE = frozenset({3})
FAILURE_OUTPUT_CHARS = 500
PERCENT_PLACES = 2
COMPLETENESS_PLACES = 4

EXIT_REGRESSION = 3
EXIT_STALE = 4
EXIT_TOOL = 5
EXIT_USAGE = 2


class ToolFailed(RuntimeError):
    """A checker did not run to completion, so its count measures nothing."""


@dataclass(frozen=True)
class ToolRun:
    """A tool's raw output and exit status, as the gate saved them: <name>.out and <name>.rc."""

    output: str
    status: int


def read_run(directory: Path, name: str) -> ToolRun:
    output_file = directory / f"{name}.out"
    status_file = directory / f"{name}.rc"
    if not output_file.is_file() or not status_file.is_file():
        raise ToolFailed(f"{name}: no saved output in {directory}")
    status_text = status_file.read_text(encoding="utf-8").strip()
    if not status_text.lstrip("-").isdigit():
        raise ToolFailed(f"{name}: exit status {status_text!r} is not a number")
    return ToolRun(output_file.read_text(encoding="utf-8", errors="replace"), int(status_text))


def counted(tool: str, run: ToolRun, count: int, found: frozenset[int]) -> int:
    """`count` findings, provided the tool's exit status says the same: CLEAN with none, `found` with some."""
    expected = found if count else CLEAN
    if run.status not in expected:
        raise ToolFailed(
            f"{tool}: exit {run.status} with {count} finding(s); output: {run.output[:FAILURE_OUTPUT_CHARS]!r}"
        )
    return count


def is_object(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def is_array(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _json(tool: str, text: str) -> object:
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ToolFailed(f"{tool}: output is not JSON ({error}): {text[:FAILURE_OUTPUT_CHARS]!r}") from error


def _field(tool: str, data: object, *path: str) -> object:
    for key in path:
        if not is_object(data) or key not in data:
            raise ToolFailed(f"{tool}: no {'.'.join(path)} in its output")
        data = data[key]
    return data


def is_test_path(path: str) -> bool:
    parts = Path(path).parts
    return "tests" in parts or Path(path).name.startswith("test_")


def pyright_errors(run: ToolRun, tests: bool) -> int:
    """basedpyright --outputjson errors in test modules (`tests`) or in every other module."""
    diagnostics = _field("basedpyright", _json("basedpyright", run.output), "generalDiagnostics")
    if not is_array(diagnostics):
        raise ToolFailed("basedpyright: generalDiagnostics is not a list")
    errors = [item for item in diagnostics if is_object(item) and item.get("severity") == "error"]
    counted("basedpyright", run, len(errors), FOUND_ONE)
    return sum(1 for item in errors if is_test_path(str(item.get("file", ""))) == tests)


def type_completeness(run: ToolRun) -> float:
    """% of the package's public symbols with a known type (basedpyright --verifytypes --outputjson)."""
    data = _json("verifytypes", run.output)
    score = _field("verifytypes", data, "typeCompleteness", "completenessScore")
    if not isinstance(score, int | float) or isinstance(score, bool):
        raise ToolFailed("verifytypes: completenessScore is not a number")
    if run.status not in CLEAN | FOUND_ONE:
        raise ToolFailed(f"verifytypes: exit {run.status}; output: {run.output[:FAILURE_OUTPUT_CHARS]!r}")
    return round(float(score) * 100, COMPLETENESS_PLACES)


VULTURE_AT = re.compile(r"^(.+?):(\d+): ", re.MULTILINE)


def vulture_findings(run: ToolRun) -> int:
    return counted("vulture", run, len(VULTURE_AT.findall(run.output)), FOUND_VULTURE)


def ruff_findings(run: ToolRun) -> int:
    """`ruff check --output-format json` findings (the formatter is a hard zero-diff gate, not a ratchet)."""
    findings = _json("ruff", run.output)
    if not is_array(findings):
        raise ToolFailed("ruff: output is not a list")
    return counted("ruff", run, len(findings), FOUND_ONE)


RAN = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)


def test_count(run: ToolRun) -> int:
    """Tests Django's runner ran ("Ran N tests in …"). A run that did not finish has no such line."""
    matches = RAN.findall(run.output)
    if len(matches) != 1:
        raise ToolFailed(f"tests: expected one 'Ran N tests' line, found {len(matches)}")
    return int(matches[0])


def coverage_percent(run: ToolRun) -> float:
    """Line-and-branch coverage of the plugin package, from `coverage json -o -`."""
    if run.status not in CLEAN:
        raise ToolFailed(f"coverage: exit {run.status}; output: {run.output[:FAILURE_OUTPUT_CHARS]!r}")
    percent = _field("coverage", _json("coverage", run.output), "totals", "percent_covered")
    if not isinstance(percent, int | float) or isinstance(percent, bool):
        raise ToolFailed("coverage: totals.percent_covered is not a number")
    return round(float(percent), PERCENT_PLACES)


def scanned(directory: Path, key: str) -> int:
    value = _field("scan", _json("scan", (directory / "scan.json").read_text(encoding="utf-8")), key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ToolFailed(f"scan: {key} is not an integer")
    return value


@dataclass(frozen=True)
class Metric:
    name: str
    direction: Direction
    phase: Phase
    measure: Callable[[Path], Number]
    meaning: str


def _run(name: str, parse: Callable[[ToolRun], Number]) -> Callable[[Path], Number]:
    return lambda directory: parse(read_run(directory, name))


def _scan(key: str) -> Callable[[Path], Number]:
    return lambda directory: scanned(directory, key)


METRICS: tuple[Metric, ...] = (
    Metric(
        "python_type_errors",
        "decrease",
        "fast",
        _run("basedpyright", lambda run: pyright_errors(run, tests=False)),
        "basedpyright --strict errors outside the tests",
    ),
    Metric(
        "python_test_type_errors",
        "decrease",
        "fast",
        _run("basedpyright", lambda run: pyright_errors(run, tests=True)),
        "basedpyright --strict errors in test modules",
    ),
    Metric(
        "python_type_completeness",
        "increase",
        "fast",
        _run("verifytypes", type_completeness),
        "% of the package's public symbols with a known type (basedpyright --verifytypes)",
    ),
    Metric("python_dead_code", "decrease", "fast", _run("vulture", vulture_findings), "vulture --min-confidence 80"),
    Metric("ruff_findings", "decrease", "fast", _run("ruff", ruff_findings), "ruff check findings"),
    Metric(
        "suppressions",
        "decrease",
        "fast",
        _scan("suppressions"),
        "type: ignore, pyright: ignore, noqa, pragma: no cover",
    ),
    Metric(
        "todo_unlinked",
        "decrease",
        "fast",
        _scan("todo_unlinked"),
        "TODO/FIXME/XXX with no tracking item after it in parentheses",
    ),
    Metric("dry_todo", "decrease", "fast", _scan("dry_todo"), "TODO(dry) markers"),
    Metric(
        "model_test_gaps",
        "decrease",
        "fast",
        _scan("model_test_gaps"),
        "concrete models whose class name no test module mentions",
    ),
    Metric("css_important", "decrease", "fast", _scan("css_important"), "!important in tracked stylesheets"),
    Metric(
        "css_raw_colours",
        "decrease",
        "fast",
        _scan("css_raw_colours"),
        "colour literals in stylesheets outside a custom-property definition",
    ),
    Metric("test_count", "increase", "slow", _run("tests", test_count), "tests Django's runner ran"),
    Metric(
        "coverage_percent",
        "increase",
        "slow",
        _run("coverage", coverage_percent),
        "line-and-branch coverage of the plugin package",
    ),
)


@dataclass(frozen=True)
class Verdict:
    name: str
    kind: Literal["seed", "unchanged", "improved", "regression"]
    old: Number | None
    current: Number


def judge(metric: Metric, old: Number | None, current: Number) -> Verdict:
    if old is None:
        return Verdict(metric.name, "seed", old, current)
    if current == old:
        return Verdict(metric.name, "unchanged", old, current)
    better = current > old if metric.direction == "increase" else current < old
    return Verdict(metric.name, "improved" if better else "regression", old, current)


def load_baseline(path: Path) -> dict[str, Number]:
    if not path.is_file():
        return {}
    data = _json("baseline", path.read_text(encoding="utf-8"))
    if not is_object(data):
        raise ToolFailed("baseline: not a JSON object")
    baseline: dict[str, Number] = {}
    for key, value in data.items():
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise ToolFailed(f"baseline: {key} is not a number")
        baseline[key] = value
    unknown = sorted(set(baseline) - {metric.name for metric in METRICS})
    if unknown:
        raise ToolFailed(f"baseline: unknown metric(s) {', '.join(unknown)}")
    return baseline


def check(phase: Phase, directory: Path, baseline_path: Path, verdict_path: Path) -> int:
    baseline = load_baseline(baseline_path)
    verdicts: list[Verdict] = []
    for metric in METRICS:
        if metric.phase != phase:
            continue
        verdict = judge(metric, baseline.get(metric.name), metric.measure(directory))
        verdicts.append(verdict)
        print(f"ratchet {verdict.name}: {verdict.current} (baseline {verdict.old}) {verdict.kind}  [{metric.meaning}]")
    with verdict_path.open("a", encoding="utf-8") as stream:
        for verdict in verdicts:
            stream.write(json.dumps({"name": verdict.name, "kind": verdict.kind, "current": verdict.current}) + "\n")
    regressions = [verdict for verdict in verdicts if verdict.kind == "regression"]
    for verdict in regressions:
        print(f"RATCHET_REGRESSION {verdict.name} {verdict.old} -> {verdict.current}")
    return EXIT_REGRESSION if regressions else 0


def final(verdict_path: Path, baseline_path: Path) -> int:
    """After every phase: a baseline that improved or was never seeded fails the run, with the baseline to commit."""
    load_baseline(baseline_path)  # refuses a baseline naming a metric that no longer exists
    measured: dict[str, Number] = {}
    stale: list[str] = []
    for line in verdict_path.read_text(encoding="utf-8").splitlines():
        record = _json("verdicts", line)
        if not is_object(record):
            raise ToolFailed("verdicts: a line is not a JSON object")
        name, kind, current = str(record.get("name")), str(record.get("kind")), record.get("current")
        if not isinstance(current, int | float) or isinstance(current, bool):
            raise ToolFailed(f"verdicts: {name} has no number")
        measured[name] = current
        if kind in {"seed", "improved"}:
            stale.append(name)
    missing = [metric.name for metric in METRICS if metric.name not in measured]
    if missing:
        print(f"RATCHET_UNMEASURED {' '.join(missing)}")
        return EXIT_TOOL
    if not stale:
        print("ratchet: every baseline is current")
        return 0
    print(f"RATCHET_STALE {' '.join(stale)}: commit this as .ratchet-baseline.json")
    print("RATCHET_BASELINE_BEGIN")
    print(json.dumps({metric.name: measured[metric.name] for metric in METRICS}, indent=4))
    print("RATCHET_BASELINE_END")
    return EXIT_STALE


# ---- source scans: what no tool counts --------------------------------------------------------------------------
SUPPRESSION = re.compile(r"#\s*type:\s*ignore|#\s*pyright:\s*ignore|#\s*noqa|#\s*pragma:\s*no\s*cover")
TODO = re.compile(r"\b(?:TODO|FIXME|XXX)\b(?!\s*\()")
DRY_TODO = re.compile(r"\bTODO\(dry\)")
IMPORTANT = re.compile(r"!\s*important\b", re.IGNORECASE)
COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(")
# A custom property declaration (`--accent: #f00`) is where a raw colour belongs; its value runs to `;` or `}`.
CUSTOM_PROPERTY = re.compile(r"--[\w-]+\s*:[^;}]*")
SOURCE_SUFFIXES = frozenset({".py", ".js", ".html", ".css", ".scss"})
STYLE_SUFFIXES = frozenset({".css", ".scss"})
# A minified bundle is a vendored third-party build (mermaid.min.js): its markers are upstream's, not our debt.
VENDORED_SUFFIXES = (".min.js", ".min.css")
SELF = "tools/ratchet.py"
SELF_TESTS = "tools/test_ratchet.py"
SCAN_KEYS: tuple[str, ...] = ("suppressions", "todo_unlinked", "dry_todo", "css_important", "css_raw_colours")


def scan_text(path: str, text: str) -> dict[str, int]:
    """The counts one tracked file adds. The ratchet's own source and tests name the patterns, so they don't count, and
    neither do vendored minified bundles."""
    counts = dict.fromkeys(SCAN_KEYS, 0)
    suffix = Path(path).suffix
    if path in {SELF, SELF_TESTS} or suffix not in SOURCE_SUFFIXES or path.endswith(VENDORED_SUFFIXES):
        return counts
    counts["suppressions"] = len(SUPPRESSION.findall(text))
    counts["todo_unlinked"] = len(TODO.findall(text))
    counts["dry_todo"] = len(DRY_TODO.findall(text))
    if suffix in STYLE_SUFFIXES:
        counts["css_important"] = len(IMPORTANT.findall(text))
        counts["css_raw_colours"] = len(COLOUR.findall(CUSTOM_PROPERTY.sub("", text)))
    return counts


def _is_abstract(node: ast.ClassDef) -> bool:
    for item in node.body:
        if isinstance(item, ast.ClassDef) and item.name == "Meta":
            for statement in item.body:
                if (
                    isinstance(statement, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == "abstract" for target in statement.targets)
                    and isinstance(statement.value, ast.Constant)
                    and statement.value.value is True
                ):
                    return True
    return False


def _base_name(base: ast.expr) -> str:
    if isinstance(base, ast.Name):
        return base.id
    if isinstance(base, ast.Attribute):
        return base.attr
    return ""


def concrete_models(sources: Iterable[str]) -> list[str]:
    """Concrete model classes in the plugin's model modules: a class whose base is a model (`*Model`, or another model
    class found here) and whose Meta is not abstract. Private (`_`) classes are helpers and don't count."""
    classes: dict[str, ast.ClassDef] = {}
    for source in sources:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ClassDef):
                classes[node.name] = node
    models: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, node in classes.items():
            if name in models:
                continue
            bases = [_base_name(base) for base in node.bases]
            if any(base.endswith("Model") or base in models for base in bases):
                models.add(name)
                changed = True
    return sorted(name for name in models if not name.startswith("_") and not _is_abstract(classes[name]))


def model_test_gaps(models: Iterable[str], test_texts: Iterable[str]) -> int:
    tests = "\n".join(test_texts)
    return sum(1 for model in models if not re.search(rf"\b{re.escape(model)}\b", tests))


def scan(root: Path, package: str, out: Path) -> int:
    listing = subprocess.run(
        ["git", "-c", "safe.directory=*", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        check=True,
        text=True,
        timeout=60,
    ).stdout
    paths = [path for path in listing.split("\0") if path]
    totals = dict.fromkeys(SCAN_KEYS, 0)
    model_sources: list[str] = []
    test_texts: list[str] = []
    for path in paths:
        file = root / path
        if not file.is_file():
            continue
        text = file.read_text(encoding="utf-8", errors="replace")
        for key, value in scan_text(path, text).items():
            totals[key] += value
        parts = Path(path).parts
        if path.endswith(".py") and parts and parts[0] == package:
            if is_test_path(path):
                test_texts.append(text)
            elif Path(path).name == "models.py" or "models" in parts[1:-1]:
                model_sources.append(text)
    gaps = model_test_gaps(concrete_models(model_sources), test_texts)
    out.write_text(json.dumps({**totals, "model_test_gaps": gaps, "files": len(paths)}) + "\n", encoding="utf-8")
    return 0


def main(argv: list[str]) -> int:
    try:
        match argv:
            case ["check", ("fast" | "slow") as phase, directory, baseline, verdicts]:
                return check(phase, Path(directory), Path(baseline), Path(verdicts))
            case ["final", verdicts, baseline]:
                return final(Path(verdicts), Path(baseline))
            case ["scan", root, package, out]:
                return scan(Path(root), package, Path(out))
            case _:
                print(__doc__)
                return EXIT_USAGE
    except ToolFailed as error:
        print(f"RATCHET_TOOL_FAILED {error}")
        return EXIT_TOOL


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

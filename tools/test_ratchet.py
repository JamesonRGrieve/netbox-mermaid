# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for tools/ratchet.py: every parser, the verdicts, the baseline handling and the source scans. Pure: real
files in a temporary directory, no NetBox and no mocks. Run with `python -m pytest tools/test_ratchet.py`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import ratchet
from ratchet import EXIT_REGRESSION, EXIT_STALE, EXIT_TOOL, METRICS, ToolFailed, ToolRun


def save(directory: Path, name: str, output: str, status: int) -> None:
    (directory / f"{name}.out").write_text(output, encoding="utf-8")
    (directory / f"{name}.rc").write_text(f"{status}\n", encoding="utf-8")


def pyright_output(*files: str) -> str:
    diagnostics = [{"file": file, "severity": "error", "message": "x"} for file in files]
    diagnostics.append({"file": "pkg/models.py", "severity": "warning", "message": "not counted"})
    return json.dumps({"generalDiagnostics": diagnostics})


# ---- parsers ------------------------------------------------------------------------------------------------------


def test_pyright_splits_tests_from_the_rest_and_ignores_warnings() -> None:
    run = ToolRun(pyright_output("pkg/models.py", "pkg/tests/test_api.py", "pkg/views.py"), 1)
    assert ratchet.pyright_errors(run, tests=False) == 2
    assert ratchet.pyright_errors(run, tests=True) == 1


def test_pyright_clean_run_must_exit_zero() -> None:
    assert ratchet.pyright_errors(ToolRun(pyright_output(), 0), tests=False) == 0
    with pytest.raises(ToolFailed, match="exit 1 with 0"):
        ratchet.pyright_errors(ToolRun(pyright_output(), 1), tests=False)


def test_pyright_errors_with_a_zero_exit_are_a_tool_failure() -> None:
    with pytest.raises(ToolFailed, match="exit 0 with 1"):
        ratchet.pyright_errors(ToolRun(pyright_output("pkg/models.py"), 0), tests=False)


def test_pyright_crash_output_is_refused() -> None:
    with pytest.raises(ToolFailed, match="not JSON"):
        ratchet.pyright_errors(ToolRun("Traceback ...", 2), tests=False)


def test_type_completeness_is_a_percentage() -> None:
    run = ToolRun(json.dumps({"typeCompleteness": {"completenessScore": 0.123456}}), 1)
    assert ratchet.type_completeness(run) == 12.3456


def test_type_completeness_refuses_a_crash_status() -> None:
    with pytest.raises(ToolFailed, match="exit 2"):
        ratchet.type_completeness(ToolRun(json.dumps({"typeCompleteness": {"completenessScore": 1}}), 2))


def test_vulture_counts_findings_and_checks_its_status() -> None:
    out = "pkg/a.py:3: unused import 'os' (90% confidence)\npkg/b.py:9: unused variable 'x' (100% confidence)\n"
    assert ratchet.vulture_findings(ToolRun(out, 3)) == 2
    assert ratchet.vulture_findings(ToolRun("", 0)) == 0
    with pytest.raises(ToolFailed):
        ratchet.vulture_findings(ToolRun(out, 0))


def test_ruff_counts_json_findings() -> None:
    assert ratchet.ruff_findings(ToolRun(json.dumps([{"code": "F401"}, {"code": "E501"}]), 1)) == 2
    assert ratchet.ruff_findings(ToolRun("[]", 0)) == 0
    with pytest.raises(ToolFailed):
        ratchet.ruff_findings(ToolRun("[]", 2))


def test_test_count_needs_exactly_one_ran_line() -> None:
    assert ratchet.test_count(ToolRun("....\nRan 412 tests in 63.1s\n\nOK\n", 0)) == 412
    assert ratchet.test_count(ToolRun("Ran 1 test in 0.1s\nFAILED (failures=1)\n", 1)) == 1
    with pytest.raises(ToolFailed, match="found 0"):
        ratchet.test_count(ToolRun("ImportError: no module\n", 1))


def test_coverage_reads_totals_and_refuses_a_failed_report() -> None:
    assert ratchet.coverage_percent(ToolRun(json.dumps({"totals": {"percent_covered": 87.456}}), 0)) == 87.46
    with pytest.raises(ToolFailed, match="exit 1"):
        ratchet.coverage_percent(ToolRun("No data to report.", 1))


def test_read_run_refuses_missing_or_garbled_files(tmp_path: Path) -> None:
    with pytest.raises(ToolFailed, match="no saved output"):
        ratchet.read_run(tmp_path, "ruff")
    (tmp_path / "ruff.out").write_text("[]", encoding="utf-8")
    (tmp_path / "ruff.rc").write_text("oops", encoding="utf-8")
    with pytest.raises(ToolFailed, match="not a number"):
        ratchet.read_run(tmp_path, "ruff")


# ---- verdicts and baselines ---------------------------------------------------------------------------------------


def metric(name: str) -> ratchet.Metric:
    return next(m for m in METRICS if m.name == name)


def test_judge_each_direction() -> None:
    errors, coverage = metric("ruff_findings"), metric("coverage_percent")
    assert ratchet.judge(errors, None, 5).kind == "seed"
    assert ratchet.judge(errors, 5, 5).kind == "unchanged"
    assert ratchet.judge(errors, 5, 4).kind == "improved"
    assert ratchet.judge(errors, 5, 6).kind == "regression"
    assert ratchet.judge(coverage, 80.0, 81.0).kind == "improved"
    assert ratchet.judge(coverage, 80.0, 79.99).kind == "regression"


def test_baseline_refuses_unknown_metrics_and_non_numbers(tmp_path: Path) -> None:
    path = tmp_path / ".ratchet-baseline.json"
    path.write_text(json.dumps({"retired_metric": 1}), encoding="utf-8")
    with pytest.raises(ToolFailed, match="unknown metric"):
        ratchet.load_baseline(path)
    path.write_text(json.dumps({"ruff_findings": True}), encoding="utf-8")
    with pytest.raises(ToolFailed, match="not a number"):
        ratchet.load_baseline(path)
    assert ratchet.load_baseline(tmp_path / "missing.json") == {}


def fast_measures(directory: Path, ruff_count: int) -> None:
    save(directory, "basedpyright", pyright_output("pkg/models.py"), 1)
    save(directory, "verifytypes", json.dumps({"typeCompleteness": {"completenessScore": 0.5}}), 1)
    save(directory, "vulture", "", 0)
    save(directory, "ruff", json.dumps([{"code": "F401"}] * ruff_count), 1 if ruff_count else 0)
    scan = dict.fromkeys(ratchet.SCAN_KEYS, 0) | {"model_test_gaps": 1, "files": 3}
    (directory / "scan.json").write_text(json.dumps(scan), encoding="utf-8")


def slow_measures(directory: Path, tests: int) -> None:
    save(directory, "tests", f"Ran {tests} tests in 1.0s\n\nOK\n", 0)
    save(directory, "coverage", json.dumps({"totals": {"percent_covered": 50.0}}), 0)


def run_gate(directory: Path, baseline: Path, verdicts: Path) -> tuple[int, int, int]:
    verdicts.unlink(missing_ok=True)
    fast = ratchet.check("fast", directory, baseline, verdicts)
    slow = ratchet.check("slow", directory, baseline, verdicts)
    return fast, slow, ratchet.final(verdicts, baseline)


def test_first_run_seeds_and_prints_the_baseline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fast_measures(tmp_path, ruff_count=2)
    slow_measures(tmp_path, tests=10)
    baseline, verdicts = tmp_path / ".ratchet-baseline.json", tmp_path / "verdicts.jsonl"
    assert run_gate(tmp_path, baseline, verdicts) == (0, 0, EXIT_STALE)
    out = capsys.readouterr().out
    printed = json.loads(out.split("RATCHET_BASELINE_BEGIN\n")[1].split("RATCHET_BASELINE_END")[0])
    assert printed["ruff_findings"] == 2 and printed["test_count"] == 10
    assert set(printed) == {m.name for m in METRICS}


def test_committed_baseline_passes_then_a_regression_fails(tmp_path: Path) -> None:
    fast_measures(tmp_path, ruff_count=2)
    slow_measures(tmp_path, tests=10)
    baseline, verdicts = tmp_path / ".ratchet-baseline.json", tmp_path / "verdicts.jsonl"
    run_gate(tmp_path, baseline, verdicts)
    measured = {json.loads(line)["name"]: json.loads(line)["current"] for line in verdicts.read_text().splitlines()}
    baseline.write_text(json.dumps(measured), encoding="utf-8")
    assert run_gate(tmp_path, baseline, verdicts) == (0, 0, 0)
    fast_measures(tmp_path, ruff_count=3)
    slow_measures(tmp_path, tests=9)
    fast, slow, _ = run_gate(tmp_path, baseline, verdicts)
    assert (fast, slow) == (EXIT_REGRESSION, EXIT_REGRESSION)


def test_an_improvement_is_stale_until_committed(tmp_path: Path) -> None:
    fast_measures(tmp_path, ruff_count=2)
    slow_measures(tmp_path, tests=10)
    baseline, verdicts = tmp_path / ".ratchet-baseline.json", tmp_path / "verdicts.jsonl"
    run_gate(tmp_path, baseline, verdicts)
    measured = {json.loads(line)["name"]: json.loads(line)["current"] for line in verdicts.read_text().splitlines()}
    baseline.write_text(json.dumps(measured), encoding="utf-8")
    fast_measures(tmp_path, ruff_count=1)
    assert run_gate(tmp_path, baseline, verdicts) == (0, 0, EXIT_STALE)


def test_final_refuses_an_unmeasured_metric(tmp_path: Path) -> None:
    fast_measures(tmp_path, ruff_count=0)
    verdicts = tmp_path / "verdicts.jsonl"
    ratchet.check("fast", tmp_path, tmp_path / "none.json", verdicts)
    assert ratchet.final(verdicts, tmp_path / "none.json") == EXIT_TOOL


# ---- scans --------------------------------------------------------------------------------------------------------


def test_scan_text_counts_and_skips_itself() -> None:
    text = "x = 1  # type: ignore\ny = 2  # noqa: E501\n# TODO later\n# TODO(card 593) linked\n# TODO(dry) share\n"
    counts = ratchet.scan_text("pkg/a.py", text)
    assert counts["suppressions"] == 2 and counts["todo_unlinked"] == 1 and counts["dry_todo"] == 1
    assert ratchet.scan_text(ratchet.SELF, text) == dict.fromkeys(ratchet.SCAN_KEYS, 0)
    assert ratchet.scan_text("README.md", text)["suppressions"] == 0


def test_scan_text_skips_vendored_bundles_only() -> None:
    text = "// TODO upstream\n"
    assert ratchet.scan_text("pkg/static/lib.min.js", text)["todo_unlinked"] == 0
    assert ratchet.scan_text("pkg/static/lib.js", text)["todo_unlinked"] == 1


def test_scan_text_css_counts_only_outside_custom_properties() -> None:
    css = ":root { --accent: #ff0000; }\n.a { color: #00ff00 !important; background: rgb(0, 0, 0); }\n"
    counts = ratchet.scan_text("pkg/static/a.css", css)
    assert counts["css_important"] == 1 and counts["css_raw_colours"] == 2


def test_scan_text_css_skips_multiline_custom_properties_but_not_their_uses() -> None:
    css = (
        ":root {\n  --accent: #fff;\n  --shade: rgba(0, 0, 0, 0.5);\n}\n"
        ".b { color: var(--accent); border-color: #000; }\n"
    )
    counts = ratchet.scan_text("pkg/static/b.css", css)
    assert counts["css_raw_colours"] == 1


MODELS = """
from netbox.models import NetBoxModel
class _Base(NetBoxModel):
    class Meta:
        abstract = True
class Scoped(NetBoxModel):
    class Meta:
        abstract = True
class Group(Scoped):
    pass
class User(Scoped):
    pass
class Entry(NetBoxModel):
    pass
class Helper:
    pass
"""


def test_concrete_models_follow_inheritance_and_skip_abstract_and_private() -> None:
    assert ratchet.concrete_models([MODELS]) == ["Entry", "Group", "User"]


def test_model_test_gaps_match_whole_names() -> None:
    assert ratchet.model_test_gaps(["Group", "User", "Entry"], ["Group.objects.create()", "UserGroup()"]) == 2


def test_scan_reads_tracked_files_only(tmp_path: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True, timeout=60)
    (tmp_path / "pkg" / "tests").mkdir(parents=True)
    (tmp_path / "pkg" / "models.py").write_text(MODELS, encoding="utf-8")
    (tmp_path / "pkg" / "tests" / "test_models.py").write_text("Group User  # noqa\n", encoding="utf-8")
    (tmp_path / "untracked.py").write_text("# TODO untracked\n", encoding="utf-8")
    subprocess.run([*git, "add", "pkg"], check=True, timeout=60)
    out = tmp_path / "scan.json"
    assert ratchet.scan(tmp_path, "pkg", out) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["model_test_gaps"] == 1 and data["suppressions"] == 1 and data["todo_unlinked"] == 0
    assert data["files"] == 2


def test_main_usage_and_tool_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert ratchet.main([]) == ratchet.EXIT_USAGE
    assert ratchet.main(["check", "fast", str(tmp_path), str(tmp_path / "b.json"), str(tmp_path / "v")]) == EXIT_TOOL
    assert "RATCHET_TOOL_FAILED" in capsys.readouterr().out

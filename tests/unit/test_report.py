"""The reporter other repos run in CI: each report format, and the notices it prints."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from report import report

SUREFIRE = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="VenueTest" tests="4" failures="1" errors="0" skipped="1">
  <testcase name="creates"/>
  <testcase name="updates"/>
  <testcase name="rejects"><failure message="expected 400"/></testcase>
  <testcase name="later"><skipped/></testcase>
</testsuite>"""

# pytest wraps its suite in <testsuites>, with totals on both: counting cases avoids doubling.
PYTEST = """<?xml version="1.0"?>
<testsuites tests="2"><testsuite tests="2">
  <testcase name="a"/><testcase name="b"><error message="boom"/></testcase>
</testsuite></testsuites>"""

TRX = """<?xml version="1.0" encoding="utf-8"?>
<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">
  <ResultSummary outcome="Completed">
    <Counters total="120" executed="120" passed="120" failed="0" error="0"/>
  </ResultSummary>
</TestRun>"""

PIT = """<?xml version="1.0" encoding="UTF-8"?>
<mutations>
  <mutation status="KILLED"/><mutation status="KILLED"/><mutation status="TIMED_OUT"/>
  <mutation status="SURVIVED"/><mutation status="NO_COVERAGE"/>
</mutations>"""

STRYKER = {
    "schemaVersion": "1",
    "files": {
        "A.cs": {"mutants": [{"status": "Killed"}, {"status": "Timeout"}, {"status": "Survived"}]},
        "B.cs": {"mutants": [{"status": "Killed"}, {"status": "Ignored"}, {"status": "CompileError"}]},
    },
}

K6 = {
    "metrics": {
        "http_reqs": {"count": 4210, "rate": 140.3},
        "http_req_failed": {"passes": 0, "fails": 4210, "value": 0},
        "http_req_duration": {"avg": 21.4, "p(90)": 40.2, "p(95)": 84.4},
    }
}


@pytest.fixture
def reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "surefire").mkdir()
    (tmp_path / "surefire" / "TEST-Venue.xml").write_text(SUREFIRE)
    (tmp_path / "surefire" / "TEST-Other.xml").write_text(SUREFIRE)
    (tmp_path / "pytest.xml").write_text(PYTEST)
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "unit.trx").write_text(TRX)
    api = TRX.replace('passed="120" failed="0"', 'passed="118" failed="2"')
    (tmp_path / "results" / "api.trx").write_text(api)
    (tmp_path / "mutations.xml").write_text(PIT)
    (tmp_path / "out" / "reports").mkdir(parents=True)
    (tmp_path / "out" / "reports" / "mutation-report.json").write_text(json.dumps(STRYKER))
    (tmp_path / "k6.json").write_text(json.dumps(K6))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def value(line: str) -> str:
    found, warnings = report.results(line)
    assert not warnings
    return found[0][1]


def test_junit_counts_cases_across_files(reports: Path) -> None:
    assert value("junit Tests: surefire/*.xml") == "4 of 6 passed, 2 failed, 2 skipped"


def test_junit_inside_testsuites_is_not_counted_twice(reports: Path) -> None:
    assert value("junit Tests: pytest.xml") == "1 of 2 passed, 1 failed"


def test_several_paths_on_one_line_add_up(reports: Path) -> None:
    assert value("junit Tests: surefire/TEST-Venue.xml pytest.xml") == "3 of 5 passed, 2 failed, 1 skipped"


def test_trx(reports: Path) -> None:
    assert value("trx Unit and API tests: results/*.trx") == "238 of 240 passed, 2 failed"


def test_pit_counts_timeouts_as_killed(reports: Path) -> None:
    assert value("pit Mutation score: mutations.xml") == "60% (3 of 5 mutants killed)"


def test_stryker_leaves_out_mutants_that_could_not_run(reports: Path) -> None:
    assert value("stryker Mutation score: out/**/mutation-report.json") == "75% (3 of 4 mutants killed)"


def test_k6(reports: Path) -> None:
    assert value("k6 Load test: k6.json") == "4,210 requests, 0.00% failed, p95 84 ms"


def test_text_is_passed_through(reports: Path) -> None:
    assert value("text Planted bugs caught: 6 of 6") == "6 of 6"


def test_a_missing_report_is_skipped_with_a_warning(reports: Path) -> None:
    found, warnings = report.results("junit Tests: nowhere/*.xml\ntext Kept: yes")
    assert found == [("Kept", "yes")]
    assert warnings == ["Tests: no report at nowhere/*.xml"]


@pytest.mark.parametrize("line", ["junit Tests", "junit : x.xml", "junit Tests:", "coverage Lines: x.xml"])
def test_a_malformed_line_fails_loudly(line: str) -> None:
    with pytest.raises(ValueError):
        report.results(line)


def test_an_empty_text_value_is_skipped_with_a_warning() -> None:
    """A text value usually comes from a step output, which is empty if that step failed first."""
    assert report.results("text Eval F1:\ntext Kept: 1") == ([("Kept", "1")], ["Eval F1: no value"])


def test_a_label_can_hold_a_colon() -> None:
    assert report.results("text Unit tests (node:test): 30 of 30 passed") == (
        [("Unit tests (node:test)", "30 of 30 passed")],
        [],
    )


def test_blank_lines_and_comments_are_ignored(reports: Path) -> None:
    found, _ = report.results("\n# tests\n  text A: 1\n\n")
    assert found == [("A", "1")]


def test_main_prints_one_notice_per_result_and_a_summary_table(
    reports: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = reports / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    lines = "pit Mutation score: mutations.xml\njunit Missing: none.xml\ntext Odd: 50%"
    monkeypatch.setenv("RESULTS", lines + "\n2")
    with pytest.raises(ValueError):  # "2" alone is malformed: the step fails rather than guess
        report.main()
    monkeypatch.setenv("RESULTS", lines)
    assert report.main() == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "::warning title=dashboard results::Missing: no report at none.xml",
        "::notice title=result::Mutation score: 60%25 (3 of 5 mutants killed)",
        "::notice title=result::Odd: 50%25",
    ]
    assert "| Mutation score | 60% (3 of 5 mutants killed) |" in summary.read_text()


def test_the_dashboard_reads_what_the_reporter_writes() -> None:
    """The title and the "<label>: <value>" shape are the contract between the two."""
    from dashboard.github import RESULT_TITLE, result_notices

    assert report.TITLE == RESULT_TITLE
    runs = [{"url": "u", "annotations": [{"title": report.TITLE, "message": "Tests: 3 of 3 passed"}]}]
    assert result_notices(runs) == [{"label": "Tests", "value": "3 of 3 passed", "url": "u"}]


def test_k6_reads_a_handle_summary_dump_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A script's handleSummary(data) dump nests each metric's numbers under "values"."""
    data = {
        "metrics": {
            "http_reqs": {"type": "counter", "values": {"count": 300, "rate": 10}},
            "http_req_failed": {"type": "rate", "values": {"rate": 0.01, "passes": 3, "fails": 297}},
            "http_req_duration": {"type": "trend", "values": {"p(95)": 123.4}},
        }
    }
    (tmp_path / "summary.json").write_text(json.dumps(data))
    monkeypatch.chdir(tmp_path)
    assert value("k6 Load: summary.json") == "300 requests, 1.00% failed, p95 123 ms"


def test_jest_and_vitest_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "jest.json").write_text(
        json.dumps({"numPassedTests": 40, "numFailedTests": 1, "numPendingTests": 2, "numTodoTests": 1})
    )
    monkeypatch.chdir(tmp_path)
    assert value("jest Unit tests: jest.json") == "40 of 41 passed, 1 failed, 3 skipped"


GO_TEST = "\n".join(
    json.dumps(e)
    for e in [
        {"Action": "start", "Package": "p"},
        {"Action": "run", "Package": "p", "Test": "TestA"},
        {"Action": "pass", "Package": "p", "Test": "TestA"},
        {"Action": "run", "Package": "p", "Test": "TestB/sub"},
        {"Action": "fail", "Package": "p", "Test": "TestB/sub"},
        {"Action": "fail", "Package": "p", "Test": "TestB"},
        {"Action": "skip", "Package": "q", "Test": "TestA"},  # same name, other package
        {"Action": "pass", "Package": "p"},  # the package result, not a test
    ]
)


def test_go_test_json_counts_each_tests_final_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "go.json").write_text("not json: build output\n" + GO_TEST)
    monkeypatch.chdir(tmp_path)
    assert value("gotest Unit tests: go.json") == "1 of 3 passed, 2 failed, 1 skipped"


FLUTTER = "\n".join(
    json.dumps(e)
    for e in [
        {"type": "testStart", "test": {"id": 1, "name": "loading"}},
        {"type": "testDone", "testID": 1, "result": "success", "hidden": True, "skipped": False},
        {"type": "testDone", "testID": 2, "result": "success", "hidden": False, "skipped": False},
        {"type": "testDone", "testID": 3, "result": "failure", "hidden": False, "skipped": False},
        {"type": "testDone", "testID": 4, "result": "error", "hidden": False, "skipped": False},
        {"type": "testDone", "testID": 5, "result": "success", "hidden": False, "skipped": True},
    ]
)


def test_flutter_json_leaves_out_hidden_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "flutter.json").write_text(FLUTTER)
    monkeypatch.chdir(tmp_path)
    assert value("flutter Widget tests: flutter.json") == "1 of 3 passed, 2 failed, 1 skipped"

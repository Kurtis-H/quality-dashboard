"""Turn a job's test reports into "result" notices the dashboard reads.

Runs inside another repo's CI (see action.yml), so it uses only the standard
library. RESULTS holds one line per result, `<kind> <label>: <what>`:

    junit   Unit and API tests: service/target/surefire-reports/*.xml
    jest    Unit tests: reports/jest.json            (Jest --json, or Vitest's json reporter)
    gotest  Unit tests: reports/go-test.json         (go test -json)
    flutter Widget tests: reports/flutter.json       (flutter test --file-reporter json:...)
    trx     Unit and API tests: results/*.trx
    pit     Mutation score: target/pit-reports/mutations.xml
    stryker Mutation score: StrykerOutput/**/mutation-report.json
    k6      Load test (k6): /tmp/k6-summary.json
    text    Planted bugs caught: 6 of 6

For a report kind, <what> is one or more space-separated paths or globs; for
`text` it is the value itself, often a step output. Each line becomes one notice
on the job's check run, titled "result", with the message "<label>: <value>".
A report that isn't there, or an empty text value (a step failed before writing
it), is skipped with a warning: the job's own result already says it failed, and
a missing number is better than a wrong one.
"""

from __future__ import annotations

import glob
import json
import os
import sys
import xml.etree.ElementTree as ET  # noqa: S405  # the job's own reports, not untrusted input
from collections.abc import Callable
from pathlib import Path

TITLE = "result"


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def junit(paths: list[Path]) -> str:
    """Count <testcase> elements, so nested <testsuites> are never counted twice."""
    total = failed = skipped = 0
    for p in paths:
        for case in ET.parse(p).getroot().iter("testcase"):  # noqa: S314
            total += 1
            if case.find("skipped") is not None:
                skipped += 1
            elif case.find("failure") is not None or case.find("error") is not None:
                failed += 1
    ran = total - skipped
    text = f"{ran - failed:,} of {ran:,} passed"
    if failed:
        text += f", {failed:,} failed"
    if skipped:
        text += f", {skipped:,} skipped"
    return text


def trx(paths: list[Path]) -> str:
    """Visual Studio test results: the <Counters> element of each file's summary."""
    total = passed = failed = 0
    for p in paths:
        for el in ET.parse(p).getroot().iter():  # noqa: S314
            if el.tag.endswith("}Counters") or el.tag == "Counters":
                total += int(el.get("executed", el.get("total", "0")))
                passed += int(el.get("passed", "0"))
                failed += int(el.get("failed", "0")) + int(el.get("error", "0"))
    text = f"{passed:,} of {total:,} passed"
    return text + (f", {failed:,} failed" if failed else "")


def score(killed: int, total: int) -> str:
    pct = 100 * killed / total if total else 0
    return f"{pct:.0f}% ({killed:,} of {plural(total, 'mutant')} killed)"


def pit(paths: list[Path]) -> str:
    """PIT's mutations.xml. Timed out and out of memory count as killed, as PIT counts them."""
    statuses = [m.get("status") for p in paths for m in ET.parse(p).getroot().iter("mutation")]  # noqa: S314
    killed = sum(s in ("KILLED", "TIMED_OUT", "MEMORY_ERROR") for s in statuses)
    return score(killed, len(statuses))


def stryker(paths: list[Path]) -> str:
    """Stryker's mutation-report.json (the mutation testing elements schema).

    Score as Stryker reports it: detected (killed or timed out) over the mutants that
    could run, so ignored ones and ones that didn't compile are left out.
    """
    statuses = [
        m["status"] for p in paths for f in json.loads(p.read_text())["files"].values() for m in f["mutants"]
    ]
    valid = [s for s in statuses if s not in ("Ignored", "CompileError", "RuntimeError")]
    return score(sum(s in ("Killed", "Timeout") for s in valid), len(valid))


def k6(paths: list[Path]) -> str:
    """k6's summary: requests, the share that failed, and p95 response time.

    Reads both `k6 run --summary-export` (values at the top of each metric) and the
    data a script's handleSummary writes with JSON.stringify(data) (values under "values").
    """
    m = json.loads(paths[0].read_text())["metrics"]

    def value(metric: str, key: str, default: float = 0) -> float:
        found = m.get(metric, {})
        return float(found.get("values", found).get(key, default))

    reqs = int(value("http_reqs", "count"))
    failed = value("http_req_failed", "value", value("http_req_failed", "rate"))
    p95 = value("http_req_duration", "p(95)")
    return f"{plural(reqs, 'request')}, {100 * failed:.2f}% failed, p95 {p95:,.0f} ms"


def passed_of(passed: int, ran: int, failed: int, skipped: int = 0) -> str:
    text = f"{passed:,} of {ran:,} passed"
    if failed:
        text += f", {failed:,} failed"
    if skipped:
        text += f", {skipped:,} skipped"
    return text


def jest(paths: list[Path]) -> str:
    """Jest's --json output, which Vitest's json reporter also writes."""
    passed = failed = skipped = 0
    for p in paths:
        r = json.loads(p.read_text())
        passed += int(r.get("numPassedTests", 0))
        failed += int(r.get("numFailedTests", 0))
        skipped += int(r.get("numPendingTests", 0)) + int(r.get("numTodoTests", 0))
    return passed_of(passed, passed + failed, failed, skipped)


def gotest(paths: list[Path]) -> str:
    """`go test -json` events: each test's (and subtest's) final pass, fail or skip."""
    final: dict[tuple[str, str], str] = {}
    for p in paths:
        for line in p.read_text().splitlines():
            if not line.startswith("{"):
                continue
            e = json.loads(line)
            if e.get("Test") and e.get("Action") in ("pass", "fail", "skip"):
                final[(e.get("Package", ""), e["Test"])] = e["Action"]
    passed = sum(a == "pass" for a in final.values())
    failed = sum(a == "fail" for a in final.values())
    skipped = sum(a == "skip" for a in final.values())
    return passed_of(passed, passed + failed, failed, skipped)


def flutter(paths: list[Path]) -> str:
    """`flutter test --file-reporter json:<path>` events; hidden setup tests aren't counted."""
    passed = failed = skipped = 0
    for p in paths:
        for line in p.read_text().splitlines():
            if not line.startswith("{"):
                continue
            e = json.loads(line)
            if e.get("type") != "testDone" or e.get("hidden"):
                continue
            if e.get("skipped"):
                skipped += 1
            elif e.get("result") == "success":
                passed += 1
            else:
                failed += 1
    return passed_of(passed, passed + failed, failed, skipped)


READERS: dict[str, Callable[[list[Path]], str]] = {
    "junit": junit,
    "trx": trx,
    "pit": pit,
    "stryker": stryker,
    "k6": k6,
    "jest": jest,
    "gotest": gotest,
    "flutter": flutter,
}


def escape(text: str) -> str:
    """Workflow command data escaping, so a value can't end the command early."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def expand(spec: str) -> list[Path]:
    found: list[Path] = []
    for pattern in spec.split():
        found += sorted(Path(p) for p in glob.glob(pattern, recursive=True) if Path(p).is_file())
    return found


def results(spec: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Each line of RESULTS as (label, value), and a warning for each that was skipped."""
    out: list[tuple[str, str]] = []
    warnings: list[str] = []
    for raw in spec.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        kind, _, rest = line.partition(" ")
        # The label ends at the first colon followed by a space (or at a final colon),
        # so a label may hold a colon of its own, like "Unit tests (node:test)".
        label, sep, what = rest.partition(": ")
        if not sep and rest.rstrip().endswith(":"):
            label, sep, what = rest.rstrip()[:-1], ":", ""
        label, what = label.strip(), what.strip()
        if not sep or not label or (not what and kind != "text"):
            raise ValueError(f"expected '<kind> <label>: <what>', got {line!r}")
        if kind == "text":
            # Often a step output: empty when the step that sets it failed first.
            if what:
                out.append((label, what))
            else:
                warnings.append(f"{label}: no value")
            continue
        if kind not in READERS:
            raise ValueError(f"unknown kind {kind!r}; one of text, {', '.join(READERS)}")
        paths = expand(what)
        if not paths:
            warnings.append(f"{label}: no report at {what}")
            continue
        out.append((label, READERS[kind](paths)))
    return out, warnings


def main() -> int:
    found, warnings = results(os.environ.get("RESULTS", ""))
    for w in warnings:
        print(f"::warning title=dashboard results::{escape(w)}")
    for label, value in found:
        print(f"::notice title={TITLE}::{escape(f'{label}: {value}')}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and found:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n| Result | |\n|---|---|\n")
            f.writelines(f"| {label} | {value} |\n" for label, value in found)
    return 0


if __name__ == "__main__":
    sys.exit(main())

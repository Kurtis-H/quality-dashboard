"""The few GitHub REST calls the collector needs. Read-only, public data only."""

from __future__ import annotations

import base64
import os
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")


RETRIES = 3
RETRY_STATUSES = {500, 502, 503, 504}


def get(gh: httpx.Client, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
    """GET with a few retries on a dropped connection or a GitHub 5xx, then raise.

    A 4xx is never retried: it means the request itself is wrong.
    """
    for attempt in range(RETRIES + 1):
        try:
            r = gh.get(path, params=params)
            if r.status_code not in RETRY_STATUSES or attempt == RETRIES:
                r.raise_for_status()
                return r
        except httpx.TransportError:
            if attempt == RETRIES:
                raise
        time.sleep(2**attempt)
    raise AssertionError("unreachable")


@dataclass(frozen=True)
class Run:
    workflow: str
    status: str  # completed | in_progress | queued | ...
    conclusion: str | None  # success | failure | cancelled | skipped | ...
    url: str
    updated_at: str
    head_sha: str = ""
    check_suite_id: int = 0


def client(token: str | None = None, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(base_url=API, headers=headers, timeout=30, transport=transport)


def repo_info(gh: httpx.Client, owner: str, repo: str) -> dict[str, Any]:
    r = get(gh, f"/repos/{owner}/{repo}")
    data = r.json()
    return {
        "description": data.get("description") or "",
        "url": data["html_url"],
        "pushed_at": data.get("pushed_at") or "",
        "default_branch": data.get("default_branch") or "main",
    }


def latest_runs(gh: httpx.Client, owner: str, repo: str, branch: str) -> list[Run]:
    """The latest completed run on `branch` of each of the repo's own active workflows.

    Completed only: a run still going says nothing yet, and this dashboard's
    own workflow is always mid-run while it collects.

    GitHub's built-in workflows (Dependabot, default CodeQL setup) live under
    `dynamic/` and are skipped: they aren't part of the repo's CI. A workflow
    that has never run on the branch (one that runs on tags only) is skipped.
    """
    r = get(gh, f"/repos/{owner}/{repo}/actions/workflows", params={"per_page": 100})
    runs = []
    for wf in r.json()["workflows"]:
        if wf["state"] != "active" or not wf["path"].startswith(".github/workflows/"):
            continue
        rr = get(
            gh,
            f"/repos/{owner}/{repo}/actions/workflows/{wf['id']}/runs",
            # No status=completed filter: GitHub's filtered list can lag by days (it
            # left out locator-lens's newest completed run on 12/10), so take the
            # newest runs and pick the first completed one here.
            params={"branch": branch, "per_page": 10, "exclude_pull_requests": "true"},
        )
        # A cancelled run was replaced (a newer run in the same concurrency group, or a
        # newer push): it says nothing about the code, so the result is the run before it.
        found = [
            run
            for run in rr.json()["workflow_runs"]
            if run.get("status") == "completed" and run.get("conclusion") != "cancelled"
        ]
        if not found:
            continue
        run = found[0]
        runs.append(
            Run(
                workflow=wf["name"],
                status=run["status"],
                conclusion=run.get("conclusion"),
                url=run["html_url"],
                updated_at=run["updated_at"],
                head_sha=run.get("head_sha", ""),
                check_suite_id=run.get("check_suite_id") or 0,
            )
        )
    return runs


FLAKY_NOTICE = re.compile(r"^(\d+) flaky of (\d+) tests over (\d+) runs$")
RESULT_TITLE = "result"  # what report/report.py titles its notices


def check_runs(gh: httpx.Client, owner: str, repo: str, sha: str, suites: set[int]) -> list[dict[str, Any]]:
    """The check runs (one per job) on a commit that belong to `suites`, with their notices.

    A commit also carries other workflow runs' jobs, such as an older run of a workflow
    that has run again since; only the given check suites (each workflow's latest run)
    are kept. Annotations are fetched only for kept check runs that have some.
    """
    if not sha:
        return []
    r = get(gh, f"/repos/{owner}/{repo}/commits/{sha}/check-runs", params={"per_page": 100})
    found = []
    for cr in r.json().get("check_runs", []):
        if (cr.get("check_suite") or {}).get("id") not in suites:
            continue
        notes: list[dict[str, Any]] = []
        if (cr.get("output") or {}).get("annotations_count"):
            notes = get(gh, f"/repos/{owner}/{repo}/check-runs/{cr['id']}/annotations").json()
        found.append(
            {
                "name": cr.get("name") or "",
                "status": cr.get("status") or "completed",
                "conclusion": cr.get("conclusion"),
                "url": cr["html_url"],
                "suite": (cr.get("check_suite") or {}).get("id") or 0,
                "annotations": [
                    {"title": a.get("title") or "", "message": (a.get("message") or "").strip()}
                    for a in notes
                ],
            }
        )
    return found


def flaky_notice(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """What flaky-hunter last reported, from the notice it leaves on a check run.

    flaky-hunter's Action writes one annotation titled "flaky-hunter", e.g.
    "2 flaky of 118 tests over 30 runs". With several (a test matrix), the one
    with the most flaky tests is shown.
    """
    found = []
    for cr in runs:
        for a in cr["annotations"]:
            m = FLAKY_NOTICE.match(a["message"])
            if a["title"] == "flaky-hunter" and m:
                flaky, tests, n = (int(g) for g in m.groups())
                found.append({"flaky": flaky, "tests": tests, "runs": n, "url": cr["url"]})
    return max(found, key=lambda f: (f["flaky"], f["runs"])) if found else None


def result_notices(runs: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The "result" notices the repo's jobs left (see report/report.py), in job order.

    Each is "<label>: <value>". A label reported twice (a test matrix) keeps the first.
    """
    seen: set[str] = set()
    found = []
    for cr in runs:
        for a in cr["annotations"]:
            label, sep, value = a["message"].partition(": ")
            if a["title"] != RESULT_TITLE or not sep or not label or not value or label in seen:
                continue
            seen.add(label)
            found.append({"label": label, "value": value, "url": cr["url"]})
    return found


def jobs_of(run: Run, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The jobs of one workflow run: the check runs in its check suite."""
    if not run.check_suite_id:
        return []
    return [
        {"name": cr["name"], "status": cr["status"], "conclusion": cr["conclusion"], "url": cr["url"]}
        for cr in runs
        if cr["suite"] == run.check_suite_id
    ]


def file_text(gh: httpx.Client, owner: str, repo: str, path: str) -> str:
    r = get(gh, f"/repos/{owner}/{repo}/contents/{path}")
    data = r.json()
    if data.get("encoding") != "base64":
        raise ValueError(f"{repo}/{path}: unexpected encoding {data.get('encoding')!r}")
    return base64.b64decode(data["content"]).decode("utf-8")

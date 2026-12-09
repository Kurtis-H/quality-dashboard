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
            params={
                "branch": branch,
                "status": "completed",
                "per_page": 1,
                "exclude_pull_requests": "true",
            },
        )
        found = rr.json()["workflow_runs"]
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
            )
        )
    return runs


FLAKY_NOTICE = re.compile(r"^(\d+) flaky of (\d+) tests over (\d+) runs$")


def flaky_notice(gh: httpx.Client, owner: str, repo: str, sha: str) -> dict[str, Any] | None:
    """What flaky-hunter last reported for a commit, from the notice it leaves on a check run.

    flaky-hunter's Action writes one annotation titled "flaky-hunter", e.g.
    "2 flaky of 118 tests over 30 runs". Only check runs with annotations are opened.
    With several (a test matrix), the one with the most flaky tests is shown.
    """
    if not sha:
        return None
    r = get(gh, f"/repos/{owner}/{repo}/commits/{sha}/check-runs", params={"per_page": 100})
    found = []
    for cr in r.json().get("check_runs", []):
        if not (cr.get("output") or {}).get("annotations_count"):
            continue
        notes = get(gh, f"/repos/{owner}/{repo}/check-runs/{cr['id']}/annotations").json()
        for a in notes:
            m = FLAKY_NOTICE.match((a.get("message") or "").strip())
            if a.get("title") == "flaky-hunter" and m:
                flaky, tests, runs = (int(g) for g in m.groups())
                found.append({"flaky": flaky, "tests": tests, "runs": runs, "url": cr["html_url"]})
    return max(found, key=lambda f: (f["flaky"], f["runs"])) if found else None


def file_text(gh: httpx.Client, owner: str, repo: str, path: str) -> str:
    r = get(gh, f"/repos/{owner}/{repo}/contents/{path}")
    data = r.json()
    if data.get("encoding") != "base64":
        raise ValueError(f"{repo}/{path}: unexpected encoding {data.get('encoding')!r}")
    return base64.b64decode(data["content"]).decode("utf-8")

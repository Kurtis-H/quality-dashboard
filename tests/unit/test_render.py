"""Rendering: escaping, links, and the headline numbers."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from dashboard.collect import totals
from dashboard.render import ci_note, page, pr_link, render

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "data.json").read_text())


@pytest.fixture
def data() -> dict:
    return copy.deepcopy(FIXTURE)


def test_text_from_the_data_is_escaped(data: dict) -> None:
    data["assessments"][0]["findings"][0]["title"] = '<script>alert(1)</script>"'
    data["repos"][0]["description"] = "<img src=x onerror=alert(1)>"
    html = page(data, "Kurtis-H")
    assert "<script>" not in html and "<img" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;&quot;" in html


def test_links_only_ever_point_to_github(data: dict) -> None:
    data["repos"][0]["url"] = "javascript:alert(1)"
    data["repos"][0]["workflows"][0]["url"] = "https://evil.example/run"
    html = page(data, "Kurtis-H")
    assert "javascript:" not in html and "evil.example" not in html


def test_the_page_runs_no_script_and_allows_nothing_external(data: dict) -> None:
    html = page(data, "Kurtis-H")
    assert "<script" not in html
    assert "default-src 'none'; style-src 'self'; img-src 'self'" in html


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("api-performance-lab#17", 'href="https://github.com/Kurtis-H/api-performance-lab/pull/17"'),
        ("not a ref", "not a ref"),
    ],
)
def test_fixed_in_links_to_the_pull_request(ref: str, expected: str) -> None:
    assert expected in pr_link(ref, "Kurtis-H")


def test_ci_note_names_what_is_not_passing(data: dict) -> None:
    assert ci_note(data) == "1 failing, 1 with no runs yet"
    for r in data["repos"]:
        r["status"] = "passing"
    assert ci_note(data) == "none failing"


def test_tiles_show_the_totals(data: dict) -> None:
    t = totals(data)
    html = page(data, "Kurtis-H")
    assert f"{t['passing']} of {t['repos']}" in html
    assert f"{t['fixed']} of {t['findings']}" in html


def test_render_writes_the_site(tmp_path: Path, data: dict) -> None:
    render(data, tmp_path, "Kurtis-H")
    expected = {"index.html", "data.json", "style.css", "favicon.svg", "fonts"}
    assert {p.name for p in tmp_path.iterdir()} == expected
    assert sorted(p.name for p in (tmp_path / "fonts").iterdir()) == [
        "OFL.txt",
        "inter-latin-400-normal.woff2",
        "inter-latin-600-normal.woff2",
        "inter-latin-700-normal.woff2",
    ]
    assert json.loads((tmp_path / "data.json").read_text()) == data


def test_summary_reads_as_plain_sentences(data: dict) -> None:
    from dashboard.render import summary

    for r in data["repos"]:
        r["status"] = "passing"
    for a in data["assessments"]:
        for f in a["findings"]:
            f["status"] = "fixed"
    for r in data["repos"]:
        r["flaky"] = None  # flaky-hunter's sentence is tested on its own
    text = summary(data)
    assert text.startswith(f"All {len(data['repos'])} repos pass CI.")
    assert text.endswith("0 accepted with a reason, and none are open.")
    data["assessments"][0]["findings"][0]["status"] = "open"
    assert summary(data).endswith("1 still open.")


def test_bars_share_one_scale_and_skip_empty_segments() -> None:
    from dashboard.render import stacked_bars

    html = stacked_bars(
        [("Big", {"fixed": 3, "accepted": 1, "open": 0}), ("Small", {"fixed": 1, "accepted": 0, "open": 1})],
        "c",
    )
    assert "seg-open w-25" in html  # 1 of the biggest row's 4
    assert "seg-fixed w-75" in html and "seg-accepted w-25" in html
    assert html.count("seg-open") == 1  # the big row has no open segment


def test_every_bar_width_class_exists() -> None:
    from dashboard.render import STATIC

    css = (STATIC / "style.css").read_text()
    assert all(f".w-{i} {{ width: {i}%; }}" in css for i in range(101))


def test_accepted_high_findings_are_named_up_front(data: dict) -> None:
    from dashboard.render import accepted_note

    for a in data["assessments"]:
        for f in a["findings"]:
            f["status"] = "fixed"
    assert accepted_note(data) == ""
    first = data["assessments"][0]["findings"][0]
    first.update(status="accepted", severity="High")
    note = accepted_note(data)
    assert f"Accepted at High severity: {first['id']}." in note


def test_findings_tile_counts_only_fixed_as_done(data: dict) -> None:
    from dashboard.collect import totals
    from dashboard.render import kpis

    t = totals(data)
    html = kpis(data)
    assert "Findings fixed and retested" in html
    assert f">{t['fixed']}/{t['findings']}<" in html


def test_a_repo_card_shows_flaky_hunters_count_only_where_it_runs(data: dict) -> None:
    from dashboard.render import page

    html = page(data, "Kurtis-H")
    assert 'data-flaky="2"' in html and "flaky-hunter: 2 flaky tests of 52, over the last 30 runs" in html
    assert "flaky-hunter: no flaky tests of 26, over the last 4 runs" in html
    assert html.count('class="repo-flaky') == 2
    assert "flaky-hunter watches the test runs of 2 repos: 2 flaky tests found." in html


def test_a_repo_card_lists_the_results_its_jobs_reported(data: dict) -> None:
    html = page(data, "Kurtis-H")
    assert html.count('class="repo-results"') == 2  # only repos that report any
    assert (
        '<span class="res-label">Mutation score</span><span class="res-value">'
        '<a href="https://github.com/Kurtis-H/api-performance-lab/runs/13">'
        "88% (183 of 208 mutants killed)</a>" in html
    )
    assert "reported 6 results." in html


def test_results_are_escaped_and_link_only_to_github(data: dict) -> None:
    data["repos"][0]["results"] = [
        {"label": "<b>x</b>", "value": "<img src=x onerror=alert(1)>", "url": "https://evil.example/r"}
    ]
    html = page(data, "Kurtis-H")
    assert "<b>x</b>" not in html and "<img" not in html and "evil.example" not in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html


def test_a_failing_repo_names_the_jobs_that_failed(data: dict) -> None:
    html = page(data, "Kurtis-H")
    assert (
        '<p class="repo-jobs bad" data-failing-jobs="1">Failing: '
        '<a href="https://github.com/Kurtis-H/bug-hunt-lab/runs/22">End-to-end tests</a></p>' in html
    )
    assert html.count('class="repo-jobs') == 1


def test_a_workflow_with_several_jobs_shows_how_many_passed(data: dict) -> None:
    html = page(data, "Kurtis-H")
    assert ">CI · 3/3 jobs</a>" in html
    assert ">CI · 1/2 jobs</a>" in html  # bug-hunt-lab
    assert "Their latest runs on main passed 4 of 5 jobs" in html


def test_a_page_with_no_job_data_reads_as_before(data: dict) -> None:
    for r in data["repos"]:
        r.pop("results", None)
        for w in r["workflows"]:
            w.pop("jobs", None)
    html = page(data, "Kurtis-H")
    assert 'class="repo-results"' not in html and " jobs</a>" not in html
    assert "Their latest runs" not in html

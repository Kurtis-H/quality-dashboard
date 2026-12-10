# quality-dashboard

One page that shows the health of my whole portfolio: CI status for every repo and each of its jobs, the numbers those jobs measured (tests passed, mutation scores, load and eval results), and every finding from the three assessments of the booking platform (penetration test, mobile security, fault injection), with what was fixed and what was accepted and why.

**Live page:** https://kurtis-h.github.io/quality-dashboard/

## How it works

A scheduled GitHub Actions job runs daily, on every push to `main` and by hand:

1. **Collect.** [`dashboard/collect.py`](dashboard/collect.py) reads the GitHub API: for each repo, the latest completed run of each of its own workflows on the default branch, and the jobs in each run. One failing workflow marks the repo failing, and the card names the jobs that failed. It also reads the `result` notices those jobs left (see [Reporting results](#reporting-results)). It also reads each assessment's findings register, `findings.py`, which is the same file that assessment's tests check in its own CI. So the page can't disagree with the reports.
2. **Render.** [`dashboard/render.py`](dashboard/render.py) writes a static page (`index.html`, `style.css`) and the raw `data.json`.
3. **Check.** Playwright opens the built page and compares every number on it with `data.json`: the headline tiles, each repo's CI status, each finding's status and severity. A mismatch fails the job, and nothing is deployed.
4. **Deploy** to GitHub Pages.

## Why it's built this way

- **Fetched code is never run.** The findings registers come from other repos. They're parsed with Python's `ast`, and only literal values are read. A test proves a register with code at the top level is read without that code running.
- **No JavaScript.** The page is plain HTML and CSS with a Content-Security-Policy that allows nothing but its own stylesheet. Every value from the data is escaped, and links can only point to GitHub. Tests try script and image injection through the data and a `javascript:` link.
- **Laid out like a dashboard.** KPI gauges for CI and findings, charts of findings by assessment and by severity, a card per repo with its workflows, and the full findings ledger. Hovering a chart bar shows its count, and on phones everything stacks into one column.
- **Status never rests on color alone.** Each state has its own icon shape and a text label, and the page follows the system's light or dark setting.
- **Self-hosted Inter,** so the page loads nothing from anywhere else (OFL license in `dashboard/static/fonts/`). Chart bars are HTML with whole-percent width classes, because the CSP blocks inline styles.
- **Read-only and public.** The job uses its own short-lived token with read access, only for public repo data. There's no server and nothing to host.

## Reporting results

A repo's CI reports its numbers with the [`report`](report/action.yml) action, one step at the end of a job:

```yaml
      - name: Report results to the quality dashboard
        if: always()
        uses: Kurtis-H/quality-dashboard/report@<commit sha>
        with:
          results: |
            junit Unit and API tests: service/target/surefire-reports/*.xml
            k6 Load test (k6): /tmp/k6-summary.json
            pit Mutation score (PIT): service/target/pit-reports/mutations.xml
            text Planted bugs caught: 6 of 6
```

Each line is `<kind> <label>: <what>`. It reads JUnit XML (Maven, TestNG, pytest, Playwright, Newman, Schemathesis), .NET TRX, Jest or Vitest JSON, `go test -json`, Flutter's JSON reporter, PIT and Stryker mutation reports, and k6 summaries (`--summary-export` or a handleSummary dump), or takes a `text` value as it is. Each becomes a notice on the job, titled `result`, such as "Unit and API tests: 212 of 212 passed", and a row in the job's summary. The dashboard reads the notices from each workflow's latest run on main, so a number is always from the run it links to. A report that's missing (an earlier step failed) is skipped with a warning rather than shown as zero. The reporter uses only Python's standard library, so it adds nothing to install.

## Layout

```
dashboard/
  config.py      the repos and assessments covered, grouped as on my profile
  github.py      the few read-only GitHub API calls
  registers.py   reads a findings.py without running it
  collect.py     builds the data; the CI rollup and the headline totals
  render.py      the static page
  static/        style.css, the favicon and the self-hosted font
report/          the action other repos run to report their numbers
tests/
  unit/          parser, collector (against a fake GitHub API), renderer, reporter
  e2e/           the built page in a real browser, checked against its data.json
```

## Run it

```bash
pip install --require-hashes -r requirements.txt
python -m playwright install chromium
GITHUB_TOKEN=... python -m dashboard build --out _site   # a token is optional; it raises the rate limit
python -m pytest
SITE=_site python -m pytest tests/e2e                     # check a real build
```

To cover another repo or assessment, add it to [`dashboard/config.py`](dashboard/config.py).

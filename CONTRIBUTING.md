# Contributing to QuantPixie Advisor

Languages: [English](CONTRIBUTING.md) | [中文](CONTRIBUTING.zh.md)

Thank you for taking the time. This is a small product with a narrow promise: it watches the news
for a watchlist, weighs each event against measured evidence, tells a person what it means, and sends
no order that person did not confirm. Changes that keep that promise simple are welcome; issues and
pull requests may be written in English or Chinese.

## Before you start

- **Read [AGENTS.md](AGENTS.md).** Its invariants are promises to the person whose money is involved,
  not conventions, and tests enforce several of them. See the [code layout](docs/code-layout.md) and the
  [module table](agent-guide/modules.md) for the files and tests to change together.
- **Talk first about anything large**, and about anything that would loosen an invariant: open an
  issue describing the problem before writing the code.
- **A security problem is not an issue.** Report it privately, as [SECURITY.md](SECURITY.md) says.

## Setting up

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). The front end has no build step.

**Trying the demo?** `ADVISOR_DEMO=1` needs no credentials and calls no model, so it uses none of your
quota. Analyses and answers are built-in samples worked out from simulated prices, and the pages mark
them as samples. It also works offline. The demo places no orders. It keeps its data in a `demo` folder
inside the data directory and leaves your real records, settings and keys alone. To try your own models
on the simulated prices, add `ADVISOR_DEMO_MODELS=1`, which does use quota. To only look around, open the
[read-only dashboard](https://quantpixie.com/demo/).

```bash
uv sync --locked
ADVISOR_DEMO=1 uv run advisor    # http://127.0.0.1:8600, simulated prices, sample answers, no keys needed
```

With no providers connected, demo prices, chains and holdings are simulated. News and filings can
still be real. Check the brokerage account separately if one is connected. See
[Models and OpenCodex](docs/models.md) for setup. Use `uv run python`, never a bare `python`.

## The checks

```bash
uv run pytest
uv run ruff check advisor paper_demo public_research tests
uv run ruff format --check advisor paper_demo public_research tests
uv run --offline --no-sync mypy
```

After `uv sync --locked`, run the offline mypy command above before committing.
The `[tool.mypy]` list in `pyproject.toml` covers selected modules for access, recovery,
alerts, spending and analysis. Mypy uses types from imports but only reports errors in the
listed files. Add a file to the list once it passes on both Python versions.

[CI](.github/workflows/ci.yml) runs these checks on Python 3.12 and 3.13 and runs
`(cd website && npm ci && npm test)` on Node.js 24. It also runs every Advisor scenario in
`tests/browser/*.mjs`. On Linux, after `uv sync --locked`, install the browser once with the first
command below. The second command runs the suite offline.

```bash
(cd website && npm ci --ignore-scripts && ./node_modules/.bin/playwright install --with-deps chromium)
uv run --offline --no-sync python tests/browser/run.py
```

The suite covers desktop and phone layouts, Chinese and English, and both themes. It intercepts
requests or starts a fresh fake dashboard for each scenario that needs one. Leave seven consecutive
loopback ports free (default 18730–18736, or pass `--port 18800` to change the first). No account,
model or existing dashboard is needed. A failed or timed-out scenario fails the run.

CI also opens the website itself. The command below builds it, serves it from a disposable local
Worker and uses every page in both languages and themes, in about two minutes. It needs the setup
above and never opens the deployed site.

```bash
(cd website && npm run test:local)
```

`demo` follows `dev` before CI ends. When CI on `dev` has ended, it writes a `demo/verified` status
on the commit. See [what is ready to show](docs/paper-demo.md#how-the-demo-branch-follows-dev). A new
CI job has to be listed in the `needs` of `demo-verified`, and `tests/test_ci_gates.py` checks that it is.

[Dependency checks](.github/workflows/dependencies.yml) run on PRs that change a lockfile,
`pyproject.toml` or the workflow itself, and on manual request.
They query public advisory services. Known vulnerabilities or incomplete checks for the locked
Python packages on Linux fail the audit. npm and RustSec report findings as warnings.
An incomplete report, including an unreadable advisory database, fails the check.

CI listens for new commits on a PR and for PRs being opened, reopened or marked ready for review.
Resolve any merge conflicts first. If no run appears for a branch in this repository, a maintainer
can run `gh workflow run ci.yml --ref BRANCH` with the PR's branch name and verify the commit in Actions.
A manual run tests the branch itself. A pull request run tests it combined with the base branch.

For earnings review changes run `uv run pytest tests/test_stockanalysis.py tests/test_call_source.py tests/test_checkpoint_reviews.py tests/test_closing_stop.py`. Use fictional transcripts and mock HTTP. Check the attributed answers and separate closing-stop evidence in `tests/browser/agent-checks.mjs` with a disposable dashboard. Never include third-party transcripts in fixtures.

For the [intraday desk](docs/intraday.md), run `uv run pytest tests/test_intraday.py`. Use dated bars, versioned news, model doubles and original broker receipts. Check that a replay and an observed window see identical evidence and that only the approved incremental lot can exit. In an isolated demo, try importing a template, starting a run, observing and pausing in both languages. Use a broker double to check that a replay, preview or import cannot sign a grant, a restart only admits fresh windows and pausing revokes background entry without abandoning submitted orders.

For the optional Portfolio monitor, verify the login requirement, integrity checks and read-only boundary with `tests/test_intraday_portfolio.py`. Never package signal producers, private profiles or portfolio records.

For Parallel strategies, run `uv run pytest tests/test_parallel_portfolios.py` as well. With isolated broker doubles, exercise independent approval, same-symbol priority, shared buying power, partial fills, ambiguous replies, restart and a single residual exit. Inspect the bilingual approval preview on desktop and mobile. A private feed must never be able to grant itself trading authority.

For Local replay, run the browser suite above, or `node tests/browser/local-replay.mjs --engine-only` for numerical checks alone. Test with fictional snapshots. Keep the calculation independent of the connected desk, including its foreground heartbeat.

Use generic examples and demo screenshots only. Keep private research and renamed exports outside the checkout or in `private-intraday/`. Before publishing, inspect the Git archive, source distribution and wheel for private exports, database files and strategy details. Check the wheel built directly from source too, as the desktop app uses it.

## Inspect dev and review proposals

On Linux, use the setup above, Node.js 24, and a GitHub CLI signed in for read access. Run this
from a trusted checkout with the same lockfiles as dev. If Chromium is already installed elsewhere,
set `CHROMIUM` to its executable. The first command updates the local remote-tracking reference.

```bash
git fetch --no-tags origin dev
uv run --offline --no-sync python tests/inspect_dev.py
```

The report covers the last 24 hours. `--since 2026-12-23` starts at New York midnight. A timestamp
such as `--since 2026-12-23T13:10:00-05:00` needs an offset. The start is inclusive and the end is
the start of the run, exclusive. Dev pushes determine which commits entered the branch. Use
`--base SHA` to override the start of the Git comparison. The CLI reads public branches, activity,
updated issues and PRs, Actions and releases from QuantPixie/Advisor. It checks the dev push CI and
demo sync for the exact commit, even on quiet days. Being in step with dev and being ready to show
are reported separately. If the demo commit has no successful `demo/verified` status, the report names
the latest dev commit in the period that has one. A later success stays distinct from the original
failure. Missing records, a stale checkout or truncated history leave the report incomplete.

The script extracts committed files into a temporary directory. It runs Ruff, mypy, pytest and
both browser suites with disposable fixtures, using the installed dependencies. It builds the
website and compares eight homepage screenshots with the earlier commit when the versions differ.
If pytest passes with warnings, the report groups them into one proposal with the Python version,
total count and up to five source locations. It omits warning messages and absolute paths.
Check each change visually. For a local replay, append `--offline --base START --head END` with two
commit IDs from dev. The script's `--offline` skips GitHub. The one before `python` applies only to uv.

Open `report.html` in the new directory printed under `~/QuantPixie-Reports` or the parent supplied
with `--output`. The portable report is in Chinese. `report.json` contains the evidence and proposed
acceptance tests. P0 flags a failed check, P1 calls for investigation and P2 suggests follow-up.
Exit codes are 0 for a complete pass, 1 for a current failure and 2 for incomplete coverage, including
offline replay. This is a one-shot local tool. It never schedules runs, writes to GitHub, calls a
model or connects to a broker.

## What a change needs

**Tests.** A change in behaviour needs a test; a change to a rule needs a test that names the rule.
Tests never touch the network, a real model or a real account: sources are tested with
`httpx.MockTransport` against the answers their documentation shows, model calls with `FakeLLM` from
`tests/conftest.py`, and orders with the stand-in `Broker` in `tests/test_service.py`.

A change to the order path (`advisor/trading.py`, the order tables in `advisor/store.py`, what the
planner reports due) is also held to `tests/test_order_sequences.py`, which makes up sequences of
actions and checks invariant 1 after each. CI runs the same sequences every time; run more of them
yourself with `ORDER_SEQUENCES=deep uv run pytest tests/test_order_sequences.py`, and see that the
checks still notice a broken desk with `uv run python tests/order_defects.py`.

**The right place.** Numbers come from `advisor/analytics/` and are handed to the model as evidence;
the model is never asked to compute one. Every SQL statement lives in `advisor/store.py`. Only
`advisor/trading.py` submits or cancels an order, and only on the reader's confirmation. A new kind
of model work is a task in `llm.TASKS` with a prompt in `prompts.SYSTEM`.

**Prompts are behaviour.** A reworded prompt or schema description changes what the product does and
no unit test will show it. Check it against a real model and say in the pull request what you ran and
what came back. A prompt can ask for behaviour and never guarantee it: whatever must hold is enforced
after the model has answered (the schema, the guardrails, the rules in `analytics/`).

**The dashboard.** A back-end change that produces something a reader should see is not finished
until the dashboard shows it. The front end is plain ES modules (Preact + htm, vendored); colours are
role tokens in `advisor/web/styles.css`. Look at your change in demo mode, in both themes and at phone
width, and attach screenshots made from demo data - never from a real account.

**The words.** The pages and what the service says are written in Chinese, and English is looked up by
the Chinese itself: `advisor/web/i18n/en.json` for the pages, `advisor/wording.en.json` for the
service. A text you add or change on a page needs its entry there (every module with words of its own
takes its `html` from `i18n.js`, a new one too), and so does every sentence handed to `wording.say`,
which is how the service writes for the reader (an alert, a digest, a step of a plan);
`tests/test_wording.py` names whatever is missing or left over. Look at the page in both languages.
What only a model reads is written in English whatever language the pages are in: a prompt, the
description of a schema's field or of a tool, what a tool answers, and the fixed words around the
material (`tests/test_model_language.py`). [AGENTS.md](AGENTS.md#front-end) has the rules.

**Sources and brokers.** Only official APIs with the user's own key, SEC EDGAR, public feeds and the
model vendor's own web search. No scraper that imitates a browser or gets past a site that says no.
A new provider is an adapter in `advisor/sources/` plus one entry in `connections.PROVIDERS`.
Declare the roles it actually serves. The [source guide](docs/sources.md#adding-a-source) covers
separate credentials, plan restrictions, read checks and the guardrails on orders.

**Documentation.** `README.md` and `README.zh.md`, and the guides under `docs/` and `docs/zh/`, state
the same facts in two languages: update both in the same change as any new source, channel, setting
or limit. `AGENTS.md` stays in English. The pictures in the READMEs (`docs/images/`) come from demo
mode, 1440 wide in the light theme and 390 wide in the dark one: when your change alters a page they
show, take them again the same way, and keep any story about a person out of them.

**Style.** `ruff` decides the formatting (110 columns). Names say what the data is; comments say why,
not what. Prefer the smallest change that does the job, and no new dependency without a reason in the
pull request: the service is one process and one SQLite file on purpose.

## Pull requests

- One change per pull request, with a description of what changes for the person using the
  dashboard, how you checked it (tests, a demo instance, a real model), and what you could not check.
- Never include credentials, account numbers, order ids or a real account's figures - in code, tests,
  logs or pictures.
- Contributions are accepted under the project's license, [MIT](LICENSE): by opening a pull
  request you agree that your contribution is licensed under it.

## Reporting a bug

Say what you did, what you expected and what happened, with the version or commit, the model channel
(opencodex, an API, a CLI) and the provider (Alpaca, moomoo, Tradier, Public.com, Robinhood or demo mode). Logs help;
remove keys and account details first.

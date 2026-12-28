# QuantPixie Advisor — Agent Guide

Product docs: [English README](README.md) | [中文 README](README.zh.md), with the guides under
[docs/](docs/) and [docs/zh/](docs/zh/)　·　How to contribute: [CONTRIBUTING.md](CONTRIBUTING.md)

## What this is

One small service that watches news for a watchlist, analyses each material event against price action,
options and financials, and alerts a human. It drafts orders and, if the reader switches that on, submits
the ones they confirm. An assistant answers the reader's questions about all of it, with tools that read.

## The team

The service is read as an investment team (`team.py`, the Team page, the assistant's `team` tool):
the assistant leads (reads everything, assigns work only as proposals the reader applies), the
research specialist collects and filters news and research, the plan specialist writes plans with
their key events, outcomes, likelihoods and responses, the trader reads primary documents the reader
signed over (an opt-in beta: `trading.standing_on_source`), and the reader has the final say and is
the default trader. A role is a way of reading the service, never a grant of power: the loops, the
queue and the desk keep their own rules, and the desk still sends only what the reader confirmed.

`team.TRIGGERS` is the one table of what sets which role to work and whether that can ever end in
an order; `team.tier` says how far the reader lets orders go without them (remind, approve in
advance, agent trader), from the switches alone. Keep both true to the code: a new trigger of an
analysis is a row there, and a new model task or decision-model use belongs to exactly one role (a test holds
both). Five triggers can end in an order. A line reached, a checkpoint answered (with
`standing_on_model`), a signed document read the scheduled steps of a confirmed intraday
plan and slices of a separately signed parallel mandate each require reader confirmation. An intraday idea is a separate, advisory trigger.
`Store.team_audit` counts a week of what each role did off what is on file (numbers only), so
misses, false triggers and delays can be compared before a rule changes. When the reader acts in
person, `brief.py` (task `brief`) has a small model word the plan in force against the latest news
in a few lines: said on the page, kept nowhere, never advice.

Which role owns which task and decision-model use is `roles.py`'s to say, so that `llm.py` and `jev.py` can ask
it. Each role but the reader has a shared prompt (`prompts.SYSTEM["role_<role>"]`, `roles.ROLE_PROMPT`)
that `LLM.told` puts before the prompt of each of its tasks; it is read and reworded on the Models
page like any other, and nothing may rest on its wording (invariant 15). Each role has switches of
its own (`settings.team.permissions`, `roles.ROLE_PERMISSIONS`: web research, advisors, decision models - stored as `jev`) that only
ever narrow its tasks: `may_search` (a judgment's research step is the researcher's, so switching the
researcher off the web stops it too), `may_consult`, `may_use_jev` (read by `Jev.mode`). A role never
gets a model of its own - models stay per task - and never a say over orders: those stay with the desk
and the reader's confirmation (invariant 1). The assistant cannot propose a role's switches: they are
not in `preferences.CATALOGUE`.

The Team page also shows each role's event figures for the day, built by `event_view.py`: monitors,
findings, web checks and source problems for the researcher, event conclusions and plans moved on for the
plan specialist, signed disclosure authorizations for the trader, and open decisions for the reader.

## Invariants

Before editing, read the applicable sections below and the linked rules for every area you touch.
The files in `agent-guide/` are part of these instructions. They carry the full invariants and
the [Where things go table](agent-guide/modules.md), including test names and the interfaces that
must change together. Use that table to find the exact module. Keep a change to any invariant in
step with its summary here, the full rule, its tests and both editions of the user documentation.

### Required reading by area

Paths below are relative to `advisor/` unless stated otherwise. Follow the data across boundaries.
For example, a new option order touches the desk, providers, plans, options and the dashboard.

| If you change | Read first |
| --- | --- |
| `trading.py`, broker writes, order receipts, `intraday*.py`, `portfolio*.py`, corresponding API routes or dialogs | [Orders and trading authority · 1](agent-guide/orders.md) |
| `analytics/`, `analyst.py`, `sources/`, `pagereader.py` | [Guardrails and data access · 2–3](agent-guide/evidence.md) |
| `engine.py`, `newsroom.py`, `event_*.py`, filings, triggers, event matching and analysis admission | [Events and analysis · 4](agent-guide/events.md) |
| `store.py`, `settings.py`, `dossier.py`, `access.py`, data directory or authentication | [State and credentials · 5–9](agent-guide/state.md) |
| `llm.py`, `jev.py`, calibration, model providers, roles or harnesses | [Model tasks and OpenCodex · 10–11](agent-guide/models.md) and [team](#the-team) |
| `planner.py`, `analytics/plan.py`, event judgments, plan UI and reminders | [Plans · 12](agent-guide/plans.md) and [orders · 1](agent-guide/orders.md) |
| `discussion.py`, citations, prompts and schemas | [Discussion and prompts · 13–15](agent-guide/discussion.md) |
| `research.py`, `connections.py`, provider adapters, streams, charts or work updates | [Market data and progress · 16–18](agent-guide/market.md) |
| `assistant.py`, `toolserver.py`, preferences, proposals or tools | [Assistant · 19](agent-guide/assistant.md) |
| `analytics/overlays.py`, option chains, contract eligibility, expiry, protection and option tickets | [Options · 20](agent-guide/options.md) and [orders · 1](agent-guide/orders.md) |
| Fundamentals, peers, metrics, scorecards and historical evidence | [Wider evidence · 21](agent-guide/context.md) |
| Imports, allocations, `paper_demo/`, `public_research/` or `website/` at repository root | [Suggestions and public display · 22–25](agent-guide/public.md) |
| `web/`, wording, API responses or anything visible to a reader | [Front end](#front-end), the relevant feature rules above and the [module table](agent-guide/modules.md) |
| Repository tests, packaging or documentation | [Commands](#commands), [testing](#testing-expectations), [documentation](#documentation-expectations) and the [module table](agent-guide/modules.md) |

### Invariants at a glance

1. **No order the reader did not confirm.** Only `Desk` submits, replaces or cancels. Confirm
   the exact preview now or the bounded conditions in advance. Never infer consent from a
   recommendation, a replay, an import, a priority change, funding or a watch. Require a dashboard
   password, enabled switches and fresh broker, account, price and session checks. Fail closed.
   Recheck after awaits, including identity, authority and any broker warnings. Bind each claim
   to its original account and purpose. Record and flush before sending, send once, never retry
   or redirect. Stop a submission batch at the first failure, unknown or pending approval.
   A missed lookup proves nothing. Keep unknowns and pending approvals blocking further orders
   for the symbol across account changes. Reconcile original receipts and alert the reader.
   Recheck new matching orders under the submission lock, even for independent previews.
   Preserve the reader's later actions through shutdown and receipt recovery. Suspend stale
   price plans and invalidate affected previews on evidence of a split. Never scale an order.
   Read the full rule for standing order inheritance and expiry, protected shares, partial fills,
   overnight restrictions and separate intraday grants. Keep real strategies, replay IDs and
   private records out of fixtures, screenshots, tracked files and releases.
2. **The model proposes and rules decide.** Compute metrics in `analytics/`. Apply
   `analyst.apply_guardrails` after the model. Enforce exposure, stop risk and enabled stress
   budgets by rule. Conviction can scale within the ceiling. A changed budget never revises
   an existing advisory or authorization.
3. **Use sanctioned sources only.** Use authorized provider interfaces, honest EDGAR access,
   public RSS and permitted research tools. Respect licensing and refusals. Keep signed links
   private. Treat web content as untrusted evidence. Preserve public-address checks, port limits,
   connection to the checked address and validation of every redirect.
4. **Analyze events.** Filter noise, group retellings and grade filings by rule. Preserve source
   records and reasons. A failed quick check must never suppress a material event. A news
   interpretation alone cannot trigger an advance order. Preserve admission slots, retry accounting
   and cleanup across failures and New York midnight. Track triage failure and recovery
   independently of analysis. Missing results do not establish that a story was immaterial.
   A 10-Q or 10-K signed to wait for both readings sends only when they agree, and says why not.
   Event monitoring observes and wakes a check. It never sends or ends an order, and it alerts
   the reader only where there is something for them to decide.
5. **One process, one SQLite file.** Keep work local to the service. Protect the data directory,
   database and side files as secrets. Back up committed state with SQLite's online backup API.
   Refuse a newer schema. Restore only into isolation. Never revive saved consent or replay
   queued sends from a snapshot. For notifications, retry only a confirmed failure to connect.
   On New York weekends and scheduled full NYSE holidays, keep automatic alerts local and silent
   except for normal intraday entry and exit results. This never changes trading checks.
6. **Every SQL statement lives in `advisor/store.py`.** Keep atomic claims, checks and state
   changes together. Use Store methods everywhere else.
7. **Settings store overrides only.** Persist the difference from defaults so untouched fields
   still follow code and environment settings.
8. **Keep the dossier short and recoverable.** Archive retired notes and support restoration.
   Preserve the reader's own notes and their precedence. Exclude future notes from consolidation.
9. **The password stays on the server.** Keep only the salted scrypt digest in the private access
   section. Exclude it from Settings and every response. Preserve first-password account proof.
   Check sessions on the server. Logout revokes that session and password rotation revokes all.
   Reader tokens are digest-only, strictly limited to three GET feeds and revoked on password change or recovery.
10. **Every model call names its task.** Register the task, owner, prompt, lane, effort, web policy
    and permitted consultations. Bound research separately from judgment. Keep interrupted leads
    unverified. Reuse only eligible, dated and validated memos. Preserve per-task usage records.
    Include retries in job totals. Budget reminders alone do not change work. Only the separate opt-in pause holds new routine analyses until New York midnight. Preserve event checks, material news in first reviews and retries, manual requests, routing and trading.
11. **Use documented OpenCodex interfaces.** Isolate managed profiles and homes. Leave personal
    settings, sign-ins and consent decisions alone. Keep the dashboard on loopback, unproxied
    and unframed. Preserve argument validation and the reader's choice of harness.
12. **Plans are executable, sized by rule and visible to the reader.** Normalize entries, exits
    and event dependencies. Use `Planner.table` to read the plan in force. Honor guardrails,
    stops and withdrawals when outcomes change. The planner watches and reports due steps.
    It cannot write orders. Verify drafts before replacement and keep the prior plan on failure.
13. **Discussion cannot edit advice.** Preserve stated personal constraints as user notes.
    Reanalysis still passes all guardrails. A handoff to the assistant requires the reader's click.
14. **Every citation resolves.** Verify marks against evidence actually supplied, retain the
    evidence snapshot, check quotations against the research memo and the page that run fetched, and
    strip marks in plain text. Say when a page was not checked. Store verdicts, never whole pages.
    Keep signs, decimals, percentages and currency units significant in every quotation.
15. **Prompts are editable.** Resolve the effective task prompt through the designated API.
    Enforce required behavior in code and schemas independently of prompt wording.
    Write in English whatever only a model reads. Models think and search in English, and write
    what the reader is shown in the reader's language. Bind nothing signed or cached to that choice.
16. **Only the main quote can move a plan.** A pushed crossing must persist. Keep chart feeds
    separate, reconcile provisional bars and preserve unknown volume. Yield a contested stream
    and preserve the refresh interval. Never fight for a connection.
17. **Progress is temporary.** A failed listener cannot fail work. Never persist or use a
    partial answer to produce advice. Keep timing records free of prompts, prose and account data.
18. **Separate market and brokerage credentials.** Preserve explicit source and feed choices.
    Discard stale responses and require a fresh preview after a main source change. Trading account
    changes turn off trading and invalidate prior authority while retaining outstanding receipts.
    Extra accounts are read-only for combined display. They never enter trading, research or sizing.
19. **Assistant tools only read.** Scope access to one answer and bound tool calls. Show proposals
    for the reader to apply. Revalidate their basis on application. Exclude the desk, passwords,
    connections and trading switches from proposal permissions.
20. **Price and size options by rule.** Use verified contracts and current quotes. Respect whole
    lots, buying power, reserved shares and existing protection. Keep one entry method per tranche.
    Recheck eligibility at dispatch. Require the relevant confirmation for every order.
21. **Slow indicators are evidence only.** Preserve source, measurement date, coverage and missing
    readings. Respect reader overrides. Advisory metrics must never trigger orders.
    Separate current prices, fixed horizons, retained trigger times and recorded verdicts.
    Score an event's probabilities only as stored before the official release, by an independent verdict.
    Keep the original five-session forecast separate from advice and fills. A review flag, quote
    or stress scenario cannot confirm an event, change a plan or confer order authority.
22. **Imported copies stay private and separate.** Preserve legacy callers and eligible undo.
    No forum bridge, export to the public website or trading authority follows an import.
23. **Suggestions are ephemeral.** Bound comparisons, recheck holdings and plan identity, deduct
    committed buys and bind targets to one advisory. Preserve all existing confirmations.
    Unplanned names need a recent source for that stock and an explicit invalidation condition.
    They are research-only, with no share target or trade authority.
24. **Isolate the paper operator.** Keep its dedicated paper account, state and transport separate.
    Reconcile original receipts, halt on discrepancies and publish only allowlisted fields.
25. **Public research is opt-in and one-way.** Validate signatures and the complete catalog.
    Serve only licensed, reviewed and redacted material in a separate read-only session.
    Omit internal consultation prompts. Review Chinese and English research offline with Qwen4.
    Translate only reviewed display text in a separate offline Qwen4 process.
    Hide an instruction with its hidden condition or reason. Missing decisions block publication.
    Include every visible report in the public record, including losses and gaps. Separate
    dated history, acknowledged publications and paper fills. Never infer a missing receipt.
    Honor withdrawal and the fifteen-minute expiry.
    Visitors cannot invoke models or brokers.
    Preserve first-publication forecasts, leave missing ones absent and separate the writing and
    receipt clocks. Derive plan observations only from reviewed levels and matching raw data.

## Front end

No build step: ES modules, Preact + htm and Lightweight Charts vendored under `advisor/web/vendor/`.
Colours are role tokens in `styles.css`; direction colours pass colour-vision checks in both themes and
are always paired with a sign and an arrow. Text never wears a series colour. Check a change in both
themes and at phone width before calling it done. The page's files are served to be asked about on every
load (`api.PageFiles`, `Cache-Control: no-cache`), so that after an update no browser runs yesterday's
modules against today's server; keep it so. A Settings page that is open takes over what was saved
elsewhere (the `sections` of a `settings` event), so that its next save does not put older values back.

What a page shows first is what is asked of the reader; the rest is detail and folds. A page has two
views, chosen with `ViewSwitch` and kept in the browser (`useView` in `ui.js`): `simple`, the default,
and `full`. A `Card` given `fold` (its name, the same wherever it appears) and `summary` (the one line
worth knowing without opening it, built from the data and never from a model's prose) is folded in the
simple view and open in the full one, until the reader opens or folds it, which is remembered; inside
a drawer opened to show it (`Unfolded`) it never folds. A new block of evidence or of rules gets both;
something the reader has to decide or do never goes in a fold.

The pages are written in Chinese and stay so. Another language is a table looked up by the Chinese
itself (`web/js/i18n.js`, `web/i18n/en.json`): in Chinese nothing is looked up, and a text the table
does not have is shown in Chinese, never left out. Every module with words of its own is in the
reader's language, a new one from its first line: it takes `html` from `i18n.js` instead of `lib.js`,
so what its templates say between their tags and in their quoted attributes is found by itself, its
markup is written as before, and only a string made in script wears `t`. (A module that took `html`
from `lib.js` would be shown as it is written; `CONVERTED` in `tests/test_wording.py` keeps that from
happening by accident.) Keep these true of every module:
- a text is keyed by its Chinese, never by a name made up for it, so changing the Chinese means
  changing its entry (`tests/test_wording.py` names what is missing and what is left over);
- a text with values in it is one entry, its values slots (`{0}`, and `{0|one|many}` for a word by
  the number); a sentence is never put together from pieces translated apart;
- one Chinese word that is two words elsewhere says which is meant: `t("持仓", "one stock")`;
- no HTML comment inside a template that is looked up, and no backslash escape in a text that is
  (in markup, or handed to `t`): the page and the test could not read either the same way, and the
  test refuses both;
- what is stored is never translated: a label kept with an advisory stays as it was written, and is
  said in the reader's language where it is shown (the row above).

The language is the server's to keep (`reader.language`), because what the service writes for the
reader is written in it too; choosing one loads the page again, since every module has said its words
by then. What is left as it is whatever the language (what was written before the language changed, an
event a new plan carries over unchanged, and quotations of a source) is told to the reader in two places,
the hint under the choice of language on the Settings page and the Limits of both READMEs: keep them in
step. What only a model reads is English in either language (invariant 15). Check a page in both languages,
as well as in both themes and at phone width. English runs longer than its Chinese and breaks only
between words: where something sized for the Chinese cannot hold it (a chip, a select, a starter
question), `styles.css` makes room under `:lang(en)` and leaves the Chinese layout as it was; Chinese,
which may break between any two characters, keeps such things to one line. In English the marks a CJK
face draws a full em wide (quotes, middle dots, dashes, ± × ÷) come from a Latin face (`Latin marks`),
and only those: a Latin face on Linux may lack the weights in between, so letters keep the faces they had.
Chinese shown on an English page (what was written before the change) takes those marks from it too, as it
does wherever the system's own font is a Latin one.

## Commands

The demo calls no model. `ADVISOR_DEMO=1` answers from built-in samples (`sample_answers.py`), and
OpenCodex and the decision models stay closed to it. Samples pass the same validation, review and
guardrails as a model's answer, stand on simulated prices only, are marked on every page and are
never counted as model calls. `ADVISOR_DEMO_MODELS=1` lets real models answer in the demo and spends
subscription quota, so it needs separate authorization, as any real-model check does. Use offline
fixtures and a fake model for tests. The demo keeps to `demo/` inside the data directory, takes no
account or key from the environment, and its desk refuses every broker write and authorization
(`Desk(demo=True)`), with real models too.

```bash
uv sync
uv run advisor                      # serve
uv run advisor opencodex status     # talk to the standalone opencodex instance (install, login, status ...)
ADVISOR_DEMO=1 uv run advisor       # simulated prices and sample answers, for UI work without keys or models
uv run pytest
uv run --offline --no-sync mypy    # the modules listed in pyproject.toml
uv run --offline --no-sync python tests/browser/run.py  # browser setup in CONTRIBUTING.md
uv run ruff check advisor tests && uv run ruff format advisor tests
```

Use `uv run python`, never bare `python`.

## Testing expectations

Tests must not touch the network or a real model: use `httpx.MockTransport` for sources and `FakeLLM`
from `tests/conftest.py`. The same goes for a provider nobody here has an account with: its adapter is
tested against the answers its documentation shows, and what that leaves open is written down in the
adapter and in `connections.PROVIDERS`. Behaviour changes need a test; a change to rules needs one that names the rule.
For UI changes, run the service in demo mode and look at the page.

An integration check with a real provider needs a separately authorized, isolated paper
account and a scratch `ADVISOR_DATA_DIR` on another port. Only mount the names required by
that process. Never print credentials, track them or use an active dashboard as a test
fixture. Record the scope and limits of checks in both editions of `docs/limits.md`.

## Documentation expectations

The READMEs are the way in: what the product is, how it reasons, the quick start and the settings.
What a reader looks up afterwards is in the guides, one file to a subject under `docs/` and, under the
same name, in Chinese under `docs/zh/`; the Documentation table of each README lists them. Keep
`README.md` and `README.zh.md` in step, and every guide with its counterpart (same facts, each linked
to the other at the top), `CONTRIBUTING.md` with `CONTRIBUTING.zh.md`, and this file in English.
Update them in the same change as any new source, channel, setting, limit or invariant; a new subject
is a guide in both languages and a row in both tables.

The pictures in the READMEs (`docs/images/`) are taken in demo mode, with simulated prices and a
made-up portfolio: never from an instance that has a real account, and without a story about a
person in them. When a page they show has changed, take them again.

New analyses verify the draft before it can replace an advisory. The writer supplies the original
research to any corrected part. The initial three-attempt limit includes any basis repair. A reviewed
part uses its remaining attempts, or gets one correction call if all three were used. Ask the separate
tool-free draft_check task to examine the assembled text against the refreshed account and event
actions. A deterministic refusal cannot be overruled by the reviewer. An unresolved conflict
leaves the prior advisory and its plan in force; it is not a model channel outage. Feasibility
is not order authorization and never calls the desk. When only event evidence boundaries need correction, amend
only those named events, never their actions, and recheck the complete draft and original counterexamples.
A rejected correction pauses routine surveys for that symbol, data mode and version for one hour.
An event judged by its stated evidence cannot inherit a verdict or a standing event order under changed criteria
(the order of its outcomes is part of those criteria). A model-judged event's outcomes are judged in the order
listed, and that order is the rules' (`event_order.protective_first`): an outcome that sells or takes back buys
before one that does nothing, and one that buys last; an indicator's event keeps its order. The checkpoint
model reports what it found of each outcome and `event_order.ordered_answer` settles it: the first established
counts, and one before it neither established nor ruled out, or none established, is unclear. The reviewer
does not look for overlapping or uncovered outcomes. Corrections go field by field where text alone fixes a
finding (`draft_edits`); at most three reviews, each after the first rechecking the earlier findings and the
changed fields and finding fewer problems than the last. The draft that still fails is kept to read
(`Engine.rejected_draft`), never as an advisory, plan, step or order, and a saved analysis clears it.

# Code layout

Languages: [English](code-layout.md) | [中文](zh/code-layout.md)　·　[Back to the README](../README.md)

```text
advisor/
  sources/      adapters including alpaca, stream, moomoo (REST and signed streaming), tradier,
                tiingo, alphavantage, twelvedata, fmp, eodhd, massive, finnhub, intrinio and marketstack (read-only market data),
                orats (supplemental option research),
                schwab and schwab_broker (Trader API OAuth, market data and brokerage),
                tradestation and tradestation_broker (TradeStation v3 OAuth, market data and brokerage),
                public and tastytrade (market data and brokerage), webull (brokerage), mcp and
                robinhood and robinhood_broker (official MCP sign-in, read tools and the Agentic account), sec, rss, and demo
                wire (direct sockets), chartwire (trades, prices, bars and shared news), rtpr (company press releases)
  source_checks.py read-only checks of the chosen providers
  connections.py separate credentials for data and trading, supported tasks, plan limits and active routes
  analytics/    deterministic maths: market, options, fundamentals (with the quarter-by-quarter trends),
                funds (how well an ETF, a fund or a trust holds, from its SEC portfolio report or the
                facts a trust reports), credibility (how far one story can be trusted), newsflow (a stock's news as a whole, and what
                was made public before a large move), peers (beside its peers, its sector's ETF and the
                market), track (advice after the same stretch of time), ticket (order drafting), plan,
                overlays (what a holding risks, and the uses of options), cite (checking source marks),
                stress (the whole account under stress, and its budget), valuation (an option before it
                expires, and volatility after an event), alternatives (ways through an event at one risk budget)
  newsroom.py   collect → filter noise → cluster → triage
  research.py   the measurable picture of one stock, cached
  analyst.py    evidence and background → (web research) → model judgment → guardrails → background updated
  dossier.py    the background dossier: what an analysis is handed, and how it stays short without losing facts
  planner.py    watching a plan: which step is due, reminders and judgments at key dates, when to tell you
  riskbook.py   holdings, plans and working orders put together into the account's stress, and a holding and
                its alternatives estimated for the morning after an event: it reads, and sends nothing
  uses.py       option orders sent for a step of a plan: how long each stands for its step, which is what
                "a tranche is bought one way" is asked of
  discussion.py talking it over: explaining, answering, weighing your view; advice changes only by re-analysis
  assistant.py  the assistant: the conversation, its tools, and the proposals that wait for your click
  preferences.py where each of your rules is on the Settings page, what the page calls it and what it may
                be set to: the assistant reads settings and proposes changes through it
  toolserver.py the MCP endpoint a model run reaches our tools through: the page reader's and the assistant's
  notify.py     delivery channels and push rules
  alert_calendar.py  New York weekends and full exchange holidays for alerts and comparisons
  allocation.py      On-demand comparisons and bounded target sizes
  pick_research.py   Sources and invalidation checks for names without plans
  engine.py     four background loops and the dashboard views
  intraday.py   historical replay, foreground watch and separate ledger. intraday_agents.py runs bounded workflows
                analytics/intraday*.py calculates signals, simulations, split comparisons and receipt attribution
  trading.py    the desk: the only place an order can leave from, called by the API once you confirm
  access.py     dashboard password and sessions
  llm.py        model tasks through OpenCodex (via Codex's Python SDK, or Claude Code to fall back on)
  codexrun.py   one model run under Codex: its settings, its tools, and what it says as it goes
  consult.py    the advisors a Codex run may ask, as a small MCP server of their own
  jev.py        optional decision models (TypeSafe Jev, OpenAI, Liquid): closed questions before standard models
  decision_wire.py     how each decision-model provider is reached; one mapping for all three
  decision_cutoffs.py  per-model cutoffs for the uses that change the work; uncalibrated runs only in trial
  sameness.py   whether an important story only retells one already handled
  reuse.py      whether recent web research already covers new reports
  consistency.py  whether a finished analysis reads the way its stance says
  opencodex.py  the opencodex proxy: the user's own, or an instance this service starts and owns
  schemas.py    the structures the model must fill in (also the JSON schema)
  pagereader.py web pages for a research run: fetched here, read by the web-reading model under our prompt
  prompts.py    system prompts: the wording that ships, and which wording a call is sent once a reader reworded one
  narration.py  what an analysis says while it runs: each step, and the answer read out as it is written
  wording.py    the reader's language: what the service says is written in Chinese and looked up by it for
                another language (wording.en.json); the pages have a table of their own (web/i18n/), which
                web/js/i18n.js looks up the same way
  store.py      SQLite; every SQL statement lives here
  api.py        JSON API, event stream, static files
  web/          build-free front end (Preact + htm, Lightweight Charts, both vendored)
tests/          no network, no real model
```

State lives in `data/advisor.sqlite3` by default. While running, committed changes may still be in
the WAL. Use an [online backup and restore drill](backup.md). Secrets live in `.env` or in
that database, unencrypted; neither is committed. The service keeps the database file readable by its
owner only, and a data directory it creates likewise; one that was already there keeps the permissions
you gave it.

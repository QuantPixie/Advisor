# Public paper portfolio

[中文](zh/paper-demo.md) · [Back to the README](../README.md) · [Open the portfolio](https://quantpixie.com/demo/)

Anyone can view the shortlist, targets, positions, returns, decisions and fills. An empty account can be a deliberate choice. A 0% target is a name under observation. The page reads only two public snapshots. Assistant, reanalysis and account controls open a link to download Advisor. You do not need an account to view it.

The regular Advisor service, the fictional local demo started with `ADVISOR_DEMO=1` and this operator are separate programs. Neither a branch checkout nor a visit to the site enables trading. Only the isolated operator in `paper_demo/` can approve its own simulated tickets. It is excluded from the desktop wheel. Live Advisor orders still require the reader’s confirmation.

## Research without additional model calls

The website runs the same Advisor interface as the local application. The read-only build replaces the transport and session. You can open stock details, sort the list, inspect the daily news counts and read prior analyses. The chart labels distinguish news volumes and paper returns from market prices. Use the dates on the cards to see when a view was formed. Reloads and clicks never start model work.

With the operator’s permission, a local process reads saved analyses for NVDA, AAPL and TSLA. Symbols are fixed independently of account activity. Removing a stock from the watchlist removes it from the next snapshot. Nothing fills its place. For each of the last 30 UTC days the viewer can show one saved research summary per stock. It includes the short-term outlook and range, conviction, growth, holdability, manipulation risk, price response category and scenario probabilities. The accompanying news data contains daily counts and a leading category. No article text, raw notes, model answers, account-specific recommendations, position limits or actual holdings leave the source. The paper agent selects its own targets and never takes orders from this feed.

The optional publisher is off by default. Only after approval, use a separate private state directory and a different Ed25519 key pair. Set the Worker’s `VERIFY_RESEARCH` to this public key. For your own deployment, set the endpoint in `public_research/publish.py` to the site you control. Run the following pair once per update in isolated processes. Give the first process read-only access to the Advisor SQLite database, WAL and shared-memory files, with networking disabled. Give only the publisher access to its own key in `$RESEARCH_STATE/publish.key` (mode 0600) and the network. Keep the database, dashboard environment and paper keys outside the publisher’s filesystem.

```sh
uv run --offline --no-sync python -m public_research.projection --db "$ADVISOR_DB" |
  uv run --offline --no-sync python -m public_research.publish --state "$RESEARCH_STATE"
```

The host updates every five minutes independently of visitors. The Worker verifies the signature and schema of each update and keeps only the latest public copy. A `PAUSE` file in the research state directory asks the publisher to send an empty list. After 15 minutes without an update, the Worker stops serving the research. This is separate from the paper account's stop switch. Information already seen by visitors cannot be recalled.

## What the agent does

- A local ridge regression uses 120 completed sessions of adjusted daily bars for 16 liquid US stocks and ETFs. It estimates a five-session return from recent price changes, volatility and performance relative to SPY. Training labels end at the latest completed close. It ranks by a volatility-adjusted score. A nonpositive score gets zero weight.
- The agent chooses up to three positions. Each target is capped at 10% of paper equity. New purchases require cash, buying power and total stock exposure at or below 30% after purchase. Prices can subsequently move the weights. Sells have priority and are limited to available long shares.
- The broker must report the regular session open. The operator has three ten-minute decision windows starting at 10:05, 11:05 and 12:05 New York time. It skips missed windows, makes at most one submission in each and never trades a symbol twice that day. A submission is a whole-share day limit order. No options, margin borrowing, shorting, overnight trading, replacements or cancellations are allowed.
- The operator sends through Desk after a fresh preview. The paper transport rechecks its single-use permission, the exact request, account, cash, positions, receipts, consolidated book, clock and pause flag. A working order blocks further submissions. It never retries a write. A discrepancy, ambiguous submission or a drop of at least 5% from inception suspends new orders. Check the broker before intervening. Stopping the operator cannot withdraw an order already accepted.

The return compares current simulated equity with equity at activation. The chart retains the launch point and up to 127 recent daily observations. The viewer shows up to 25 recent fills and 12 decisions. Only broker-confirmed fills since launch qualify. It never receives order IDs, account identifiers, balances, raw prices, credentials, private prompts or a live account feed. Paper execution and model estimates can differ materially from live performance. See [Alpaca paper trading](https://docs.alpaca.markets/us/docs/paper-trading).

## Operating an independent deployment

Use a trusted Linux host, a clean checkout, a dedicated active paper account with no positions or working orders, and an empty owner-only state directory outside the checkout. Never reuse a production data directory or mount production credentials. Use a separate service environment for the operator with just `DEMO_PAPER_KEY` and `DEMO_PAPER_SECRET`. For initial activation set `DEMO_ACCOUNT_DIGEST` to the output of `paper_demo.ledger.binding` for the independently verified paper account ID. The account binding and starting equity are local. Do not print the ID or credentials.

Install locked dependencies with `uv sync --locked`. For a deployment you control, configure your publisher origin and your own Worker first. The official build only publishes to the official site, which rejects signatures from other keys. Generate an Ed25519 signing key locally, save its 32 raw private bytes as `publish.key` with mode 0600 in the state directory, and configure only the base64 raw public key as the [Worker verification key](website.md). Keep the state and key out of version control and build artifacts.

1. Run `uv run python -m paper_demo launch --state "$STATE"` once with the dedicated account confirmation. This checks the account, records the baseline and exits without an order.
2. Run `uv run python -m paper_demo check --state "$STATE"` to read and reconcile without publishing or submitting.
3. Only with explicit permission, start `uv run python -m paper_demo operate --state "$STATE"` as the sole supervised process. It takes an exclusive lock. Stop it before switching releases. Keep the same ledger on restart.
4. Create `$STATE/PAUSE` to block new orders. When a safety check creates it, reconcile the original receipts and resolve the cause before removing it. Missing evidence stays unresolved. Never clear the ledger to recover.

The website accepts one signed, strictly typed snapshot at a time. Publication is normally every minute during the session and every three minutes otherwise. A failed read or publication blocks a new order. Readings older than six minutes are marked delayed. There is no inbound connection to the operator. Pushes to `dev` fast-forward `demo` through GitHub Actions. Deployment is separate from branch mirroring. Validate the candidate code and preserve the dedicated ledger before changing the running operator. Never expose broker keys to a workflow or browser.

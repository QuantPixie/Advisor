# QuantPixie™ Advisor

[中文](README.zh.md) · [Website](https://quantpixie.com/) · [Example plan](https://quantpixie.com/plan/) · [Live demo](https://quantpixie.com/demo/) · [Download](https://quantpixie.com/download/) · [Quick start](#quick-start) · [Tutorial](docs/first-plan.md) · [Guides](#guides) · [Star on GitHub](https://github.com/QuantPixie/Advisor)

**Know your move before the news.** AI drafts. Rules check. You decide.

QuantPixie™ Advisor watches the US stocks you follow. Before an earnings report or a filing
comes out, your plan already lists the likely outcomes and what to do about each. When the
news lands, it compares what was said with the plan and shows the next step with the evidence
beside it. It is free and open source under the MIT License.

Open a stock's news history to trace a claim back to its source and read later corrections. Before an event, compare shares and options for a dollar risk budget, check portfolio stress on the overview and choose whether an advance stop should wait for a sustained breach that day. The stock's Reasons tab shows recoveries and compares decisions using recorded quotes.

![QuantPixie™ Advisor overview with simulated market data and holdings](docs/images/overview-en.png)

*Dashboard in demo mode. Prices, option chains and holdings are simulated.*

<details>
<summary>See the stock page and mobile dashboard</summary>

![Stock page with a sample plan, price chart and next decision](docs/images/stock-en.png)

<img src="docs/images/phone-plan-en.png" width="390" alt="Long-term plan action card on a phone">

</details>

## What you can do

- **Compare AI picks and size a position.** Ask for a shortlist from your watchlist and connected movers feed. Each new idea has a dated source, a rationale and an event that would invalidate it. New names are for research only. In an existing plan, drag the slider or enter a share target. Check the entry sizes, new spending and market value before applying it.
- **[Check the public track record](docs/paper-demo.md#public-track-record).** Compare each public report with SPY over 5, 20 or 60 sessions. See every underperformer and filter for wrong directional calls separately. Historical reviews, results after publication and paper account returns are distinct.
- **[Check the forecast](docs/relative-outlook.md).** New reports give a five-session probability of beating SPY, return ranges, a countercase and a review deadline. Compare each stock and window once and see what happened to the plan's entry levels.
- **Read the evidence.** See the event, the sources behind the analysis, how it
  changes the plan and what could invalidate the conclusion. Rules check the
  analyst's draft and determine position limits.
- **[Event Sniper](docs/event-sniper.md).** Follow an event across news, official releases,
  page changes, trading halts and price moves. Ask the assistant to combine sources and show
  expected delays and daily costs. Monitoring can run without order permission.
- **[Mix data sources by task](docs/sources.md).** Your primary quote also serves order checks.
  Choose separate providers for daily history, intraday history, live charts, options research and movers.
  Combine news and earnings feeds. Once enabled, RTPR releases are archived and analysed by default, and archiving can be switched off for personal reading only. Event Sniper can combine an RTPR alert with an 8-K, or trigger on an RTPR headline alone behind a separate switch.
- **Follow price and volume.** Overlay plan levels, cost basis and broker fills on views from one minute
  to one month. Trades, aggregate bars or price updates can move the current intraday candle.
  Price-only feeds leave volume blank. Finished candles are checked against your intraday history provider.
  See the [chart guide](docs/dashboard.md#live-charts).
- **Plan before you trade.** Review entries, exits and the outcomes that would
  change the plan. You can also view combined holdings and stress with up to five read-only Alpaca or Tradier accounts. Choose one trading account: Alpaca, moomoo, Tradier,
  Public.com, tastytrade, Charles Schwab, Webull (US), TradeStation or an eligible Robinhood Agentic account.
  Supported instruments and order types depend on the broker.
- **[Review a recommendation](docs/workflow.md).** Advisor looks for a release ahead of time and checks the issuer, quarter and evidence at the scheduled time. For missing earnings Q&A it can look up a third-party transcript with named speakers. The card leads with the finding and the proposed action. Gaps and the next check stay visible while research continues.
- **[Decide on a partial sale](docs/workflow.md).** At a review price, Advisor checks holdings, open orders, options and prior fills. It proposes a sale size and the core holding to keep. Approving the split opens a preview. Sending the order requires separate confirmation. Existing advance approvals keep their terms.
- **[Intraday desk (Beta)](docs/intraday.md).** Describe strategies, rerun previous rules by name or adjust them by hand. Compare groups within a registered history after signing in. Route tasks to rules, a decision model or a standard model of your choice by window and condition. Backtest up to eight strategies with shared simulated capital. Approve each parallel watch separately. Foreground approval is the default. Only separately approved rules-only watches can trade in the background. Set live limits without rerunning the replay.
  **Local replay** separately tests overlapping positions and staged fills from a file in your browser. An optional **Portfolio monitor** shows private signals and replays behind dashboard login. Both views are read-only.
- **Ask the assistant.** Look up news, research or holdings in the dashboard.
  The assistant can draft changes for you to review. It has read-only tools.

## Quick start

The Rust desktop app uses your system WebView. Connect directly to a server or install the local Advisor runtime in the app. To call models from this computer, also install OpenCodex and Codex CLI from the connection window. Download preview installers from
[GitHub Releases](https://github.com/QuantPixie/Advisor/releases):
macOS DMG (Apple silicon or Intel), Windows x64, and Linux x86-64 (DEB or tar.gz). Check the release's SHA-256 file before opening a package. Check signing status in the release notes. Without credentials, Mac builds are ad hoc and unnotarized, and Windows builds are unsigned. See [desktop setup](docs/desktop.md).

**Trying the demo?** `ADVISOR_DEMO=1` needs no credentials and calls no model, so it uses none of your
quota. Analyses and answers are built-in samples worked out from simulated prices, and the pages mark
them as samples. It also works offline. The demo places no orders. It keeps its data in a `demo` folder
inside the data directory and leaves your real records, settings and keys alone. To try your own models
on the simulated prices, add `ADVISOR_DEMO_MODELS=1`, which does use quota. To try it without installing, go through the
[online tutorial](https://quantpixie.com/demo/guide/) in your browser, or look around the
[read-only dashboard](https://quantpixie.com/demo/).

To run from source with Python 3.12+ and [uv](https://docs.astral.sh/uv/), run these commands from
the repository on macOS or Linux. On Windows, use `$env:ADVISOR_DEMO = "1"` in
PowerShell before running `uv run advisor`.

```sh
uv sync --locked
ADVISOR_DEMO=1 uv run advisor
```

Open [http://127.0.0.1:8600](http://127.0.0.1:8600) and select **Tutorial** on Overview, then follow the highlights.
If you don’t see it, choose **Setup guide** in the navigation. The first exercise approves a plan and
confirms its order. **Exercises** on the tip lists nine more, such as changing or cancelling an order,
approving two at once, sizing and alerts.
The tutorial uses NVIDIA’s historical daily prices from May 28 to June 4, 2025. It calls no model and
sends no real order. [See it step by step with pictures](docs/first-plan.md).

To leave the source demo, press Ctrl+C, open a fresh terminal and run `uv run advisor` in the project directory.
If you set `ADVISOR_DEMO=1` in `.env`, change it to `0` first.
The guide walks you through adding a stock and connecting a model.
You can skip market data and the broker for now.
To set these up yourself, open **Settings → Markets & news** to connect providers, save your choices and
test each task. Connect your broker separately. Under **Models → Tasks & prompts**, set the primary
and [fallback](docs/models.md#fallback-models) and their reasoning efforts independently. Automatic
routing prefers direct OpenAI and Anthropic subscriptions. By default, a failed step can send its
material to the other provider. News checks against a plan, checkpoints and disclosure assessments
start without a fallback. Review these choices when upgrading. The
[connection guide](docs/connecting.md) lists the available providers and explains credentials, feeds and
hosting the dashboard on another machine.

## Order confirmation

Order submission is off by default and requires a dashboard password. You
can confirm an order as you place it, or turn on advance confirmation for
supported steps and approve the exact conditions ahead of time. With the
service running, an order confirmed in advance can be sent when those
conditions are met. The order desk checks the broker again before sending.
A stock's plan can draft Event Sniper orders for a pending event. After reviewing the source,
conditions and limit prices, you confirm the pre-authorization. See [Event Sniper](docs/orders.md#event-sniper) and [Source and verification limits](docs/limits.md#event-sniper).

## Guides

| Guide | What it covers |
| --- | --- |
| [Tutorial](docs/first-plan.md) | Ten exercises with highlights, from approving a plan and confirming its order to changing, cancelling and asking the assistant |
| [Desktop](docs/desktop.md) | Installers, local mode and server connections |
| [Always on](docs/always-on.md) | Run on a spare computer, NAS or cloud host and check plans on your phone |
| [From news to a plan](docs/workflow.md) | How evidence becomes a plan and where rules intervene |
| [Intraday desk (Beta)](docs/intraday.md) | Build and compare workflows, budget model calls, approve a plan or recurring rules and review fills |
| [Dashboard](docs/dashboard.md) | Overview, stock page, chart, alerts and settings |
| [Five-session forecasts](docs/relative-outlook.md) | Forecast coverage, calibration, event gaps, review reminders and prospective comparisons |
| [Read-only API and audit archive](docs/interfaces.md) | Create and revoke tokens and read advisory, plan and alert summaries |
| [Choose providers by task](docs/sources.md) | Quotes, charts, streams, options, news, calendars and brokerage support |
| [Market data and brokerage](docs/connecting.md) | Providers, feeds, credentials and access |
| [Team](docs/team.md) | Research, planning, the assistant and who can act |
| [Models and OpenCodex](docs/models.md) | Model routing, prompts, research, usage and optional daily budget pause |
| [Analysis evidence](docs/analysis-evidence.md) | The data the analyst sees and how to check it |
| [Assistant](docs/assistant.md) | Questions, tools and proposals |
| [Public paper portfolio](docs/paper-demo.md) | Read-only charts, news, reports reviewed and translated locally with Qwen4, and separate paper trades |
| [Website](docs/website.md) | Brand assets, local preview and Cloudflare deployment |
| [Event Sniper](docs/event-sniper.md) | Monitoring, expected delays, shared cost limits and signed evidence |
| [Orders](docs/orders.md) | Order previews, Event Sniper and broker support |
| [Limits and verification](docs/limits.md) | Data coverage, language boundaries and broker checks |
| [Backup and recovery](docs/backup.md) | Save a consistent snapshot and verify a restore |
| [Code layout](docs/code-layout.md) | Find the modules behind a feature |
| [Contributing](CONTRIBUTING.md) | Checks and how to report issues |
| [Trademark policy](TRADEMARKS.md) | How to credit the project and identify independent forks |

## Limits and license

On New York weekends and scheduled full US market holidays, check the dashboard for alerts,
including urgent ones. Only normal intraday entry and exit results can trigger automatic
notifications. Early closes follow the usual rules. See [alerts](docs/dashboard.md#news-and-alerts).

The dashboard and its built-in messages are available in Chinese and English.
The prompts are in English, and the models think and search the web in English. They
write analyses, discussions and the assistant's answers in the language you choose.
What was written before you changed the language stays as written, and an event a new
plan carries over unchanged keeps its wording, so an order confirmed for it stays
valid. Quotations stay in the language of their source, and the checklist you sign for
an announcement is always in English.
Coverage is focused on US-listed stocks. Filing and financial coverage depends
on SEC reporting, and feed coverage and delay depend on your data plan. Model
and provider calls still use the network in a local installation. An analysis
may include position and account context sent to the configured model channel.

QuantPixie™ Advisor is a research tool. Its analyses can be wrong and are
provided for information only. Start with a paper account. Report security
issues through the process in [SECURITY.md](SECURITY.md).

You may use, modify and distribute the project code under the [MIT License](LICENSE).
Bundled components keep their own terms, listed in [NOTICE](NOTICE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Trademarks

You may credit QuantPixie™ as the source of a fork. Do not present a third-party
fork as an official release or imply that the project endorses it. The
[trademark policy](TRADEMARKS.md) adds no conditions to the code license.

# Models: standard models and decision models

Languages: [English](models.md) | [中文](zh/models.md)　·　[Back to the README](../README.md)

[Task assignments](#standard-models-task-assignments) · [Fallback models](#fallback-models) · [Usage and cost](#usage-and-cost) · [Decision models](#decision-models) · [Replay and calibration](#news-replay-and-calibration)

[Event Sniper](event-sniper.md) adds fast screening (`event_match`) and web checks (`event_search`) for the researcher. At 80% probability and 75% confidence or higher, a “yes” adds a lead and a “no” filters the headline for that event. Screening leaves newsroom coverage and plan decisions unchanged. News against the plan (`gate`) then decides whether a finding confirmed for a plan event affects the plan. With the extra media switch and a signed grant, the trader checks two independent reports (`event_corroboration`) before both readings of each original. New channels require a verified direct subscription for standard-model tasks.

The [intraday desk](intraday.md) has separate trader steps. Its decision use starts off and supports on or off. You choose its standard model under **Tasks & prompts**. Left empty, that is GPT-6.3 Astra Fast on the local OpenCodex subscription route. Limits apply to a whole replay or one New York trading day, reserving triple weight for the standard model. News calibration and intraday backtests keep separate records.

The local demo (`ADVISOR_DEMO=1`) answers from built-in samples and calls none of the models below. Start with `ADVISOR_DEMO_MODELS=1` as well to use your own. The demo has its own settings, so choose models again there. A standalone OpenCodex needs its own installation and sign-in for the demo.

**Models** opens on **Connection**. Check OpenCodex here before running a test. Choose **Tasks & prompts** to edit assignments or prompts, **Decision model** for optional decision settings, or **Usage & performance** for costs and timings. Prompts load when you open **Tasks & prompts** or **All**. Switching sections keeps unsaved edits in place.

- **Standard models** write. They are large language models reached through [OpenCodex](https://opencodex.me),
  where your model accounts and subscriptions are managed. They triage news, weigh it against the plan,
  research, write analyses and plans, and answer your questions. A call takes from a few seconds to several
  minutes, and what they write is checked and written again when it does not pass.
- **Decision models** only answer multiple-choice questions, and they do not make trading decisions for you.
  They answer yes or no, one of several options or a level on a scale, with the probability of each, write no
  text, and take about a tenth to a third of a second. Wherever a step comes down to such a question, the
  dashboard asks a decision model first: a confident answer is acted on, and an unsure answer, a timeout or an
  error sends the step to the standard model as before. You choose one provider at a time: TypeSafe Jev,
  OpenAI (`gpt-6-luna`) or Liquid (`d1.3-ultra`, `d1.2-ultra`, `d1.2`).

```mermaid
flowchart LR
    N["News arrives"] --> S{{"⚡ Noise screen"}}
    S -. "sure: no new fact" .-> X["Filed as noise"]
    S -- "unsure" --> T["Triage<br/>standard model"]
    T --> R{{"⚡ Retelling check<br/>⚡ Fast-track disclosures"}}
    R -. "sure: a retelling" .-> W["Not looked at again"]
    R -- "otherwise" --> G["Weigh against the plan<br/>standard model"]
    R -. "sure: a clear new disclosure" .-> Q
    G --> Q{{"⚡ Reuse research"}}
    Q -- "unsure" --> RS["Web research<br/>standard model"]
    RS -.- SW{{"Check: web instruction warning"}}
    RS --> A["Analysis and plan<br/>standard model"]
    Q -. "sure: reuse it" .-> A
    A --> CK{{"Check: conclusion check"}}
    CK --> P["Alert to you"]
    P --> U["You confirm"] --> D["Order desk"]
    U --> F["Confirmed Event Sniper authorization"] --> E{{"Initial disclosure assessment<br/>independent review by a standard model"}}
    E -- "confirmed orders that meet the conditions" --> D
```

Boxes are steps of a standard model and hexagons are decision models; a dotted line means "skipped when
sure". A decision model's uses are of three kinds: the four **⚡ speed** uses skip or shorten a standard
model's step, the **checks** add a warning or only record and save nothing, and the **Disclosure assessment**
applies to confirmed Event Sniper authorizations.

## Decision models

**Which to choose.** On 10 December 2026 the three were compared by replaying this dashboard's own news from
30 November to 10 December.

| Decision model | Screening time (median / 90th percentile) | Important stories set aside | Unimportant stories set aside | Retelling answers agreeing with a blind review | Per million input tokens |
| --- | --- | --- | --- | --- | --- |
| TypeSafe Jev (`jev-latest`, recommended) | 80 / 121 ms | 0 of 255 | 192 of 430 | 61 of 76 | $0.042 |
| Liquid (`d1.3-ultra`) | 204 / 324 ms | 0 of 255 | 197 of 430 | 54 of 76 | $0.042 (third-party listing, output free) |
| OpenAI (`gpt-6-luna`) | 183 / 260 ms | 1 of 255 | 70 of 430 | 54 of 76 | $0.10 |

The comparison used each model's own screening cutoffs. Jev was fastest and agreed most often with the
blind review of retellings, so it is the default and the recommendation. Liquid's `d1.3-ultra` also missed
no important story. OpenAI's `gpt-6-luna` missed one even at its best cutoffs in this comparison.
The references came from standard-model triage and a stronger standard model's blind review.
The sample leans towards this watchlist.

**Three steps.** Open **Models → Decision models**:

1. Choose a provider. Each card shows the speed and accuracy measured here, the price and where to get a key.
2. Paste the key and press Test. The test asks one fixed public question and neither keeps the key nor replaces
   the one on file.
3. Press "Switch on as recommended". The provider, model and key are saved together, and each use is set the
   way recommended for that model.

A key may also come from `TYPESAFE_API_KEY`, `OPENAI_API_KEY` or `LIQUID_API_KEY`. OpenAI keys are made at
[platform.openai.com](https://platform.openai.com/api-keys); the monthly API credits of a ChatGPT Pro
subscription, once linked to your API organisation, can pay for Decisions
([how](https://developers.openai.com/api/docs/guides/chatgpt-api-credits)). Liquid keys are made in the
[Liquid Console](https://console.liquid.ai/dashboard/api-keys). TypeSafe and Liquid speak TypeSafe's
[System One](https://docs.typesafe.ai/api/system-one) protocol and OpenAI its
[Decisions API](https://developers.openai.com/api/docs/guides/decisions); all three are called directly,
not through OpenCodex, and take nothing from the standard models' channel.

**Where a decision model answers first.**

| Use | Kind | Where | On a confident answer |
| --- | --- | --- | --- |
| Noise screen | ⚡ speed | Before triage | A story with no new fact and little weight is filed as noise and never reaches the triage model. If another stock is linked to it later, or its full text arrives, it is reopened |
| Retelling check | ⚡ speed | Before weighing against the plan | A retelling of something analysed or weighed in the last 72 hours, with no new material fact, is not looked at again; the news list says which earlier story it repeats. A development goes on as usual, with the earlier story handed to the model that weighs it |
| Fast-track disclosures | ⚡ speed | Before weighing against the plan | When the plan waits for no event, a clear, attributable disclosure published after the last analysis goes straight to a full analysis, within the daily limit. With a pending event, the decision model may observe in the background. The regular plan check proceeds without waiting for its answer |
| Reuse research | ⚡ speed | Before web research | When the research done for the same stock within the time limit (six hours by default) already covers what the new reports claim, the memo is reused and the web is not searched again; the stock's page says so |
| Web instruction warning | check | While research reads pages | A page that gives instructions to an AI makes the researcher look for another source; the page is still read |
| Conclusion check | check | After an analysis is written | If the headline, summary and advice point another way than the stance, the analysis is marked "check this" on the stock's page and in its alert; nothing is rewritten |
| Exit-basis observation | check | When a plan is repaired | Records only whether redacted cues suggest the draft kept the earlier steps; never fills a field |
| Initial disclosure assessment | Disclosure assessment | A disclosure or press-release headline named in the pre-authorization is published | Uses the checklist, with an independent review by a standard model. A company 8-K, an SEC civil litigation release or an RTPR press-release headline requires both assessments to confirm the same outcome |

**Which uses can run.** Built-in rules allow all four speed uses for TypeSafe Jev and the noise screen
for Liquid `d1.3-ultra`. Other combinations start in trial. You can activate each one after it passes
[this dashboard's replay](#news-replay-and-calibration). Checks keep their own rules. Initial disclosure
assessment requires rehearsal on historical documents before you confirm a pre-authorization.

**Modes.** Each use is **Running**, **Trial (no effect)** or **Off**. A trial asks and counts but changes
nothing, so you can see how a model judges before trusting it. Under the card, a table shows for the last seven
days how often each use was asked, how often its answer was acted on, how often the step went to the standard
model, and how long it took.

**Changing the model.** An Event Sniper authorization is tied to the assessment model used in its rehearsal.
Changing the assessment model, decision model or its provider voids the affected pre-authorizations and notifies you.
The Models page shows how many are affected before a decision model change. See [Event Sniper](orders.md#event-sniper).

**When a result cannot be used.** An inconclusive or failed decision model call leaves the normal news process in place.
A disclosure assessment with insufficient evidence or a missed deadline cannot trigger an order. You confirm orders and the desk submits them.
Stories of 85 importance or above and SEC filings still get a full analysis. A task whose prompt you have reworded stays on its usual model.

**What is sent to the provider** (only the one you chose): company names and tickers, public news (title,
summary, the start of the text), the time of the last analysis, verified findings and sources, unverified items and prior analyst claims,
the text of pages read during research, and, for the conclusion check, the analysis's headline, summary and its
advice to holders and non-holders, which may mention your position. Holdings, account figures and orders as
such are never sent. The live decision log keeps numbers and the model name. Historical replays separately
retain material for review, as described below.

The exit-basis observation is off by default and can only be switched to **Trial (no effect)**. It runs
separately and is never asked to choose a trigger. The provider receives fixed-vocabulary cues, affected step
kinds and whether prior waiting steps matched uniquely. No original text, prices, position, account,
identifiers or chosen triggers leave through this check. Locally, the observation records the affected
indices, the candidate prior bases, the actual repair outcome and elapsed time for comparison.

**How much faster the work gets.** Replaying the news as it arrived on 7 and 9 December, Jev spares about 99
triage batches a day (about 20%), or some 30 minutes of standard-model calls; Liquid would spare about 22%, or
33 minutes. The wait from news to alert barely changes: much of the time one triage batch is needed anyway, and
an analysis still waits for the standard models to research, write and review (a successful one runs about
five minutes). Standard models rarely retry on the quick steps: 18 triage batches of 12 took 18.3 seconds on
average with no retry, and 362 weighings against the plan took 4.1 seconds with no retry. Retries gather in the
writing of full analyses, where every 100 first calls bring about 30 rewrites or completions of 34.9 seconds
each, and no decision model can take that step. A decision model answers in about 0.08 to 0.2 seconds and does
not retry.

### News replay and calibration

Open **Models → News replay and calibration**. To see why a use did little, open **Current status by use**
and expand **Activation requirements and reasons for skips** alongside the current model's last seven days
of live decisions. Replays count separately and leave news status, analyses, plans and orders untouched.

1. **Preview samples** for a decision model, use and time window. You can select the last 7, 30 or 90 days
   or all history. The default is 30 days and 300 samples, with a limit from 20 to 1,000. **Preview
   samples and cost** reads the local archive without a key. Check the number of new samples, call ceiling
   and estimated cost. A small run can still incur charges.
2. **Start a replay** after you enable decision models, configure the selected provider's key and check
   the responsible role's permission. You can test another model while keeping the live selection. Confirm
   the transfer and possible charges within ten minutes. Each preview works once. **Replay history** shows
   progress and lets you cancel or pick up a review. Restarting interrupts a run without resending
   requests.
3. **Review** the results. Screening uses the saved standard-model triage score. For the other three uses,
   choose a review mode below. The reviewer sees the evidence available at the time, including the earlier
   report actually selected for a retelling. The decision model's answer stays hidden. Review proposed
   shortcuts alongside controls to check both kinds of decisions.
4. **Activate or roll back** through the report. Passing alone changes nothing. Select the same live model
   on the Models page, check that the relevant prompts are built in, then choose **Activate** in the
   report. Review affected disclosure pre-authorizations before switching models. **View active report →
   Return to trial mode** withdraws just that use. Eligible live calls can still cost money in trial. A
   report cannot qualify different rules or cutoffs. Switching models, disabling decision models or
   withdrawing a use or role permission retires local approval. Returning to an earlier setting requires
   activating a qualifying report again.

**Who reviews the evidence**

| Mode | What you review | Can qualify for activation |
| --- | --- | --- |
| AI with human spot checks (default) | All disagreements, inconclusive or missing answers, and any shortcut both reviewers oppose. Also check a random 10% of the remaining agreements, rounded up, with at least 10 checks or all if fewer | Yes, after the required human checks |
| Automated blind AI review | No human checks. Two models review each case independently. Only two explicit approvals count as allowing a shortcut. Disagreement or uncertainty counts against it | Yes, after a pass |
| Manual | Every case needing a label. The review sends no material to a standard model | Yes |

Automated review requires two valid replies for every case still awaiting review. If a call fails,
preview and confirm another review. Valid replies can be reused when the routes and evidence match.
The dashboard also checks older automated diagnostics against the same criteria. If the latest report
qualifies, you can choose **Activate** directly.

Human judgments take precedence and stay on file when you switch modes. **Cannot tell** counts as
disallowing the shortcut. In mixed mode, if a human check overturns an agreement between the two
models, all remaining cases in that review go to a person.

**Passing criteria.** The report shows what is still needed. Screening uses a single batch. For the other three uses, completed eligible batches can contribute
across time windows for the same decision model, use and version of the evidence and grading rules.
Each story counts once. Finish all required reviews. At least 98% of eligible samples must have usable
answers, excluding observation-only cases. An unavailable answer cannot count as a valid decision to
keep the usual workflow. The preview fixes the cutoffs for that model and use. Combinations without
built-in cutoffs test Jev's values.

A run normally stops when confirmed errors exceed the limit. Screening stops at the first missed
important story. For the other three uses, continuing for diagnosis can incur further charges. It leaves the error on the record.

| Use | When the model proposes a shortcut | Additional requirements across eligible samples |
| --- | --- | --- |
| Noise screen | Estimated importance ≤ 1.5 and, for every company, combined probability of being the subject or affected ≤ 0.2 (0.4 for Liquid `d1.3-ultra`) | At least 200 valid answers, including at least 150 stories at or above the standard triage threshold. Propose setting aside at least 20 stories and miss no important story |
| Retelling check | Total match probability in a batch ≥ 0.6 and probability of restatement for the chosen report ≥ 0.9 | At least 100 proposed skips. Verify the selected pairs with no mistaken events or missed material developments |
| Reuse research | Probability the memo covers all new claims ≥ 0.9 | At least 100 proposed reuses with no missed facts requiring research |
| Fast-track disclosures | Probability ≥ 0.9 and confidence ≥ 0.8 | At least 50 proposed fast tracks with no pending event. At most 10% may be unnecessary |

Skipping work can hide facts, so the sample must contain no such errors. An extra full analysis costs time,
which allows some tolerance. A clean sample still leaves uncertainty. In the separate 10 December check
drawn from historical links, Jev skipped one of 29 pairs with a material development.

**How sampling works.** The window uses local receipt of the scored version. Sampling excludes duplicate
stories across overlapping windows for the same evaluation. The replay reconstructs a single story using
today's watchlist, company names and settings. Exact historical queue batches and triage times are unavailable.

- Screening excludes rule-filtered items, stories a decision model set aside and those without a standard
  score. It reserves about 60% of places for stories at or above today's importance threshold (60 by default)
  when available. The resulting shortcut share cannot predict routine call savings directly.
- The other uses sample fresh, material reports. Retelling checks compare up to 90 reports from the previous
  72 hours with evidence of prior handling. Batches of 15 plus one comparison on a match take at most
  seven decision-model calls per case. Reuse requires complete evidence from the previous review
  of that stock, subject to the original memo's age and reuse limits. Fast tracks require news published after the plan.
  If the plan has checkpoints, each must have a distinct ID and a record showing it was completed or
  skipped before publication. Missing or ambiguous evidence makes the case observation only.

**Cost and privacy.** The replay sends the selected decision model news excerpts, company information
or the last review time. Research reuse adds the memo time, verified findings and sources, unverified
items and prior analyst claims. Free text may contain personal information. The dashboard keeps the
report, evidence and judgments locally. It sends no account, position or order fields.

AI review has its own preview and confirmation. Check the two models and potential charges
before sending evidence. Each reviewer receives only the title and evidence in a fresh
session. Neither sees labels or the other's answer. Each gets one request per case without tools, web
search or a retry by the dashboard. Both require the relevant built-in prompts and role permissions.

Choose both reviewers in the **Independent blind review of historical replay** row under
**Models → Tasks & prompts**. They must come from different makers, judged by the model names, and one
effort level serves both.
An empty seat takes the newest Astra or Claude Opus on a verified direct subscription at the standard
tier. If you give one seat to a maker the other would have used, the empty seat takes the other family.
A model you pick yourself may run on a metered line, and the preview says so. Review stops if either
model becomes unavailable, or if its line turns metered after you confirm.

**Models → Usage & performance → Usage and cost** records replay and AI review separately. The AI estimate uses about three
UTF-8 bytes per input token, a budget of 1,024 output tokens per request (2,048 at high effort, 4,096
at very high or maximum) and uncached API prices.
Actual charges depend on provider billing, subscription coverage and usage. Unknown prices, failure
and cancellation can still leave charges.

## Standard models (task assignments)

**When a plan needs a correction.** If the only defects in the first draft are missing exit trigger bases, the original model and effort get one turn to fill just those fields. It may answer “unknown”. The service accepts all values together only after the original full plan check passes. Otherwise it uses the remaining full retry. Writing a structurally valid initial plan still takes at most three attempts. If the independent pre-publication review then calls for a change and no attempts remain, only the affected part gets one additional correction call. Set the service environment variable `ADVISOR_PLAN_BASIS_REPAIR=0` to use whole-plan retries exclusively.

When a review identifies only overlapping or missing outcome conditions for an event, the correction changes only the evidence for the named outcomes of that event. The writer orders the conditions and identifies one remaining outcome; missing evidence is not a match. The whole draft is checked again, including the original counterexamples. After a rejected correction the market loop waits an hour before another routine attempt for that stock. News and reader requests are still processed normally.

OpenCodex tasks are driven by Codex through its Python SDK (`openai-codex`, which brings the `codex` binary
with it; `uv sync` installs both): Codex's agent loop, its web search, and the provider's strict structured
output. Codex runs under a home of its own (`codex/` in the data directory) with opencodex's model list, and
never reads your personal Codex login, settings or plugins. While a model writes, the words show on the
page as they come: in an analysis, a discussion, the assistant, a quick read, a test of a model, the
tidying of a dossier, the search for peers and the drafting of an event checklist.
**Models → Connection → OpenCodex → How models are called** switches to Claude Code, kept to fall back on. That needs
the `claude` CLI, which runs under a profile of its own (`claude-code/` in the data directory) and never
reads your personal Claude Code login, settings, plugins or hooks.

Open **Models → Tasks & prompts** to choose and test models, set reasoning effort and analysis
concurrency, or switch web research on or off. If OpenCodex is unavailable, the dashboard
shows the error. Old direct API settings, including `LLM_BACKEND` and `LLM_API_KEY`, no longer control routing.

| Task | What it does | Chosen automatically when left empty |
| --- | --- | --- |
| Independent blind review of historical replay | Two models each review the evidence after you confirm on the calibration page | Astra 6.3 and Opus 5.6, medium |
| Intraday plans and reviews | Choose within a plan's limits, advise against it, or review a closed trade | Astra 6.3 Fast, low |
| News triage | Is each story relevant, and how much does it matter | Astra 6.3, medium |
| Full analysis | The judgment on material news, unexplained moves, a first look, a manual request | Astra 6.3, high with a medium plan on Codex |
| Scheduled review | A periodic look when nothing has happened | Astra 6.3, high with a medium plan on Codex |
| Draft check | Check whether the proposed steps match the conditions and are feasible | Opus 5.6, medium |
| Web research | Find original sources, check claims and write a sourced memo | Astra 6.3, medium |
| Web reading | Read a page for the researcher and quote the evidence | Opus 5.6, medium. Astra 6.3 uses low |
| Peer comparison | Find listed peers, industry and theme ETFs | Astra 6.3, medium |
| Background tidying | Merge and trim the background notes | Astra 6.3, low |
| Discussion | Explain a passage you marked, answer a question, weigh your view | Opus 5.6, medium |
| Event web checks | Find what was just published behind a stock's own move or a halt | Astra 6.3, low |
| Independent reporting | Check whether two reports independently establish the same event | Astra 6.3, high, bound to the authorization |
| Fast checkpoint | Read fresh evidence for an unsigned event on a separate queue | Astra 6.3, low |
| Find the main earnings call transcript | Look for original sources on the issuer's website on a separate background queue. No verdict | Astra 6.3, low |
| Checkpoint | Assess an event with advance confirmation or investigate an unresolved first reading | Astra 6.3, medium |
| News against the plan | Decide whether a story or a monitoring finding settles an event or calls for fresh analysis | Astra 6.3, medium |
| Brief | Summarize the plan and the latest news when you act | Opus 5.6, medium |
| Allocation | Compare candidates within position and risk limits | Astra 6.3, medium |
| Global assistant | Look up evidence and answer questions across the dashboard | Opus 5.6, high |
| Build disclosure checklist and independent disclosure review | Generate and rehearse the checklist before confirmation. Review the disclosure against the confirmed outcome criteria | Astra 6.3, high |
| Initial disclosure assessment | If a standard model is selected, check the disclosure and cite its wording verbatim | Astra 6.3, low |

**Two tasks take a single model.** The intraday desk and the blind review send one request to the model you
chose, with no tools and no fallback. They refuse combos and automatic routes, because a different model
can answer the next time. **Test** sends each of them a made-up case in the form the real task uses. The
desk waits at most 15 seconds per step, so choose a fast model and a low effort there. A strategy is tied
to the model it was tested with. After you change the intraday model or its effort, backtest the
strategies that use a standard model again before watching them.

The table lists preferred families when available. With automatic effort, Codex asks
`gpt-6.3-astra` for high effort on the judgment and outlook and medium on the plan and its
repairs. Choosing an effort yourself applies it to all three parts. The independent reviewer checks each confirmed outcome.
A positive finding requires a verified source, a document within the deadline and verbatim evidence for one established outcome.

Before publication, the dashboard checks how each step would actually trigger. Price alone
cannot establish a pullback after a rally, a specific lot or a restricted buying window.
A review level lets Advisor check these facts first. A proposed split can use a stated share
of the holding at that point. An unspecified denominator or a particular lot leaves the level
for observation only. Approving a split opens a separate order preview.
The allocation across buys does not determine which shares a stop sells. If a sale is limited
to a particular lot, the writer checks both the stop and the judgment's invalidation price
so the latter cannot recreate a stop that was removed. The reviewer compares prices with the
cost per share, which is left blank when unknown.
An explicit empty list of buys keeps a suggested price band for reference. When the high end of
a one-week event range reaches ten times its low end, the writer must recheck the units and
decimal point before the range goes into an option comparison.

**Web research.** The researcher checks the questions that could change the judgment, within a time
limit, and gives the analyst a sourced memo. If research is cut short, any retained results or notes
are marked as unverified leads. The analyst is asked to flag consequential claims it could not verify.
If there is nothing to hand on, it works from the supplied material. The dashboard can reuse a recent
memo for the same stock when the decision model's research reuse is running, the analyst and research
prompts are built in, and the memo's verified findings cover the new claims. The advisory says when
the memo was reused.

**The shape of an answer.** Every task's answer has to fit the structure the dashboard asks for. Called
through Codex, the structure goes to the provider as a strict response format, so the model can write
nothing else, and the dashboard checks the answer again. A strict format cannot express everything: an
object with no fields of its own makes the provider turn the whole request away (HTTP 400) before the
model runs. Every structure the dashboard asks for is one it takes (a test says so), and one that is not
is asked for in the prompt instead of being sent. Called
through Claude Code, it is checked there first, and Claude Code's own way with an answer that fails is to
have the model write the whole of it again in the same conversation: for a full analysis, three to six
minutes more. About three first answers in ten fail that check, and for the way they are written, not
for what they say: a nested part handed over as its JSON text, a list of conditions left out where an
empty one was meant, or one field missing. So the step that only answers, and looks nothing up, lets
Claude Code check once. An answer that fails ends the run and is read by the dashboard as it stands: the
two slips that need no guessing (a part written as its JSON text is that part; a list of conditions
left out means none) are put right, the full rules are applied, and only an answer that still does not
hold is asked for again from the start, three times at most, with the research and the advisors'
opinions passed along. Measured over twelve full analyses: 103 seconds on average and 172 at worst,
against about three minutes and more than seven before. A run that stopped at its first answer reports
no count of what the model wrote, so the tokens recorded for it are only what it read: too few. Steps
that looked things up (web research, the assistant) keep Claude Code's own retries, so nothing is looked
up twice. The vendors' strict structured output, which lets a model write nothing but the structure,
is not to be had through Claude Code yet: it does not switch it on for its answer tool.

**An analysis is written in three parts.** The judgment comes first, with the facts and source marks.
The operating plan and the long-term view with background notes then run in parallel. Both receive the
judgment, the research memo and any advice already obtained. Only the opening judgment can ask advisors.
Each part has its own output structure, sized to fit provider limits, and can be retried on its own.
The built-in prompt gives each writer shared guidance and the instructions for that part. It asks
the later writers to keep the judgment and its source numbering intact.

While researching, the model searches with the search of the harness (under Codex, the model vendor's own
web search tool, which may open a result on the vendor's side; under Claude Code, its search tool), and
the pages the researcher asks for are read by this service
itself: it fetches the page and puts it, with the researcher's question, to the web-reading model, which
answers and quotes under the prompt kept here. Claude Code's own page tool is not used: its prompt can
be neither seen nor changed, and it allows no quotation over 125 characters, which the quoted passages
on the stock page need. Only public web pages on the standard ports are fetched, under an honest
User-Agent; every redirect is checked again, and an address on this machine or a private network is
never fetched. A page behind a login or a paywall, a site that refuses automated readers, a PDF and a
page drawn by scripts cannot be read: the researcher is told why and looks elsewhere. One research run
reads at most twelve pages, and the tokens each costs are counted in that advisory.

**Advisors.** On opencodex, full analysis, scheduled review and the global assistant may ask stronger
models for their view before concluding (by default the flagship of each provider on offer, e.g.
`anthropic/claude-opus-5-6` and `gpt-6.3-astra`). How readily is set by "When to consult", which has
three levels:
- **On hard cases only**: when the principal question is itself hard to judge (conflicting evidence, two
  defensible conclusions, a costly mistake). In practice this level hardly ever asks: a model seldom
  finds a case too hard for itself.
- **On the weighty calls** (default): the prompt calls for one advisor on a change of stance, a new
  trade recommendation for a verified holding, or a new buy or sell with conviction below 60. It
  calls for two, if available, on a reversal, a key conflict in the evidence, or a make-or-break event.
  An unreadable account does not establish a holding. A recommendation carried forward on the same
  evidence, or a wording or format correction, does not call for another consultation.
- **Every time**: every analysis and review is put to the advisors first. The most careful, and the
  slowest and most costly.

The level applies to analyses and reviews; the assistant always keeps to hard cases. It is a request
written into the prompt: whether to ask stays the judging model's own decision, and the system never
asks on its behalf. The model writes the question as a self-contained brief and may put it to several
advisors at once; an advisor answers from that brief alone, has no tools, and only advises: the
conclusion stays with the model that asked. A consultation adds a few minutes to that analysis. The
stock page and assistant conversation show who was asked, what, and what they said; the **Models**
page says how many of the last 30 days' analyses consulted an advisor and which was the latest
(counted from the advisories on file, so a restart forgets nothing). Choose the level and the
advisors, set their reasoning effort or switch them off in **Models → Tasks & prompts**. An empty
selection uses the automatic choices. The judging model is excluded from its advisor list, including
known combos that start with it and Fast aliases. Only these three tasks can consult advisors.

**Prompts.** Each kind of work is told a system prompt before it is shown any material: one each for
triage, the analyst (a full analysis and a scheduled review share it), web research, the advisors,
web reading, discussion, checkpoints, weighing news against a plan, background tidying and the global assistant; no kind of work runs under a prompt kept
anywhere else. Open any
of them from the task table on the Models page to read it in full and change it in place, up to 60,000
characters. The prompts are written in English whichever language the interface is in. After its prompt
each task is told to think and search the web in English, and to write what you read in the language you
chose, keeping the schema's fixed values, quotations and an event carried over unchanged as they are (the
Models page shows that note with the prompt). What an advisor is asked and what it answers are shown to
you too, so both are in your language. Work that no page shows, such as the research memo and web
reading, is in English throughout. What you add to a prompt may be in either language. A version that
only adds text before or after the built-in wording keeps following that wording: when a later release
improves it, what you added is carried over. For a split analysis those additions surround the shared
and per-part instructions. A rewrite of the built-in text is sent in full to every part, and when the
built-in wording moves on the page says so and shows what changed. You
can put the built-in wording back at any time and see how yours differs from it; a change applies from
the next call and leaves advisories already written alone. A prompt asks, it does not guarantee: the
position cap, the stop, the checking of source marks and every other rule still run after the model has
answered, and no wording gets around them. The other way round, the source marks, quoted passages and
plan on the stock page are written to conventions the analyst's prompt sets out, so removing those
makes them worse or makes them disappear; an editor says so when something else leans on its prompt.

**Automatic and manual routing.** Automatic selection prefers direct OpenAI and Anthropic
subscriptions, standard tier first. Automatic advisors prefer Opus 5.6 and Astra 6.3, excluding
the current writer. Older proxies and local installations can still use direct models. A combo or
a route identified as metered requires a manual choice. The dashboard matches the task's preferred family,
ignoring the provider prefix and the `--fast` suffix for that match. The actual request keeps its
chosen route and tier. If no preferred family matches, it uses the first eligible model and shows
the reason. A manual choice uses the name you enter, including a combo or a model outside the list.

The task table shows the assigned route, the effort in use and any fallback reason. Allowed efforts
depend on the model and harness. For example, Codex accepts `none` for Luna and falls back to `low`
if an older setting requests it on an unsupported route. An unsupported `xhigh` falls back to
`high`. For supported GPT-6 models under Codex, the dashboard requests low verbosity for short
tasks such as triage and page reading, and medium verbosity for the others. The structure check still applies.

Tasks run in separate lanes. News is triaged in parallel batches, several stocks can be analysed at
once, and background tidying has its own lane. Each advisory shows its model, elapsed time and
recorded tokens.

### Comparing saved answers before changing a prompt or model

Developers can compare two sets of answers to six fictional cases offline. From a synced checkout, run

```sh
uv run --offline --no-sync python tests/support/promptcheck.py --cases
uv run --offline --no-sync python tests/support/promptcheck.py --example
uv run --offline --no-sync python tests/support/promptcheck.py ../before.json ../after.json
```

`--cases` prints the inputs. `--example` prints a hand-written answer file for testing the format.
For each version, keep the input fingerprint (`suite`), label `version` with the model, prompt revision
and rules revision, and fill `answers` by case ID from independently saved outputs. Use `null` for no
answer. Keep files outside the repository and use only these fictional inputs. Running a model
requires separate permission. This script never calls one or changes any settings.

- Three `gate` answers (`Bearing`) should flag a new default for review and ignore a repeat and an
  unrelated namesake. `miss` means dismissing the default.
- Two `checkpoint` answers (`Verdict`) should leave a rumor unclear and recognize the announced
  opening. Both the stated answer and the result computed from ordered checks count.
- One `analysis` excerpt (`Finding`) must quote the supplied memo at the right source. The test
  cannot verify the underlying fact or grade an entire analysis.

Read `regressions` (pass to fail) and `improvements` alongside individual results. Each denominator
includes invalid answers and missing answers (`no_answer`, including omitted IDs listed in `omitted`).
A mismatched suite, duplicate key or unknown case stops the comparison. A valid report exits
successfully even with regressions. Review them before switching. Example scores measure only
the fixture, and these cases cannot estimate live error rates.

### Fallback models

In **Models → Tasks & prompts**, choose automatic fallback, a particular model, or off for each
standard task. **An automatic retry sends that step's material to another provider.** This can include
account and holding details, the current plan or a question you asked. Only a verified standard-tier
OpenAI or Anthropic subscription qualifies as an automatic fallback. Without one from a separate
provider, that step has no automatic retry.

Automatic fallback is on by default for triage, peer comparison, analysis, scheduled review, web
research, page reading, event web checks, background tidying, discussion, draft checks, briefs,
allocation and the assistant. News checks against a plan, all three checkpoint tasks, disclosure
checklists and judgments, and checks of independent reporting start without a fallback.
Signed evidence bundles keep the exact models confirmed at rehearsal. Intraday and historical
calibration use separate routes.

**When upgrading**, existing named choices stay in place. Earlier versions stored no distinction
between an unset fallback and one switched off. Both inherit these defaults. Choose off and save to
keep a task on one route. A manually chosen combo can have its own metered legs. The dashboard checks
every leg for separate providers when saving a pair and before switching. Both routes depend on the
same OpenCodex instance and harness.

Set **fallback effort** separately. Leaving the effort automatic uses the task recommendation for
an automatic fallback and the primary step's effort for a named fallback. The dashboard applies the
receiving model's supported levels. A correction stays with the writer that produced the draft.

If the primary times out, is overloaded or fails to run, the fallback tries that step once. Completed
research is reused. Cancellation, a policy refusal and a rejected judgment do not trigger a switch.
The next task starts with its primary again. Usage records keep both attempts and the reason for
switching. This includes model judgments on checkpoints, where the same advance confirmation and
trading settings apply. Decision models, consultations and order submissions keep their own rules.

**News triage** has a separate 45-second budget per batch, adjustable in advanced settings. With a
fallback, the primary gets up to 30 seconds by default. The remaining time covers the fallback and
any formatting correction. Each finished batch goes to the analysis queue as soon as it qualifies.
If both calls fail, the stories stay pending. Retries wait 30, 60, then 120 seconds, up to 180
seconds each. A revised article wakes triage immediately, even when a poll adds no new headlines.
An unchanged copy leaves the queue alone.

A matching headline alone cannot establish a repeat. Within the grouping window the newsroom
compares each headline with the first report, allowing a limited set of paraphrases. It keeps
different dates, people, proposals, directions and amounts apart. New or changed excerpts also get
a separate reading. This conservative comparison can split retellings and cannot verify the facts.
Outside that window, triage can compare an earlier same-title excerpt for the stock. The title
alone never rules out new information.

When a batch omits a number or uses it twice, other unique results still count. The affected story
waits 30 seconds for a separate retry. A second numbering error pauses that version, including
after restart. **News → Incomplete news triage** lists up to ten affected articles across the archive.
Open a headline to check the source, then choose **Retry triage** to requeue that version.
A revision starts fresh. Neither numbering error archives a story.

**Two separate waits.** After a qualifying story enters the analysis queue, the default wait for
further reports is now 90 seconds. Later reports for that stock do not restart the clock. Saved
overrides still apply. An installation with no stored override uses the new default, including
one that used the old 180-second default. A report arriving during analysis can still require a
new check or rewrite.

Before standard triage, advanced setting `triage_wait_seconds` can group routine arrivals for
up to 3 seconds from the first arrival. The default is 0 (off). A full batch of distinct stories,
SEC or RTPR news, protected disclosures, reopened articles, onboarding, due retries and work
already queued bypass this wait. After six productive rounds by default, the scheduler yields
and continues if standard triage can still run. The local batch record counts distinct stories
sent and saved, including verdicts of noise, with a fallback counted in the same batch.

**If standard triage stalls**, Overview shows pending stories, failures, the last result saved
by standard triage and the next scheduled retry when known. Two consecutive entirely failed
rounds and an affected story waiting at least one minute produce one notice. Parallel batches
form one round. Partial success, idle time and the optional noise screen cannot establish a
total failure. Recovery requires a saved standard verdict and no failed versions still pending. It
is written to the activity log without a notice, as it asks nothing of you. The notice is recorded
once across restarts. External delivery follows the usual quiet hours and channel settings.

**Manual combos and metered billing.** Only set this up if you want an API charge when a subscription
runs out. The dashboard reads the combo you configure in OpenCodex.

```bash
echo '[{"provider":"anthropic","model":"claude-opus-5-5"},
       {"provider":"anthropic-apikey","model":"claude-opus-5-5","metered":true}]' \
  | ocx combo set claude-opus-5-5 --targets-file - \
      --quota-only-fallback on --preserve-fallback-model on --allow-metered-targets on
```

`--quota-only-fallback` moves on only when the subscription's quota is really spent (a passing fault
costs nothing on the API), `--preserve-fallback-model` changes the line and never the model, and
`--allow-metered-targets` is your explicit consent to the line that is paid for by use.
To choose a combo by hand, type its name (`combo/claude-opus-5-5`). Under each model, the task table on the
Models page says which lines its calls go through in order and which of them is paid for by use, and it
says so too when a model chosen by hand has no fallback although a combo of yours begins with it.
Advisors may be combos too when models are driven through Codex: pick `combo/claude-fable-5-2` for the
standard tier or `combo/claude-fable-5-2--fast` for the fast one. Each consultation is a request of its
own, outside the run. Through Claude Code an advisor is consulted on the model itself, never through a
combo, because there it shares the run, opencodex follows one combo within a run, and with the judging
model and an advisor both on combos the run cannot go on once the advisor has answered.

## Usage and cost

Open **Models → Usage & performance → Analysis timing** to see analyses queued in the last 30 days in the current market
data mode. Select a trigger to see its unfinished jobs, attempts, failures and total measured model
time. The failure rate uses attempts with a known success or failure, including unsuccessful attempts
that will retry. News latency runs from the earliest linked news ingestion to the first associated
alert broadcast to the dashboard. Each job contributes at most one alert latency. Rates and
percentiles appear once the selected group has 30 live-data jobs with the corresponding observations.
A model timeout ends the local wait. Remote work and charges can still be unknown.

Open **Models → Usage & performance → Usage and cost** to see the past 24 hours, 7, 30 or 90 days. The chart and table show
calls, tokens, estimated cost and errors by model or task. Advisor usage is counted under the advisor's
model and the task that consulted it. Decision models are listed by use where recorded.

Expand **Costs by analysis trigger and outcome** for calls that ended in the selected period.
The latest 20 linked analyses and each stock's analysis show all retained attempts, including retries
outside the period, with the last attempt broken out. These details already count in the chart for
their respective dates. Calls from other tasks and older calls without exact job and attempt IDs
remain unlinked. Missing usage and unpriced tokens are shown separately and excluded from the estimate.

Under **Settings → Analysis & plans → Alert rules**, set **Daily model budget (USD)** to receive
one reminder per New York calendar day when known usage across all models reaches that amount
at API list prices. Zero (the default) turns it off. The service checks about once a minute while
running. Restarting does not repeat that day's reminder. Normal delivery rules apply. By default the reminder changes nothing. On Models you can also set the budget and choose **Pause routine analyses at the budget**. Calls with incomplete pricing are counted separately. Only known costs count.
Automatic initial, scheduled and anomaly analyses then wait in the queue until midnight ET.
An initial review carrying fresh material news from backfill proceeds. A review that takes in important news and fails keeps its usual retry schedule.
Running analyses, news and filing monitors, material news analyses, price checks, stop alerts,
and checks and submissions for confirmed orders continue. A manual request gets a warning first.
The daily analysis count limit stays the same.

The estimate uses API list prices for comparison, including on subscriptions. Check your provider’s bill for actual charges. When OpenCodex
provides request details, the dashboard reads the serving model, channel and speed tier from its logs,
including for manually selected combos. The details can arrive after the call. Usage that cannot be
priced stays in the token counts, including calls that requested Fast when the applied tier is unknown.
Pricing uses the cache retention and context tier when known.
Unreported cache usage is estimated at the ordinary input rate, and writes without a reported duration
use the short retention rate, such as 30 minutes for supported OpenAI models or five minutes for
Anthropic. Older aggregate records use a short-context estimate where a price can be calculated.

Expand **Cache and request metrics** to inspect model, task and request configuration, including the
requested effort and verbosity, search and attachment flags, and fingerprints of the prompt, tools and
schema. Coverage is the fraction of requests with observed cache data. A call with only a single
aggregate record counts once. Each token read or write rate uses the total input of requests that reported that
metric. Synthetic zeroes and unknowns are excluded from those rates. First and follow-up requests of
a call have separate read rates. The distributions show P50, P90 and P95 for observed whole calls:
time to first recorded output, total elapsed time, and output and reasoning tokens. History without
these observations still appears in the usage ledger. Repeat page reads use a fingerprint of the
page address and the text actually sent to the model, excluding the question. The rate counts reads
after the first of each fingerprint as a share of fingerprinted reading calls in the period. The
usage ledger keeps only the fingerprint for this measure.

The **Models** page shows the state of opencodex, the models on offer, each task's model and prompt, and
the way into its dashboard, and switches between two ways of using it:

- **This machine's opencodex** (default): the one you installed and logged in; its port is
  looked up automatically.
- **The dashboard's own instance**: started and stopped by the service, with a private home
  (`opencodex/home/` in the data directory, also its `HOME`), its own port (10190 by default) and its own
  accounts, so it cannot change the opencodex, Codex or Claude Code configuration already on the machine.
  On a machine without opencodex, install a copy for the service alone:

  ```bash
  uv run advisor opencodex install        # needs Node 18+; goes to opencodex/runtime/ in the data directory
  uv run advisor opencodex login codex    # anything else is passed to that instance's own ocx command
  ```

opencodex's dashboard forbids being framed (`X-Frame-Options: DENY`) and listens on loopback only. Those
are its own safeguards, so the Models page links to it instead of embedding it. When you reach this
dashboard from another device, open an SSH tunnel first (`ssh -L 10101:127.0.0.1:10101 user@host`).

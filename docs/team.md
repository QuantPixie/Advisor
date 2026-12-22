# The team

Languages: [English](team.md) | [中文](zh/team.md)　·　[Back to the README](../README.md)

For [Event Sniper](event-sniper.md), the planner proposes sources, the researcher screens leads and runs web checks, and confirmed findings are checked against the plan. The assistant can draft a monitor for you to apply. Only a separate signature lets the trader evaluate evidence for a specific order.

The Team page shows each role's event figures for today. The research specialist has event monitors, findings, today's web checks and source problems. The plan specialist has event conclusions and plans moved to their next step. The trader has signed disclosure authorizations, and you have what needs your decision.

The dashboard is organised as a small investment team. Each role owns one part of the work, reads
what that part needs, and has a fixed say over orders. The roles describe how the service already
works; none of them can do more than the rules allow, and the decision on orders stays with you.
The Team page in the navigation shows all of it live.

## Who does what

| Role | What it does | What it reads | Orders |
| --- | --- | --- | --- |
| Lead assistant | Answers your questions, sees what every role is doing, drafts changes to settings, prompts, the watchlist and fresh analyses as proposals | Everything the dashboard holds | None. It cannot change the trading switches, credentials or authorisations in force; a proposal takes effect only when you click Apply |
| Research specialist | Collects news and filings, filters noise, merges retellings, checks the web when an analysis needs it | News feeds, SEC filings, public web pages | None |
| Plan specialist | Writes the plan: key events, the ways each can go and how likely, and what to do in each case | All news, prices, options, financials, the background file, your holdings | None. Prices, position ceilings and the risk budget come from the rules |
| Trader (agent, beta) | Assesses disclosures with independent review and screens or reviews intraday trades | Named disclosures, prices, intraday evidence and executions | The desk requires your approval for each disclosure order, intraday plan or independently authorised strategy |
| You | Confirm plans, pre-authorize orders for steps or disclosures, or confirm an order after receiving an alert | Everything | The only one who can authorise an order. By default you carry orders out yourself |

```mermaid
flowchart LR
    SRC["News, SEC, prices, account"] --> Q{{"⚡ Decision model<br/>noise screen, retelling check"}}
    Q -. "sure: noise or a retelling" .-> LOG["Recorded only"]
    Q -- "otherwise" --> R["Research specialist<br/>standard model: triage, research"]
    Q -. "sure: a clear new disclosure" .-> P
    R -- "beyond the plan" --> P["Plan specialist<br/>standard model: weighing, analysis"]
    R -- "unrelated or already covered" --> LOG
    P -- "draft plan" --> U["You"]
    U -- "confirm orders or pre-authorize" --> FILE[("Plans and confirmed orders")]
    FILE --> U
    FILE --> T{{"Trader (beta)<br/>initial assessment and independent review"}}
    U -- "one click" --> D["Order desk"]
    T -- "confirmed orders only" --> D
    D --> B["Broker"]
    L["Lead assistant"] -. "proposals" .-> U
```

The hexagons are where a **decision model** answers first: a fast model that only answers
multiple-choice questions and makes no trading decision for you. A confident answer skips a step; anything
else goes to the role's **standard model**, a large model that writes. Which decision model, and each of its
uses, is set on the Models page ([Models](models.md#decision-models)).

## What sets each role to work

| What happens | Who takes it | What follows | Can it lead to an order |
| --- | --- | --- | --- |
| A stock is added to the watchlist | Plan specialist | The first plan | No |
| Material news or a filing | Research specialist | Noise is filtered and retellings merged, then the story is weighed against the plan: unrelated news is only recorded; an outcome moves the plan on; anything the plan did not foresee goes to the plan specialist | No: an outcome read off the news never sends an order confirmed in advance |
| Routine review, unusual price action, a plan step triggering, a discussion, a manual request | Plan specialist | A fresh analysis | No |
| An event the plan waits for reaches its date | Plan specialist | An indicator or the model says which outcome came | Only with "a model's judgment may send an order confirmed in advance" on |
| A scheduled disclosure review falls due or missing material arrives | Plan specialist | Check the issuer, reporting period, original wording and calculations. Keep the result and gaps with the event | No. This review cannot submit or replay an order |
| The price reaches a line of the plan | The rules | The step comes due | An order approved in advance is checked against the account and sent; otherwise you are alerted |
| A disclosure or press-release headline named in the pre-authorization is published | Trader | Makes an initial assessment using the checklist while a standard model reviews the disclosure independently | The desk submits the confirmed limit order for the outcome if the disclosure meets the trigger and assessment rules |
| The [intraday desk](intraday.md) identifies an opportunity | Trader | Screens the signal and shows a plan | Each plan needs approval unless covered by your signed rules-only strategy |
| An approved intraday plan reaches its deadline | You authorise, the desk checks | Rechecks terms, original receipts and positions | Only that plan's entry, cancellation and exit of incremental shares |
| An approved [parallel strategy](intraday.md#parallel-strategies) reaches its deadline | You approve each strategy, the desk checks | Rechecks version, opportunity, funds, rank, holdings and receipts | Only approved slices, cancellations of remainders and one final market exit |
| You ask the assistant | Lead assistant | It looks things up, answers, or drafts a proposal | No |

## Who carries orders out

Three levels, each switched on by you in Settings → Access and orders:

1. **Remind me, I act myself** (the default). You are alerted when a step comes due; the step opens on its drafted order, which you check and confirm.
2. **Approved in advance.** You confirm an order for one step of a plan beforehand; when the step comes due it is checked against the account as it is then and sent once.
3. **Agent trader (beta).** Draft Event Sniper orders on the stock's plan, then confirm the pre-authorization yourself. The assessment model is the decision model selected on the Models page by default, or a standard model through OpenCodex. A company 8-K, an SEC civil litigation release or a separately enabled RTPR press-release headline requires agreement between the initial assessment and independent review. Changing the assessment model or decision model voids the affected pre-authorizations. See [Event Sniper](orders.md#event-sniper).

When you act yourself, **Quick brief** on the Team page has a small model sum up one stock in a few
lines: what is new, which step or event of the plan it touches, and what the plan asks of you now.
It is worded from the plan in force and the latest material stories, is not kept, and changes
nothing.

## What each role is told, and what it may do

Every role but you has a **shared prompt**: a short paragraph put before the prompt of each of its
tasks, saying where it sits in the team and the ground rules it shares. Open it from the role's card
(Shared prompt) or on the Models page, and reword it like any other prompt; each task's own prompt
still governs that task.

Each role also has **switches** on its card, saved as soon as they change. They only ever narrow
what its tasks may do:

| Switch | Roles | Switched off |
| --- | --- | --- |
| Web research | Global assistant, research specialist, plan specialist | The role's tasks no longer search or read the web. The research before an analysis is the research specialist's work, so switching its web off stops that research as well |
| Consult advisors | Global assistant, plan specialist | Hard cases are no longer put to the stronger advisor models |
| Use decision models | Research specialist, plan specialist, trader | Every decision-model use of the role stops, and those steps are done by standard models only. For the trader using a decision model to assess disclosures, the affected Event Sniper authorizations are voided and you are notified |

Which model each task uses stays on the Models page, task by task; a role has no model of its own.
Orders are not a role's switch: they are decided by what you confirm.

## Checking the team's work

The last card of the Team page counts a week of what is on file: where the news went, how many
analyses each trigger asked for and wrote, the median time from a story to its alert, how often initial assessments, independent reviews and shadow assessments of disclosures agreed, how approvals in advance ended,
and how each decision-model use answered. It is the place to look for misses, false triggers and delays before
changing a rule or a judge.

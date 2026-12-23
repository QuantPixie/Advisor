# From news to a plan

Languages: [English](workflow.md) · [中文](zh/workflow.md) · [README](../README.md)

## Start with the next action

News, reports and filings supply information. New facts, a price crossing a level or a scheduled check can create an event. The plan lists possible outcomes and the action each would call for. Open the same action card from Overview, the stock or an alert. Deal with due steps first, then arrange what can be decided early.

| Situation | What to review now | What follows |
| --- | --- | --- |
| A step is due | Confirm the prepared order, or adjust price and size and check it again | Follow the broker receipt through to the fill |
| You know what to do at a future price or outcome | Confirm that action in advance or retain the decision | At the trigger the desk checks the account and quotes again |
| A particular disclosure must establish the outcome | Check the source, required evidence and limit for each outcome | Only a qualifying finding advances to order checks |
| An event has a supported recommendation | Review its effect, then apply the recommendation or correct the outcome | Only the plan changes. An order requires separate confirmation |
| A position reaches a review price | Check the proposed sale, remaining shares and projected core holding | Approving a split opens an order preview. Decide separately whether to send |

**Start with What to do now.** A reminder identifies a step in a particular plan. An actionable reminder can open its card on a visible, idle dashboard. When you are filling in a form or have another dialog open, select **Open action card** on the notification when ready. Mute, quiet hours and urgent exceptions still apply. If the plan changed, choose again from the current plan.

- **Send now.** The card checks the draft against the current account. Select **Confirm and send** to accept it. Changing any terms or letting a check expire requires a fresh check. Use **Draft an order now** for a separate ticket. If the broker requests approval in its app, complete that request and wait for the receipt.
- **Decide now for a future event.** Confirm a price trigger or a scheduled indicator check in advance. A model verdict requires separate permission to trigger orders. When a specific filing applies, review the prefilled source and limits, select **Rehearse and review orders**, then confirm. For periodic reports the initial reading may send the order before independent review, unless you sign for **Submit once both agree**. You decide how to handle a disagreement. Current reports require both readings to agree.
- **Evidence still unclear.** Open **Under review** on Overview for the gap and the next check. Established outcomes lead to their actions without an extra acknowledgement. Manually overriding an outcome voids unused approvals for that event.
- **Check the reason and the stop.** The card shows the step’s rationale, the level that would invalidate the thesis when available, and how the stop works. A reminder alone sends no order. Check the preview for an attached stop, and check advance approvals and working broker orders separately.
- **If you handled the step yourself**, choose **I dealt with it myself**. This and **Decline this step** void unused advance approvals for that step. The receipt identifies the step and how many approvals were voided. **Back to waiting** restores tracking only. Approve again if needed. Orders already in progress may still fill. Check receipts and request any cancellation separately.
- **Decline or defer.** **Decline this step** skips the step in the plan. **Just remind me at this price** keeps the step and leaves it out of advance prompts and batches in this browser for this plan. You can revisit it on the card. It still shows up when due. Closing the card leaves the plan unchanged.

Review standing orders and filing monitors on the card. Revoking unused approval and cancelling a working broker order are separate actions. See [orders](orders.md).

## Reviewing an event after publication

A release and the decision about it can have different dates. The event card shows the review time in New York, the reporting issuer and the fiscal quarter when known. A supplier's results can answer a question on its customer's plan. Expand the evidence to check the original links, quotes, available figures and omissions.

The service reads active plans on startup, including unanswered events and earlier inconclusive results. It uses explicit review times in older instructions where unambiguous. A date for publication alone does not establish that the report is out. For some undated events it looks for a matching disclosure. A closing-price question needs a bar for the specified session. A transcript that ends early cannot establish that management said nothing on a subject.

Advisor checks for materials in the 24 hours before eligible earnings reviews. The card distinguishes planned sources from documents already obtained. Depending on configuration, these can include SEC filings and exhibits, supported investor relations sites, full news articles and transcripts. Calendar estimates help prepare for undated events. An actual release starts the decision process. Plans can share documents while keeping their own criteria. If a criterion requires management's answer in the main call's Q&A, a prepared script, analyst question or later analyst session cannot establish it.

When Q&A is missing, Advisor can check a public English transcript under the [source and access rules](sources.md). It matches the company, quarter, date, introduction and closing, and checks each exchange for a management answer. The card labels third-party material with its source, session and number of exchanges. Expand Evidence for the quoted speakers and their words. A separate analyst call stays separate even on the same date.

Findings based on this third-party transcript wait for your approval. Choosing **Apply recommendation** rechecks the transcript. If the text changes or the call is withdrawn, Advisor retires the recommendation and reopens the review. An unavailable site leaves the plan unchanged. You can always choose **Keep current plan** without waiting on the site. Orders still need separate confirmation.

When management gives separate DRAM and NAND shipment guidance in one answer, Advisor checks the next fiscal quarter, bit shipments, each product's direction and which comparison is explicitly sequential. If the plan allows either a fall in average selling price or a fall in bit shipments, a clear shipment decline can support that recommendation on its own. It says nothing about the price direction. A partial sentence, ambiguous reference or conflicting guidance leaves the finding open. You approve the result. A requested check of an earlier plan cannot change a replacement with different criteria.

When an earnings response mentions a stop and the plan uses a closing stop, Advisor checks every official close of the stock in the plan since that line took effect. The card separates the earnings finding from the stop check. A close before activation does not count. A rebound cannot erase an earlier crossing. During the 72-hour window from the scheduled review, Advisor can supplement the current plan with later closing evidence without rewriting an approved finding.

The action card can show findings and recommendations while order and authorisation checks are still running. Approval controls wait for those checks. An unresolved order holds up actions and leaves the findings visible.

Keep the service running and allow the relevant indicator or model judgment. At the scheduled time, Advisor checks sources in parallel and uses a dedicated queue for checkpoint judgments. A timed-out first judgment gets a longer retry. With missing evidence the service checks about every 30 seconds for ten minutes, every minute for the rest of the first hour, then every ten minutes for up to 72 hours. A new publication can wake a waiting review sooner. Only changed evidence merits another reading, up to six in total. Response times depend on provider caches, limits and model availability. Pending work survives restarts.

An explicit review follows a replacement plan only when the question and evidence criteria still match. Otherwise the original reading remains a separate report. A reader's choice, a signed disclosure, and a confirmed order keep their own rules. A review can update a compatible unsigned branch and notify you. It never sends, repeats or cancels orders. See [data sources](sources.md) for optional inputs and coverage.

An unsigned first reading has three slots, separate from two background slots. Its model gets 20 seconds after evidence gathering. If it times out, a longer reading is eligible five seconds later. Direct price checks and position arithmetic run without a model. Adjust the two checkpoint tasks separately on the Models page. The clocks are scheduling targets. A release, a provider response and a model result can each arrive later.

If an independent disclosure review disagrees with an order's first reading, Advisor checks that order's original receipt, current holdings and quote. It can suggest a correction only after the original can no longer fill. An open order, unverifiable receipt or changed account can block the preview. A correction always needs its own confirmation.

### Actual publication, consecutive quarters and court orders

If a plan explicitly calls for dropping a trial purchase when fund flows cannot be confirmed at the deadline, Advisor checks the original receipt and proposes holding off. The card distinguishes the gap at that time from data obtained later. A missing report does not establish an outflow. Without a timely record, later data cannot establish that a purchase condition was met at the deadline.

When a plan calls for a price check a specified number of calendar days after earnings, Advisor verifies the full release, period and earliest publication first. It looks up the first market session that includes the required minute, taking holidays and short sessions into account. A 50-day intraday average uses the prior 49 consecutive adjusted closes and the price in that minute. Afterward only the last trade in that minute qualifies. The card identifies missing bars, mismatched times and outstanding operating conditions.

For supported two-quarter tests, Advisor matches SEC Company Facts to the issuer, filed reports and corresponding prior periods. Comparisons use unrounded values. Explaining a margin decline still requires explicit management evidence. A fixed fund sample uses the list observed before the first purchase and locked by its first fill. It follows the same holding across plan revisions. A confirmed flat position ends it. Today's constituents cannot reconstruct a missing historical list.

The court reader covers public opinions from the US District Court for Rhode Island. For a model training dispute naming that court and the parties, Advisor can identify one candidate docket in the index and check the order's text, parties and number. An incomplete index, ambiguous caption, motion or unresolved question about an appeal or stay cannot establish that a restriction took effect. An empty result cannot prove the absence of a restriction. Court and filing recommendations require approval.

## Reviewing a price and approving a split

A review level can only start a check. During regular hours a streamed crossing requires at least two batches spanning three seconds. A stream outage leaves the configured refresh rate unchanged. An independent clock checks the plan every 15 seconds. For a question tied to a specific minute, the service uses a fresh price from that minute when available. Otherwise it requests one grouped reading per stock at most during that minute. A closing condition requires that session's close. An unmet daily condition keeps watching. A check at a specified minute requires a fresh price from that minute. Price alone cannot establish an additional condition.

Sometimes a plan leaves what to do at a price to you, as in "At a close of $50 or below, do you exit?" As long as the price and its direction are clear, Advisor checks it for you. When the price is reached you get one alert with the price that was read, your current holding and what each choice leads to. You decide on the action card. A question that needs a holding is not raised while you have no shares. Checks start once you buy. If your holding cannot be read, the alert waits up to three minutes and then says so. Where the plan names other conditions beside the price, Advisor checks the price only. The card and the alert say that the others are yours to check.

Your choice only updates the plan. If you choose to exit or reduce, the card drafts a sell order with the current bid as its limit. The quantity stays blank when it is in any doubt, for example when the plan does not say how much to sell. Nothing is sent until you check and confirm it, and the overview keeps listing it under **Needs attention** until then. If you choose to leave things as they are, Advisor goes on checking and asks again when the price is reached in a later session, at most once per session. A price touched during the session has to leave the level before it can bring the question back, and so does a price with other conditions beside it. An unanswered question is not pushed again. Where the plan names an event that ends the question, Advisor stops checking the price once that event has come, and nothing is left to choose.

Other plans describe a price without an exact test, such as "around $52". Those cannot be checked against quotes, so there may be no alert when the price gets there. The event then reads **Price not checked automatically** and **Watch the price yourself**. Record the outcome on the card once you have seen it. A condition reads the same way when the quotes or closing prices of the source in use [cannot be used for checks](sources.md). While **When the date comes** is set to **Alert ahead; I judge**, so does an undated condition that a price alone would otherwise settle, since the judgment is then yours. Prices that were left to you are still checked and still alert you.

An opening gap uses the previous regular close and the opening price of the first complete minute, with both dates checked against the trading calendar. A fill-dependent trigger requires the original order receipt for this plan and account. A standalone trade at the same price, a different account, or an earlier quote cannot establish it. When an employment report is also required, the service looks for the bulletin available at the triggering close. Missing prerequisites stay visible with a recommendation to wait.

A second level that requires a prior sale in a saved plan follows that condition, even if the summary repeats the price. A check tied to a conditional entry only runs after approval of its branch and stops when the branch ends. Where the plan requires ruling out a separate long-term holding, Advisor checks original buy receipts since activation. Matching the total shares held is insufficient to establish which lot they belong to.

Advisor estimates the split using the plan and total shares held. It accounts for sell orders and short calls and uses the tighter of the resulting free shares and broker availability. Suppose a plan calls for selling 30% and then 43% of the shares held at each level. Starting with 100 shares, the first proposal is for 30. Once the original order fills completely and the account shows 70 shares, the next 43% rounds down to 30 shares. The projected core holding is 40 shares.

Even when both levels are reached at once, only the first proposal is actionable. A partial fill, a missing receipt or an unexpected share count holds up later steps. Skipping a step pauses later sales. The card flags any puts that would no longer match full lots. The equity order leaves options alone. An ambiguous fraction, denominator or condition in an older instruction allows observation only.

**Approve split and preview order** checks the broker again. The proposed day limit is the higher of the trigger and the observed bid. The desk checks again before sending. Changes in account, holdings, availability, orders, quotes, plan or authorizations can invalidate a preview and require a new check. Review levels have no advance order.

## From evidence to a plan

Advisor follows the stocks on your watchlist. On the stock page, **Plan** puts
the current conclusion, chart, price levels and action next to one another.
**Reasons** explains where the analysis came from. The stock's news and past
analyses remain available under **News and history**.

1. **Collect and weigh news.** Advisor groups retellings, scores materiality
   and checks whether new information bears on the current plan. The news
   list records why a story was weighed without a full analysis. A material
   development that can change the plan gets a closer look.
2. **Assemble the evidence.** The service supplies computed measures from
   prices, options and SEC filings. The analyst can use company history,
   reader notes, comparable companies and the market. When web research is
   enabled, look at the sources it found and what it actually read. Review
   the [analysis evidence guide](analysis-evidence.md) for coverage limits.
3. **Check the draft.** Rules can change the suggested stance, cap confidence
   or limit position size. For example, the service combines the model's
   manipulation score with rule-based signals. If the combined score is at
   least 70, a buy recommendation becomes a watch. A holdability grade of E
   also blocks a buy recommendation. Missing market data or a reported history of fewer than 30 trading
   sessions caps conviction at 50 out of 100. Where the plan has a stop, the risk budget caps
   the position: the further the stop, the lower the ceiling.
4. **Review the plan.** Every price level and event has a specific condition.
   A plan can record alternative outcomes and the associated action, or tell
   you to wait. Read the evidence behind the conclusion and check the
   price, quantity and duration of any order before confirming it.

An alert can call your attention to a change. Supported orders still need
your confirmation, at the time you place them or in advance for a particular
eligible step. See [the team](team.md) for who handles each task and
[orders](orders.md) for how the broker is checked.

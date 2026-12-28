# Five-session forecasts and review

[English](relative-outlook.md) · [中文](zh/relative-outlook.md) · [Back to the README](../README.md)

Read three questions separately. How did the stock perform against SPY? How well calibrated was the forecast? What would a reader following the plan have waited for? A stock that gained 2% while SPY gained 3% trailed by one percentage point. An avoid call has the right relative direction in this example, even though a reader in cash would have missed a 2% gain.

## What the report fixes at writing

- **Five-session outlook.** Each new report gives the probability of strictly beating SPY, the central excess estimate and two 80% intervals. Excess is in percentage points and stock return is in percent. The bounds are the 10th and 90th percentiles of terminal returns. A probability of 50% abstains on direction but still contributes to probability and interval scores. Conviction in the advice is separate.
- **Evidence and counterevidence.** The author states what the price reflects, the strongest objection and an observable test with a place to check it. A deadline, a new risk, a specified price or recovery from five-day underperformance against the same peers may prompt a fresh analysis. Select the review button to request one. The reminder, a price crossing or a repeated story cannot settle an event, cancel an order or alter trading authority.
- **Event gap.** For material deals, delayed filings and similar risks, compare resolution, delay and failure. Inspect the conditional downside range against the first tranche and stop. A range of 75–88 can pass both a first entry at 100 and a stop at 90. An execution price is never guaranteed. Older plans show an identified downside range only when a checkpoint supplied it.
- **Timeline.** Read acceptance, first disclosure, collection, queue, start, evidence cutoff, writing, first publication acknowledgement and replacement times in New York time. A trade's own timestamp establishes its session. Unknown times stay unknown. A regular close needs a SIP close field read at least five minutes after the bell or a completed daily bar corroborated by the previous close. The service checks later readings already received from the main quote source before saving. A missing update leaves the current price uncertain.
- **Sources.** The service distinguishes permission to search, attempts, findings and passages checked against original pages. An SEC filing's index, main document and exhibits count as one source. Three verified passages could come from one filing. Reuse, failures and interruptions are identified separately.

The saved report retains the original forecast. Older reports stay unscored where no forecast exists. Corrections, retractions, direction, probabilities, intervals, risks and executable conditions can change the assessment. An evidence update gets no extra vote in the same window and remains eligible in a new one.

## Reading the scores

The [dashboard](dashboard.md) uses writing times over the last 180 days. The [public record](paper-demo.md#public-track-record) has its own clock. Every report remains listed. Compare equal weighting by stock and window, the last and first directional calls and the start of each run. Under equal weighting the reports share a vote, so correct calls may sum to a fraction. The advice proxy treats hold and watch as neutral and reduce and avoid as defensive. Separate neutral, correctly defensive and incorrectly bullish calls among laggards. Stocks that beat SPY on bearish advice appear separately.

**The primary forecast** is the last recorded forecast per stock and starting close, even when it abstains. Selection precedes the return check. Writing times order reports published together. Conflicts at identical publication and writing times are listed separately. The display counts forecasts whose first acknowledgement missed a close. Use the first scheduled NYSE close strictly after the reference time through the close five sessions later, with complete daily bars before today in New York. Dates stay fixed through gaps. Historical reviews, pending receipts, confirmed publications and withdrawals stay separate.

| Measure | Definition and denominator |
| --- | --- |
| Coverage and direction | Coverage is the share of scored windows with a directional forecast. Accuracy also excludes realized ties. Compare unrounded returns. |
| Direction-adjusted excess | For a bullish call take stock return less SPY, for a bearish call reverse the sign. Average each window's worst signed close difference from its starting point to measure adverse movement. |
| Probability and intervals | Brier is the mean squared difference between the probability and the result, one for a strict win and zero otherwise. Lower is better. Check grouped forecasts against observed frequencies, mean absolute error of the central estimate, interval hits and widths. |
| Within-report pairing | Compare advice and forecast on matching materials, trigger and version with a direction on both sides. Sessions 1 and 3 are diagnostics. Session 5 is primary. Few independent observations may remain. |
| Other comparisons | Holding shows maximum closing drawdown. Avoidance and reductions show the opportunity cost of moving to zero-interest cash. A recorded sector benchmark needs matching bars. Check sensitivity to first forecasts, run starts and skipping overlapping periods and repeated documents. |

**Tranche observations** distinguish holders, new investors and remaining entries. For a licensed display with a matching, verified Alpaca SIP source, use raw regular-session minutes from completed sessions in the past 42 calendar days. When available, compare the first complete regular minute's open strictly after confirmation to the same end close, without dividend adjustments. A split, missing data or a hidden replacement can prevent reconstruction. A price touch cannot establish a conditional step's activation. Stop observing at the next report or data cutoff. A stop may terminate the observation or leave sequencing unknown. Look up fills independently in order and execution records.

## Comparing two independent processes

A within-report comparison cannot establish whether a new model beats an earlier one. Run the two processes independently on identical event inputs and preserve both outputs before the returns are known. From the repository root the following offline commands use local files and contact no model or market provider.

```sh
uv run --offline --no-sync python tests/support/outlook_compare.py freeze old.json new.json pair.json
uv run --offline --no-sync python tests/support/outlook_compare.py score pair.json bars.json
```

Each input is an array with the same anonymous `case` identifier per event, `symbol`, `mode` (`live` or `simulated`), `trigger`, `cutoff`, `written` and `material`. Use timestamps with offsets and a fingerprint of the shared inputs, memo and consultations. The old side provides `stance`. The new side provides `prediction` in the order probability percent, lower, central and upper excess, lower and upper stock return. Use a separate run per data mode. Missing sides, different material, invalid timing, different first closes and late locks have exclusion counts. Freezing creates an owner-only file without overwriting. The digest detects accidental changes but cannot independently establish the real time of freezing.

`bars.json` has a capture time in epoch seconds in `asof` and completed daily bars by symbol in `settled`. Each bar contains the New York date, open, high, low and close, optionally followed by volume. Include SPY on the same dates. Keep pending and missing observations and examine the stock, event and starting month breakdowns. Interpret small samples, common sources and overlapping periods cautiously.

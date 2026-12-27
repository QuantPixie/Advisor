# First steps · Approve a plan and check the automatic draft

[中文](zh/first-plan.md) · [Back to the README](../README.md) · [Dashboard guide](dashboard.md)

On **Overview**, choose **Start the walkthrough**. If it is missing, open **Setup guide** in the navigation. On a phone, use the top-left menu. If you're already in the exercise, select the highlighted **+ NVDA**.

The highlight follows the actual controls. It moves after your action takes effect. Select **Exercises** to jump to a task or × to leave. Esc also closes the guide. Changing exercises or starting over resets the page.

The prices and financial results come from NVIDIA's public history. The orders, quantities and choices are practice inputs. They do not represent a past recommendation, holding or fill. **The exercise reads no account, calls no model and sends no orders to a broker.**

## From a pending decision to advance confirmation

1. Select **+ NVDA**. NVIDIA joins this page's watchlist and a practice decision appears.
2. Find NVDA under **Needs attention** and select **Review proposal**. Read the earnings result and the proposed change on the action card.
3. Select **Apply recommendation**. The plan gains a buy line and the card drafts an order automatically. No order has been authorised yet. Choosing **Keep current plan** resolves this proposal and ends the exercise.

![Start with the highlighted NVDA on Overview](images/first-plan-start-en.png)

![Open the NVDA proposal under Needs attention](images/first-plan-inbox-en.png)

![Review the proposed change and decide whether to apply it](images/first-plan-review-en.png)

4. Check the trigger and the order. Select **Confirm in advance**. The exercise shows the controls available when trading and advance confirmation are enabled. The order is already on the card.
5. Expand **1 arranged**. Check the order and the authorisation expiry. An active authorisation waits for its trigger. Your own dashboard repeats its checks when the condition is met. Look for the broker's receipt to confirm a fill.
6. Select **Full plan** at the top of the card to open NVDA.
7. Select the **$134.81 buy line** on the chart. Check the quantity and look for **Confirmed in advance**.

| Where to look | What to check |
| --- | --- |
| Stock page | NVDA closed at $141.92 on 4 June 2025. |
| Trigger | A drop to $134.81 during regular hours. The practice level uses the 28 May close. |
| Automatic draft | Buy one NVDA share at a limit of $134.81. Once submitted, the order is good till cancelled. |
| Arranged orders | Check the deadline for the authorisation separately from the duration of the submitted order. |

![Review the trigger, limit and size of the automatic draft](images/first-plan-auto-en.png)

![Check the active authorisation in the full plan](images/first-plan-arranged-en.png)

## More tasks under Exercises

| Task | What to do |
| --- | --- |
| Adjust, approve and cancel | Select **Adjust this order**. Change the limit to $134.79, choose **Day** and **Check again**. The trigger stays at $134.81. Confirm in advance, then cancel the authorisation under **1 arranged** before it triggers. |
| Approve two orders together | Set the target to four shares and check the split of two each. Choose **Apply shares**, then **Action card**. Review and confirm both orders. Under **2 arranged**, cancel only the $132.92 order and check the other one is still authorised. |
| Size by multiple, amount and lot | The practice base is $134.81, the cost of one share. Select **2×**, open **Try an amount**, then restore the 2× plan. Switch to **Options, by lot** to check the cost of 100 shares. Return to **Shares, by multiple**. Your own dashboard uses your account and plan to size the position. Switching to lots does not buy an option. |
| Defer or decline a step | Choose **Just remind me at this price**. Find the step under **1 no longer asked about, as you chose**, then select **Arrange it after all**. Expand **Already handled or want to skip this step?** Select **Decline this step**, then **Back to waiting**. Restoring the step does not restore authorisation. |
| Review a change from an alert | Open **Alerts** and select **Deal with it**. Reading the alert only marks it as read. Choose **Keep current plan** to resolve the proposal. |
| Send a resting order now | Review the automatic draft where the card offers **Confirm and send**. On your dashboard, confirming attempts to send it immediately. Check **Working orders and submissions** for acceptance, fills or an outstanding decision. Practice stops at confirmation and creates no receipt. |
| Ask the assistant | Pick a starter on Overview. Try asking for costs and returns by holding, or the cost of NVDA protective puts at different expiries. Choose **Ask**. This page shows only your question. On your dashboard you must select **Apply** for proposed changes to take effect. |
| Request an analysis | On the stock page, check **Reasons**, return to **Plan**, then select **Analyse again now**. An analysis on your dashboard uses model quota. This exercise stops at the control. No option quotes are supplied without a historical chain. |
| Review an Event Sniper draft | Open **Event Sniper** in the pre-release plan. Choose the earnings event and check the 10-Q period. Try **Submit once both agree**. Choose **Edit draft**, select **Regular, premarket and after-hours sessions**, then fill in the maximum buy price. On your dashboard you must still check the criteria and confirm separately. |

![Review both triggers and quantities before confirming a batch](images/first-plan-batch-en.png)

**An expired preview needs a new check.** Select **Check again** for one order. If a batch preview has expired, cancel it and review both orders together again. Revoking an authorisation only stops future triggers. Follow the [orders guide](orders.md) to verify and cancel an order already sent to a broker.

<details>
<summary>Where do the earnings figures and prices come from?</summary>

NVIDIA’s [previous release](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-fourth-quarter-and-fiscal-2025) guided to $43 billion in Q1 FY26 revenue, plus or minus 2%. The upper bound was $43.860 billion. [Actual revenue](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-first-quarter-fiscal-2026) was $44.062 billion, above that bound. The comparison is a practice example only.

The [SEC filing record](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000116/0001045810-25-000116-index.htm) gives 27 April 2025 as the end of the quarter and 16:32:57 US Eastern on 28 May as the acceptance time. The Event Sniper exercise starts at 16:00 that day, before the release. Only the other exercises show the following five trading sessions.

Regular US sessions, New York time. Prices are in US dollars and volume is in shares. The next session on May 29 opened at $142.25 and closed at $139.19.

| Trading day | Open | High | Low | Close | Volume |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2025-05-28 | 136.03 | 137.25 | 134.79 | 134.81 | 304,021,100 |
| 2025-05-29 | 142.25 | 143.49 | 137.91 | 139.19 | 369,241,900 |
| 2025-05-30 | 138.72 | 139.62 | 132.92 | 135.13 | 333,170,900 |
| 2025-06-02 | 135.49 | 138.12 | 135.40 | 137.38 | 197,663,100 |
| 2025-06-03 | 138.78 | 142.00 | 137.95 | 141.22 | 225,578,800 |
| 2025-06-04 | 142.19 | 142.39 | 139.54 | 141.92 | 167,120,800 |

Open, high, low, close and volume follow [Yahoo Finance’s NVDA history](https://finance.yahoo.com/quote/NVDA/history/?period1=1748390400&period2=1749081600), with prices shown to two decimal places using the Close column. A cross-check against an [archived dataset](https://huggingface.co/datasets/Xmm/stock-data-dataset/viewer/NVDA) confirmed all six closes. The archive gives an extra decimal place for the May 28, 29 and 30 opens and the June 4 low. Each differs from the displayed price by $0.005.

</details>

## Return to your own dashboard

In the installed dashboard, select **Back to dashboard** and follow the current highlight. From a standalone preview, you can start over or use the [quick start](../README.md#quick-start) to open your own dashboard. The practice watchlist, decisions, orders and authorisations stay on the exercise page.

**Use your own data.** If you started the source demo, press Ctrl+C to stop it. Open a fresh terminal. If you set `ADVISOR_DEMO=1` in `.env`, change it to `0`. Run `uv run advisor` in the project directory and check that the demo label is gone. If you’re already on your regular dashboard, continue below. Testing a model and running an analysis use your quota. With a model already connected, adding a stock can start the analysis right away.

1. **Pick one stock.** Select a ticker, or search under **Ticker or name** and choose a match. Look for “Added” and the ticker.
2. **Connect a model.** If you just installed OpenCodex for Advisor, select **Use the dashboard's own instance**. If you see **Sign in to a model account**, follow the link, sign in through OpenCodex and return to the dashboard. Choose **Test and use** when you’re ready to spend quota. Move on when it says **Completed**.
3. **Decide whether to connect prices.** For quotes and charts, select **Connect market data**, choose your provider and save. See [connections](connecting.md). With no provider, choose **Skip for now**. You can read the news and analysis without prices or charts. You can leave the broker disconnected.

**When View plan appears, select it.** If the stock is already on your watchlist, select its ticker under **Overview → Watchlist**, then choose **Plan**. The analysis explains the news and price action. The operating plan sets out what to do in each scenario.

Under **Plan → Operating plan**, read the three lines below the price.

| Line | What to look for |
| --- | --- |
| Act now? | Does anything need your decision? If it says “Nothing to do now,” read on. |
| Waiting for | What happens next, and when? Look for the nearest price level if there’s no event. “Date to be set” means the date is still unknown. |
| At the stop | How much would your position lose from today’s price to the stop? The gain or loss measured from your cost is a separate figure. An estimate may be unavailable if holdings are missing. A gap down could cost more. |

Select a branch to preview its conditions. Look to the right on a computer or below the selected branch on a phone. If you’re just looking, avoid **This is the outcome**. It records your choice and voids unused advance approvals for that event.

Return to **Overview**. When there is a proposal to review, decide whether to **Apply recommendation** or **Keep current plan**. If there is a preview, verify the price, quantity, account and duration. The checks and your settings determine whether the order can be sent or confirmed in advance. You never need to approve a personal plan or order to finish this walkthrough. Existing advance approvals keep their original terms.

<details>
<summary>Still waiting for the first plan?</summary>

- **No model found.** If you already use OpenCodex, start it and select **Check again**. For a separate copy in the desktop app, open **Change connection… → Run on this computer → Optional local tools**, choose **Install OpenCodex…**, then quit and reopen the app. From source, run `uv run advisor opencodex install` in the project directory. After installing, select **Use the dashboard's own instance** or **Check again** if it’s already selected. See [Models and OpenCodex](models.md).
- **Stock added, still waiting.** Let any news backfill, queued work or analysis finish. If an error appears, check **Logs → Errors only** and **Models → Connection**. Fix the issue, then choose **Start the first analysis** or **Retry**, whichever the guide shows. With the guide closed, use **Write the first analysis** on the stock page.

</details>

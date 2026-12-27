# Tutorial

[中文](zh/first-plan.md) · [Back to the README](../README.md) · [Dashboard guide](dashboard.md)

The tutorial runs on the dashboard itself. It highlights the next control and moves on once you have used it. There are ten short exercises, and the first one is enough to get you going.

- **Not installed yet?** Open the [online tutorial](https://quantpixie.com/demo/guide/) and practise in your browser. The exercises are the same.
- **Already running the dashboard?** Select **Tutorial** under **Overview → Setup guide**. If the guide is closed, reopen it with **Setup guide** in the navigation. On a phone, open the top-left menu first.

To switch exercises, select **Exercises** on the tip. Select × or press Esc to leave. Each exercise starts from the beginning, and nothing you do in it is kept.

The tutorial uses NVIDIA's historical prices from late May to early June 2025, and the results NVIDIA published that May. The buy plan was written for practice, so please don't take it as advice. No account, model or broker is connected, and no real order is sent.

## Approve a plan, confirm the order

1. Select **+ NVDA** to add NVIDIA to the watchlist. A proposal appears under **Needs attention**.
2. Select **Review proposal** to open the action card. The dashboard suggests adding a buy and says why.
3. Select **Apply recommendation**. The plan gains a buy line, and its order is drafted and waiting for you to confirm. If you choose **Keep current plan**, the exercise ends here.

![Start with the highlighted NVDA on Overview](images/first-plan-start-en.png)

![Open the proposal under Needs attention](images/first-plan-inbox-en.png)

![Read the reason, then decide whether to update the plan](images/first-plan-review-en.png)

4. Check when it buys and how much, then select **Confirm in advance**. The trigger is $134.81, the close on earnings day. If the price drops that far, a limit order for one share goes out.
5. Open **1 arranged** to see the order and when your confirmation expires. “In force” means it is still waiting for the price, and until then you can cancel it.
6. Select **Full plan** at the top of the card to open NVIDIA's page.
7. Select the **$134.81** buy line on the chart. It shows the trigger, the number of shares and **Confirmed in advance**.

![The order is drafted. Check the trigger, limit and size before you confirm](images/first-plan-auto-en.png)

![Open the buy line in the full plan](images/first-plan-arranged-en.png)

On your own dashboard, your account is checked again when the price is reached, and the order goes out only if nothing is wrong. The broker's receipt tells you whether it has filled.

## The other nine

| Exercise | What to do |
| --- | --- |
| Change an order, then cancel it | Select **Adjust this order**, set the limit to $134.79, choose **Day** and select **Check again**. The trigger is still $134.81. Confirm the order, then cancel it under **1 arranged**. |
| Buy more, approve two orders at once | On the stock page, set **Target holding** to four shares and select **Apply shares**. That is two shares at each of two prices. Open the **Action card**, check and confirm both orders together, then cancel only the one at $132.92. |
| Size by multiple, amount or lot | Select **2×**, then open **Try an amount** to see how many shares a sum would buy. Go back to the 2× plan, switch to **Options, by lot** to see what 100 shares come to, then return to **Shares, by multiple**. Lots only change the size. They buy no options. |
| Decide later, or skip a step | Select **Just remind me at this price**, then bring the step back with **Arrange it after all**. Open **Already handled or want to skip this step?**, select **Decline this step**, then **Back to waiting**. The step returns without any earlier confirmation. |
| Handle a proposal from an alert | Open **Alerts**, select **Deal with it** and choose **Keep current plan** this time. Reading an alert doesn't settle the proposal. |
| Send an order straight to the broker | With orders switched on and advance confirmation off, the card shows **Confirm and send**. It places the order at the broker right away and ties up buying power. The exercise ends at that click and sends nothing. On your own dashboard, look under **Working orders and submissions** to see whether it has filled. |
| Ask the assistant | Select a question on Overview, edit it and select **Ask**. No model is connected in the tutorial, so there is no answer. On your own dashboard, a change the assistant proposes takes effect only when you select **Apply**. |
| Check the reasons, run a new analysis | Look at **Reasons** on the stock page, go back to **Plan** and select **Analyse again now**. A real analysis uses your model quota. The tutorial doesn't run one. |
| Order on a filing with Event Sniper | This one goes back to before the report. Open **Event Sniper**, pick NVIDIA's earnings, choose **Submit once both agree** and select **Edit draft**. Choose **Regular, premarket and after-hours sessions** and type $134.81 as the highest price. On your own dashboard you would then read the criteria and select **Confirm Event Sniper** to put it in force. |

![Check both orders together, each with its own trigger and size](images/first-plan-batch-en.png)

**Has the check expired?** A check is good for a few minutes. For a single order, select **Check again**. For two together, select **Cancel**, go back to the card and check them again. Cancelling here only works before an order is triggered. For one already at the broker, follow the [orders guide](orders.md).

<details>
<summary>Where do the revenue figures and prices come from?</summary>

NVIDIA’s [previous release](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-fourth-quarter-and-fiscal-2025) guided to $43 billion in Q1 FY26 revenue, plus or minus 2%. The upper bound was $43.860 billion. [Actual revenue](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-first-quarter-fiscal-2026) was $44.062 billion, above that bound.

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

In the dashboard, select **Back to dashboard** and carry on with the setup guide. Online, select **Download free** and set up your own with the [quick start](../README.md#quick-start). The watchlist, plan and orders from the tutorial don't come with you.

**Use your own data.** If you started the source demo, press Ctrl+C to stop it. Open a fresh terminal. If you set `ADVISOR_DEMO=1` in `.env`, change it to `0`. Run `uv run advisor` in the project directory and check that the demo label is gone. If you’re already on your regular dashboard, continue below. Testing a model and running an analysis use your quota. With a model already connected, adding a stock can start the analysis right away.

1. **Pick one stock.** Select a ticker, or search under **Ticker or name** and choose a match. Look for “Added” and the ticker.
2. **Connect a model.** If you just installed OpenCodex for Advisor, select **Use the dashboard's own instance**. The first time, follow **Sign in to a model account**, sign in through OpenCodex and return to the dashboard. Choose **Test and use** when you’re ready to spend quota. Move on when it says **Completed**. If the test fails, check first that the account is signed in.
3. **Decide whether to connect prices.** For quotes and charts, select **Connect market data**, choose your provider and save. See [connections](connecting.md). With no provider, choose **Skip for now**. You can read the news and analysis without prices or charts. The broker can wait.

**When View plan appears, select it.** If the stock is already on your watchlist, select its ticker under **Overview → Watchlist**, then choose **Plan**. The analysis explains the news and price action. The operating plan sets out what to do in each scenario.

Under **Plan → Operating plan**, read the three lines below the price.

| Line | What to look for |
| --- | --- |
| Act now? | Does anything need your decision? If it says “Nothing to do now,” read on. |
| Waiting for | What happens next, and when? Look for the nearest price level if there’s no event. “Date to be set” means the date is still unknown. |
| At the stop | How much would your position lose from today’s price to the stop? The gain or loss measured from your cost is a separate figure. An estimate may be unavailable if holdings are missing. A gap down could cost more. |

Select a branch to preview its conditions. Look to the right on a computer or below the selected branch on a phone. If you’re just looking, avoid **This is the outcome**. It records your choice and voids unused advance approvals for that event.

Return to **Overview**. When there is a proposal to review, decide whether to **Apply recommendation** or **Keep current plan**. If there is a preview, verify the price, quantity, account and duration. The checks and your settings determine whether the order can be sent or confirmed in advance. Existing advance approvals keep their original terms.

<details>
<summary>Still waiting for the first plan?</summary>

- **No model found.** If you already use OpenCodex, start it and select **Check again**. The desktop app also needs **Codex CLI**. Install it from **Change connection… → On this computer → Optional local tools**, together with **OpenCodex** if you do not have it yet, then quit and reopen the app. From source, run `uv run advisor opencodex install` in the project directory for a separate copy of OpenCodex. After installing, select **Use the dashboard's own instance** or **Check again** if it’s already selected. See [Models and OpenCodex](models.md).
- **Stock added, still waiting.** Let any news backfill, queued work or analysis finish. If an error appears, check **Logs → Errors only** and **Models → Connection**. Fix the issue, then choose **Start the first analysis** or **Retry**, whichever the guide shows. With the guide closed, use **Write the first analysis** on the stock page.

</details>

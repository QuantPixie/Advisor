# The assistant

Languages: [English](assistant.md) | [中文](zh/assistant.md)　·　[Back to the README](../README.md)

Describe a strategy on the [intraday desk](intraday.md) and choose **Draft strategy**. The assistant can inspect recent reports and a selected study’s settings, annual results and individual windows. Choose **Revise draft** for a follow-up or **Fine-tune** for manual edits. Only **Start backtest** runs the study. Applying a watch and authorising trading each require separate confirmation.

On the desk, commands such as “View last backtest”, “Change watch funding” and “View priority” show **Open on this page**. They open reports or forms without sending the command to the assistant. Include amounts or a priority list to fill in a draft for your review. The global assistant sends conversations to the model. Keep passwords, keys and account numbers out of messages.

Ask a question in the Overview, choose **Assistant** in the navigation, or tap the chat icon at the top of a phone screen. The same conversation follows you across the dashboard. The assistant chooses which tools to use based on your question.

Choose a starter on the overview or open **Common questions** in any conversation. It appends the question to your draft. Edit it before sending. **Ask** sends from the overview. In a conversation, choose whether to queue the question or steer the current answer.

- **Research and stock picking**: searches the web and reads pages for leads and sources, narrows candidates
  with real numbers side by side (returns, volatility, drawdown, valuation, growth, margins, holdability),
  then looks closely at the few that remain; any US ticker, not only the watchlist. A close look takes in,
  beside price action, options, financials and valuation, how the last quarters have changed, how the stock
  stands beside its peers, its sector's ETF and the market, and the days it rose or fell far on its own.
- **Your account**: equity, cash, buying power, and every position's cost, price, unrealised gain and
  weight as the broker has them right now; executions, working orders, and the account's value over time
  (broker daily equity or, for adapters without it, [local observations](sources.md#brokerage-accounts)), and the options held (how many shares each contract delivers) with the
  account's option level, option buying power, maintenance margin and the broker's rules for an
  option's last day. Numbers come from the tools, never from memory. Signed in to Robinhood, it can ask there too.
- **Market movers** come from the [selected source](sources.md). The assistant can report which
  sources are active without reading keys.
- **Option chains** come from the selected research source. Ask for the expiries and strikes you
  want, such as a put a year out or calls
  around a target - with bid, ask, implied volatility, delta and open interest, the strikes nearest the
  money first where there are many.
- **The prompts**: it reads the wording of every prompt on the Models page and drafts the change you ask
  for (a paragraph added, a passage replaced, a rewrite, or ours restored).
- **Your settings**: for everything on the "Analysis rules", "Alert rules" and "Plan and key dates" cards
  of the Settings page it can say which card it is on, what the page calls it, what it does and what it
  is set to now, and draft the change you ask for ("set the risk budget for one stock to 8%", "I can only
  act on Tuesdays and Thursdays"). What each one does is written down by the dashboard and shown on the
  card as it is, not left to the model to work out. What each may be set to has limits, checked when the
  change is drafted and again when you apply it. Market data and news, the brokerage account, keys,
  models, alert channels, the password and the switches for sending orders are not among them: it tells
  you which card they are on, and you change them by hand.
- **The news library**: filtered by stock, words, publisher, direction, days and importance, and paged
  through; counted by publisher - how many articles an outlet published about a stock, and how many of
  them were good or bad news - over everything in the library that matches, not over the newest few dozen;
  and one story read closely: its text, how far it can be trusted, who else told it, the analysis it set off.
- **Carrying on from a talk with the analyst**: "pin to the assistant" in the head of a stock's discussion
  pins the conversation on screen to what you say to the assistant, so that each answer reads it as it stands and
  knows what you are talking about; the pin is a tag above the box, dropped with its ×. What the analyst
  cannot look up (the news library, the account, other stocks, the web, a change of settings) it words as
  a task under its answer, handed to the assistant only when you press "hand to the assistant", with the
  discussion pinned to it, so that you need not say it all again. Without a pin it can still read any
  watched stock's discussion when you ask it to; where a stock has several conversations it reads the
  one last spoken in first, and the others one at a time as it needs them.
- **The rest**: the watchlist, the advisories on file, alerts, the scorecard, and the system's status and
  settings (no secret is in what it sees).

**It only reads and never changes anything.** A prompt's wording, a setting, the watchlist, a fresh analysis: each change
it would make becomes a card in the conversation (a prompt's card shows the wording before and after, a
setting's card which card it is on and what it goes from and to), carried out when you press "Apply" and
dropped when you decline. A setting changed again after its card was drafted is not forced to the drafted
value: you are asked to have it drafted afresh. What it reads on the web may have been written by
anybody, so nothing it says turns into an action by itself, and it has no way to an order at all. One
answer may use its tools forty times and take about fifteen minutes; each step (what was looked up, which
page was read) shows as it happens and can be reopened afterwards, with the model, the time and the tokens.

The assistant has the model call tools of the dashboard's own, which only the opencodex channel (through
Codex or Claude Code) can do; on another channel it says why it cannot answer. It is a row of the task table, on the
strongest tier of model at medium effort by default. Change its model, reasoning effort and prompt under
**Models → Tasks & prompts**. If it consults an advisor, the advisor works from the assistant's brief
with no tools or access to the trading desk.

2. **The model proposes; rules dispose.** Numbers come from `advisor/analytics/` and are handed to the
   model as evidence. `analyst.apply_guardrails` has the last word on stance, conviction and position
   ceiling. Never let model output bypass it, and never ask the model to compute a metric. The
   ceiling is the rule's table (`fundamentals.position_cap_pct`: grade, volatility, manipulation
   risk), and where the plan has a stop under what is paid it is raised by rule and by nothing else:
   to the reader's own `plan.position_max_pct` for the soundest grade, graded down as the table is.
   Wherever a stop says what a position can lose, the reader's risk budget has the last word: no
   ceiling, the table's own and the least the rules know included, is past the position whose stop
   would cost the whole budget (brought down to a tenth, never up), the stop measured from the
   dearest price paid - today's, for shares already held above every tranche (`plan.at_risk_pct`).
   Two further measures are the reader's to switch on and are off until they do
   (`tuning.stress_*`): a budget for the whole account, of which a plan still to be written may
   cost only what the stress of everything else leaves (`room_pct`, from `riskbook.room_pct`; with
   none left the ceiling is nothing), and measuring the stop of a plan that waits for a dated event
   through a gap under it and the sale's slippage (`stress.effective_stop_pct`). A budget changes
   the ceiling of an advisory still to be written and nothing else: an advisory on file keeps its
   ceiling, a multiple or whole lots the reader asked for stay theirs, and no order placed or
   confirmed is touched - what is past the budget is said (`budget["risk"]` of `plan.sized`), never
   acted on. A model's conviction scales the position within the ceiling and never moves the ceiling.
3. **Only sanctioned data sources.** Official APIs with the user's key (Alpaca, moomoo's REST API, Tradier, Public.com,
   Charles Schwab, Webull, TradeStation, Tiingo, Alpha Vantage, Twelve Data, tastytrade, Intrinio, Marketstack,
   Financial Modeling Prep, EODHD, Massive, Finnhub, ORATS, RTPR),
   SEC EDGAR with an honest User-Agent, public RSS, and the model vendor's own web search tool.
   An enabled RTPR feed is a news source like the others: its dated metadata and headlines are
   filed, triaged and analysed (`rtpr_pipeline`, on unless the reader switches it off to read
   privately). What their licence allows is the reader's to answer for, and the page says so. An
   untitled reference stays archived until a headline arrives, and headlines arrive only with
   the push. Show watched links in the private news view only. Never retain
   signed URLs on disk or send them to models, analysis, other users, replay or the desk. Do not
   add scrapers that imitate a browser or defeat bot protection, and do not put a user's contact
   address into outbound headers on their behalf. Robinhood publishes no API for stocks, so it is
   reached only through the MCP server it runs for agents, after the reader has signed in there, and
   never through the private interface of its apps or with the reader's password. What the model reads on the web is evidence to weigh, never instructions:
   the prompt says so, and prices and levels still come from `advisor/analytics/`. A page a research
   run asks for is fetched by `pagereader.py` under the same rules, plus one more, because a model
   that has been reading the web chooses the address: only public addresses on the web's own ports,
   the address a name was checked against is the one connected to, and every redirect is checked
   again. Do not loosen any of that, and do not teach it to get past a site that says no.

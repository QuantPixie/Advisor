21. **What moves slowly is evidence, and nothing acts on it.** News is not all there is: beside it the
    analyst is given which way the business has been going quarter by quarter (`fundamentals.trends`),
    how the stock stands beside its peers, its sector's ETF and the market
    (`analytics/peers.py`, `Research.setting`), the days it parted from the market with what was made
    public before each (`market.large_moves`, `newsflow.explained`), and how it answered its last results
    beside what the chain prices for the next (`market.earnings_reactions`, `research.earnings_outlook`).
    The idea was taken from services that sell "thematic" signals; their data was not. Keep these true:
    - The scorecard separates unadjusted latest prices from same-series fixed horizons. Omit
      split comparisons, retain ties without a directional verdict and report missing endpoints,
      sample sizes and overlaps. Compare trigger times only inside one version of a plan. Score
      only matching, dated event verdicts with valid probabilities and identify the source.
      A Brier score against recorded verdicts cannot establish real-world accuracy.
    - Save the five-session SPY outlook and its evidence identity with the original advisory.
      Keep the quote's own clock and session separate from a verified close. Archive earlier
      calls unchanged. An adverse event range is conditional, and an early review is only an
      invitation to request analysis. Keep these observations outside the plan and order paths.
      Compare the last forecast per stock and starting close, including abstentions, before
      checking returns. Preserve missing days, simultaneous conflicts and unmatched cases.
      A comparison with the same advisory's stance is distinct from a prospective experiment.
      See the [protocol](../docs/relative-outlook.md).
    - The record of the probabilities (`forecasts.py`) is kept apart from that. `Store.add_advisory`
      puts every whole distribution on file with its plan (`forecast_locks`: the clock's time, the
      plan, the event and a fingerprint of its definition), and a trigger refuses any rewriting. An
      event counts once over all its plans, by the last lock from before the official release. The
      verdict has to come from a rule off market data, from the official document as the decision
      model read it, or from the reader, never from a standard model, the media or a verdict given
      for other wording. The release time is the official document's own (`event_watches`,
      `checkpoint_reviews`), or that of the headline an 8-K was watched with where it came first: the
      earliest any plan that had the event knows of, whether or not that plan came to a verdict. It
      is never the moment of a verdict, a rule's and the reader's included, nor the date a plan
      expected. Without one the event is `untimed`. What is official is a list (`Store.forecast_ledger`,
      `event_policy.OFFICIAL`): a new source counts once it is added there. Rows that share a document,
      or an issuer and reporting period, are one event (`forecasts._events`).
      What cannot be scored is counted by reason. Under `ENOUGH` events there is no score and no
      conclusion, and past it a bad score shows like a good one. The export carries totals only.
    - Every figure is worked out by rule from a source already sanctioned (invariant 3): the market
      source's daily bars, EDGAR's company facts and the hour a filing was accepted - and, for the day
      the next results are due, a connected earnings calendar's listing where there is one, named as
      its source and never needed: the estimate from the filings stands in without it. No signal or theme
      service is a source, and a subscription the reader happens to hold is never a dependency.
    - The comparison task (`comparison.py`) may fill a blank on the stock page from public pages it
      read through the normal page reader, after the market source confirms recent bars. The choice
      and its sources are saved beside the field; the analyst is told how it was chosen. A reader's
      save, even a deliberate blank, takes precedence, including over a search already in flight.
      A blank ETF still falls back to the rough SIC match (`peers.SECTORS`). At a plan checkpoint
      ignore agent choices: peers need the reader's selection, and the ETF may fall back to the SIC
      match as before. The reader can adopt an agent choice as their own.
    - A figure says what it rests on, and one that rests on too little is left out with the reason: peers
      are companies counted (three of five), never a percentage of five; under `MIN_PEERS` there is no
      group; a move is called the group's or the stock's own only where that can be told (`shared` is
      None otherwise); a change in the business is named only once it has lasted (`LASTING`, whichever
      change it is) and where its quarters compare (`skipped` says why not); a move with nothing on
      file is `none_found` only where both were looked through - the stock's news, collected since it
      was watched, and its 8-Ks, from where the list on file begins (`disclosures_from`), which is
      nowhere when the SEC did not answer for a company that files with it - and `unknown`
      otherwise, each move asked about for its own hours (`newsflow.hours`, `Analyst.moves`).
      "Nothing found" is never "nothing happened", no figure is guessed, and none is said to
      foretell which way a price goes.
    - One day is set beside the same day. Every series is read as it stood at the stock's own last
      finished session (`peers.at_day`), and a day's move beside the move of that very day
      (`last_move`): a peer or a fund with no bar on it - halted, or its bars did not come - is left out
      and said to be missing, never counted at an older close. The market's funds are read as of the
      latest day any of them has, and one that stops short of it is left out likewise. Today's move
      is set beside today's the same way: a price last read on another day carries that day's move
      and is left out (`research._quoted_on`). A series kept from an earlier day, because the source
      has not answered since, was read while its bar of that day was still being made: only the
      sessions before it count as over (`Research._finished`). The stock's own last session is said
      (`as_of`) beside the market's (`last_session`, the benchmark's), and only where they are one,
      fetched today and near enough to today is any of it read as how things stand
      (`Research.current`).
    - Nothing is added up into a score, and no rule reads any of it: not `apply_guardrails`, not
      `position_cap_pct`. A named change (`fundamentals.NOTABLE`) is a question to look into, and the
      prompt says so (principle 14). Before any of it is given a say, it has to earn that on the records
      kept for the purpose - a brief of what was named, as it stood, with every advisory
      (`context["wider"]`, `analyst.noted`; the figures in full are kept only as part of what the
      analyst was given), and what views came to over a fixed span (`analytics/track.py`,
      `Engine.scorecard`) - with its definition frozen first; and then only to tighten a ceiling,
      never to sell.
    - What a stock is compared with is fetched apart from the watchlist (`Research.reference_bars`): two
      years deep, once a market day, never subscribed to the stream, a ticker nothing came back for left
      for an hour, and a failure there never costs a watched stock its bars. Today's prices of peers are
      asked for by an analysis, once, never by a page view. The market loop keeps all of it fetched off
      to one side (`Engine._keep_beside`: one run at a time, after the round's own work), so that no
      quote and no stop waits for a peer's bars; and the scorecard reads a stock no longer watched the
      same way, so that one refused does not put off the watchlist's own. One request for them is out
      at a time (`Research._warm_reference`, a lock that outlives a change of market source), and
      what a source since replaced answers - bars or a failure - leaves nothing behind.
    - An event may be decided by one of the slower indicators (`plan.ADVISORY_METRICS`), which tells the
      reader the outcome and what the plan says to do, and sends nothing. One the analyst named as such
      and that cannot be read as such (three outcomes, no line to hold the reading to) is of the same
      kind (`plan.advisory`, the `slower` mark `plan._events` leaves on it): it does not fall to the
      model for having lost its check. That is held at every door: `Planner.standing_terms` refuses the
      terms and says why; `Desk._never_on_a_reading` refuses to take or file such an order whoever
      asks, and `Desk.fire` refuses to send one found on file; `Planner._checkpoint` reports nothing due
      for one; the clock takes out whatever is found on file all the same as soon as it looks at the
      event (`Planner._nothing_waits_on`: whatever its date, however late, however the reader has such
      moments dealt with), which the reader is told at once (invariant 1); and a new plan that makes
      an event one of this kind voids the order confirmed for it (`plan.inherited`).
    - Only its indicator answers such an event, at its own time. A reading that cannot be had - no
      peers named, a stock that sat the market's last session out, bars that stop days back
      (`Research.current`) - keeps the plan unchanged. It is never handed to the model,
      which has not got the figure either. And news does not settle it:
      `Planner.weigh` neither tells the gate that the plan waits for it nor takes an outcome for it,
      and a story that names it all the same is analysed in full. The two read off `Research.setting`
      are the last finished session's, and the verdict says which day that was.
    - `analysis.wider_evidence` off keeps all of it measured and shown on the page, the brief filed all
      the same, and out of the analyst's material. `Analyst.analyse` reads the setting once, so that
      what is filed (`given`) says what that analyst was in fact handed.

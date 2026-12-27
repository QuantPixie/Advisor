10. **Every model call names its task.** `llm.TASKS` decides the model, the effort, whether the web may
    be searched and which lane of parallel calls a task runs in, and the task decides which prompt the
    model is told first (invariant 15). A new kind of model work is a new task there, so it appears in
    Models → Task assignments and never queues behind an analysis. On opencodex, research and
    judgment are separate steps: research has a time limit, and when the clock stops it the judgment
    gets any retained results as unverified leads. Only a validated, dated memo with verified findings
    may be reused, subject to the decision-model and built-in prompt checks in `Analyst._reuse_research`.
    Do not fold them back into one open-ended agent run: that is how an analysis came to run for
    fifteen minutes and be thrown away. A research run
    searches with the harness (Codex's web search, the vendor's own tool, or Claude Code's) and reads
    with us: `read_page` is the one tool of an MCP endpoint this
    service answers (`pagereader.py`), which fetches the page and puts it to the `reading` task, so
    reading has a prompt, a model, a lane and a record like any other task. Claude Code's own page
    tool is not offered: its prompt cannot be seen or set, and it caps quotations at 125 characters.
    The endpoint is open only to a research run while it lasts, by a key that never appears on a
    command line. Only tasks marked
    `advised` (full analysis, routine review and the assistant) may consult advisors on opencodex.
    The calling model decides whether to ask; how readily is the reader's to say (`llm.advisors.when`,
    `prompts.CONSULT_WHEN`: on hard cases only; on the weighty calls - a stance that changes, a holder
    told to sell or add, action advised on little conviction, evidence at odds, and not again for
    advice it merely keeps - which is the default; or every time). It is told to the judge in words after its prompt and never enforced,
    and it holds for a judgment about a stock: the assistant keeps to hard cases
    (`llm.consult_when`). Left to "hard cases only", a judge was found never to ask at all - a model
    seldom finds a case too hard for itself - which is why the choice exists. An advisor is a stronger
    model with no tools that sees only the brief from the calling model: under Codex the one tool of a
    small MCP server of ours (`consult.py`, one question per advisor per run), under Claude Code a
    subagent.
    Do not consult automatically or from any other task; advisors are the expensive models. How often
    the analyses on file did ask is read off the advisories themselves (`Store.consulted`), so that a
    restart does not forget it.
    Historical review is the researcher's `calibration_judge` task (`calibration_judges.py`).
    Keep its own preview, confirmation and accounting, independent of live task models, backups
    and advisory panels. Use `LLM.told`. Block AI review on a relevant custom prompt or missing
    permission. The reader picks both reviewers on the Models page (the task's own model and
    `llm.second_reviewer`) and one effort for the two. `llm.reviewers` is the one place that says
    who reads: two makers (`model_options.maker`), never two votes from one, and an empty seat
    takes the newest confirmed subscription of its family. Pin the OpenCodex endpoint, prompt,
    use, effort, both models and which of them can be metered in the stamp the reader confirms, and
    say the last before they do. Send only title and evidence to each in separate tool-free
    sessions, one request each. No dashboard retries or fallback. Verify the returned model and
    strict verdict, remember failures and missing usage, and keep evidence out of the usage ledger.
    `intraday` is asked the same way (`intraday_agents.py`): the two are `llm.DIRECT_TASKS`, which
    go through no backend. Never let either take a combo, a route that picks by itself or a
    fallback. A strategy is bound to the model and effort it was replayed with (`Agents.policy`), so
    changing them must keep asking for a new replay. `astra` and `astras` in a stored strategy, its
    counters and its digests are names on file for "the standard model" and say nothing about which
    model answers. Leave them, and show the reader the words. A model name belongs in neither
    module: the defaults and the checks are in `llm.py`, and `direct_row` puts both tasks on the
    Models page beside the rest.
    The assistant is the one task that works in a single run with tools (`Job.tools`, invariant 19): a
    conversation cannot know beforehand what it will need to look up. That run is bounded all the same,
    by the clock and by how many times it may call a tool.
    Claude Code checks a structured answer against its schema and, left to itself, has the model
    write the whole answer again when the check fails: for an analysis several minutes, spent on what
    is a slip of the pen about one answer in three. A run that only has to answer is therefore allowed
    one attempt (`llm.ONE_ATTEMPT`): an answer the check turns down ends the run and is read here as
    it stands, put right only where that guesses nothing (`schemas.mended`: an object or list sent as
    the JSON text of itself; a list of conditions left out, which can only mean none), validated in
    full, and asked for again from the start only if it still does not hold, with the research and
    the advisors' opinions passed along. Do not widen what is put right to anything that has to be
    guessed - a missing number is asked for again - and do not give a run that looked things up one
    attempt: asking it again would repeat the lookups.
    Under Codex (`codexrun.py`, the default harness) the schema is sent as the provider's strict
    response format, which turns a whole request away with a 400 when the schema has an object without
    properties, a property left out of `required`, or more keys allowed. Every shape a model answers in
    is one it takes (`codexrun.strict`, held by a test); one that is not is asked for in the prompt and
    never sent. A test never reaches the real proxy: `conftest.py` makes any Codex run fail at once.
    An answer too large for a vendor to hold to its schema is written in parts (`schemas.PARTS`,
    `LLM._in_parts`). Anthropic's structured outputs compile a schema first and refuse one past a
    certain size, as a strict tool and as `output_config.format` alike; the whole analysis is about
    twice that size (OpenAI's takes it), so it is written in three parts, each well within: the
    judgment, with the facts looked up for it; then, each written from the judgment and neither
    seeing the other, the plan, and what there is to say for the long run and to remember. Only the
    first part researches and may consult; the others are written at the same time and each is asked
    for again only if it is the one that does not hold. Use `LLM.told` for research and each writer.
    `prompts.staged` gives each writer shared guidance and its own section, preserving additions
    around it and passing any rewritten prompt in full. The part instruction follows the material
    (`prompts.PART_FIRST`, `PART_NEXT`). Keep each part within the size that was measured (the test
    says how to measure again), and never ask for a
    part as one field holding an object: asked so, the model handed the plan over as its JSON text
    four times in four - the same slip that made wrapping a whole answer in one parameter worse, not
    better. Parts do not buy constrained decoding through Claude Code, which does not send `strict`
    for its answer tool: there they make a slip cost one part and not the whole. On the channel that
    calls Anthropic's API itself every part is held to its schema, and when Claude Code does send
    `strict`, nothing here has to change. A relay that marks the answer tool `strict` on its way to
    opencodex was tried and is not part of this service: it rewrites the harness's own requests
    (invariant 11) and leans on what Anthropic does not document - under a strict tool the properties
    come out in the reverse of the schema's order. Adding one is the owner's decision to take, not a
    refactoring.
    Attribute calls to the job and attempt when known, including failed attempts. Keep missing
    usage and unpriced tokens visible. List-price estimates are distinct from billed costs.
    The daily budget reminds once per New York date. Only an explicit pause holds automatic initial,
    scheduled and anomaly analyses at queue admission. Retain them with a reason and a New York
    midnight release time. A first review carrying fresh unanswered material news from backfill and
    a retry that owes an incoming story or a monitor finding bypass this hold. Never block material news, follow-ups, plan checks, manual analyses,
    running work, monitoring or trading. Warn before a manual request during a hold. Never reroute
    tasks. Invalidate the estimate on new receipts and corrections. Count unpriced calls separately. Use the paired synthetic checks in `tests/support/promptcheck.py` when
    comparing saved outputs. They cannot establish real-world accuracy.
11. **opencodex is used, never worked around.** Models reach us through its documented endpoint with
    Codex's Python SDK under a home of our own (`codex/` in the data directory, `CODEX_HOME` and `HOME`
    both), or Claude Code under a profile of our own (`CLAUDE_CONFIG_DIR`), so the user's Codex and Claude
    Code logins, settings and hooks play no part. Codex is given opencodex's model list edited by rule
    (`codexrun.catalog`: plain tools and Codex's search for every model) and never writes to it. Which
    harness runs is the reader's to choose (`opencodex.harness`). An instance of ours runs with a private `HOME` and may not touch
    the user's opencodex, Codex or Claude Code configuration. Create its `.codex` folder before it starts
    (`Opencodex.make_home`): without one opencodex answers and never counts itself ready. It lists models
    before anybody has signed in, so a list is no evidence of an account. Its dashboard refuses to be framed and
    listens on loopback only: link to it, and never proxy it, strip its headers, or answer the consent
    prompts its command line shows (stars, telemetry, account risk). Follow the `AGENTS_INSTALL.md`
    shipped inside the opencodex package. Model names and efforts from Models → Task assignments end up on a command
    line, so they are validated (`llm.choice_problem`) before use; the model gets web tools only
    (the harness's search, and our page reader), and the advisors get none. Falling back from a
    subscription to an API that is paid for by use is opencodex's to do, in a combo the reader sets
    up there: this service reads what is arranged (`ocx combo list --json`: how each provider is
    billed, what each combo goes through) and never writes it. A choice made for the reader
    (`llm.on_offer`) prefers direct OpenAI and Anthropic subscriptions and excludes combos and
    known metered routes. Keep the heads of ordered combos for manual choices, capability checks
    and excluding a writer from its advisors. The Models page says where each task's calls go
    and which part may be charged for. Preserve a manual route and the requested tier
    on the wire. Use `model_options.family` only for matching, model capability checks and excluding
    the judging model from its own advisors. Keep the effective effort and requested verbosity on the
    Models page. The request receipt decides which model and tier actually served the call.
    A standard task can have one fallback (`llm.fallbacks`) and its own `llm.fallback_efforts`.
    An empty fallback explicitly disables switching. The automatic option (`llm.AUTO_BACKUP`)
    only accepts verified standard-tier subscriptions from another provider. Keep the default list
    in `AUTO_BACKUP_TASKS` clear of gate, checkpoints, disclosure judgments, corroboration, intraday
    and calibration. Only the public lead search in `event_meter.Meter` may retry a transient error.
    Count both attempts against the daily limit and keep every signed evidence check on its bound model.
    Leave the effort blank to follow task defaults on automatic backups and the primary step's
    effort on a named backup. Check all combo legs for
    disjoint providers at save and at execution. Retry only the failed model step, once in sequence
    (`OpencodexBackend._attempt`), preserving the prompt, evidence, permissions and the actual writer
    for pinned repairs. Never reroute a cancellation, a policy refusal, a decision model, or an order.
    Keep both model calls in the ledger. The triage deadline includes any switch and correction.
    Pass each finished batch to the engine once. Leave failed stories pending with bounded backoff.
    Wake triage separately for a reopened story (`Store.on_triage_reopened`). A revision is never
    counted as a new arrival.
    Under Codex an advisor may be a combo, in its standard tier or its `--fast` one:
    `consult.py` asks it in a request of its own, outside the run's
    session. Under Claude Code an advisor is consulted on the model itself, never on a chain
    (`llm.counsel`), because a subagent shares the run's session and opencodex follows one chain there -
    with the judge on a chain of its own, a run could not go on after an advisor's (a 409, the advice lost).
    Reconcile every OpenCodex call with matching log receipts where available, including named combos.
    Keep only allowlisted usage, timings and configuration fingerprints (`metering.py`); omit prompt
    text, tool arguments, conversation IDs and account identifiers. Preserve observed zero, synthetic
    zero and missing data separately. In `cache_stats.py`, count request coverage and use the input
    denominators with observations for each cache rate; compute quantiles on measured whole calls.
    Reading calls can also keep a digest of the fetched prefix before the question. Count repeated
    reads only among calls with that digest, without grouping configurations by page or exposing it.
    In `spending.py` and `pricing.py`, do not price unknown Fast as standard or count cached input twice.
    The demo asks nobody (`ADVISOR_DEMO=1`, `Config.sample_answers`): `SampleBackend` in
    `sample_answers.py` takes the place of the channel, `Opencodex.closed` and `Jev.closed` refuse
    every other way to a model, and `ADVISOR_DEMO_MODELS=1` is the only thing that opens them. A
    sample goes through the ordinary validation, draft review, `apply_guardrails` and plan
    normalization. Write one on simulated prices only, say nothing of a real company as fact, mark it
    on the page (`ui.isSample`) and never count it: no usage record, no `calls`, no `last_task`. A
    task without a sample says that the demo has no model switched on. Sample news has the source
    `demo`. It never meets real records: `Config.from_env` gives the demo a directory of its own
    (`config.DEMO_DIR`), and `settings.DEMO_OVERRIDES` names all it may take from the environment.

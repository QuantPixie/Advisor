13. **Talking never changes advice.** `discussion.py` answers; it cannot edit an advisory or a plan,
    and of the dossier it writes one thing only: what the reader said of their own way with the stock
    (`Reply.remember`: holding for the long run, where they would add, what they would sell above), kept
    at once as their own note (`kind = user`, invariant 8) and said under the answer, whether or not the
    analyst agrees - the reader's aim and limits are theirs to set, and the next analysis plans within
    them. A view of the stock enters the next analysis only through `Engine.reanalyse_after`: as a
    `user` note in the dossier and as the trigger's note, and the result passes `apply_guardrails`
    like any other. The discussion prompt tells the model to side with the evidence, not the reader.
    The analyst in a discussion has no tools. What the reader asks for that it cannot look up it may
    word as a task for the assistant (`Reply.hand_over`): an offer on the page and nothing more. Only
    the reader's click puts it to the assistant, as their own question with the discussion pinned to
    it; `discussion.py` never calls the assistant and hands nothing over by itself.
14. **A mark on the page always leads somewhere.** The analyst ends a sentence that leans on something
    with `[n123]` (a news item it was shown, by the `ref` in its material), `[r2]` (an entry of its own
    `research` list) or `[d:section]` (a section of the measured data). `analytics/cite.py` (`settle`)
    runs after the guardrails and keeps only marks that point at something the analysis really had,
    stores what each one points at in the advisory's `context["sources"]`, and keeps the data sections
    as the analyst saw them in `context["evidence"]`. Marks are for the stock page only: anything that
    travels as plain text (an alert, the dossier, a discussion, a headline) goes through `cite.plain`.
    A finding may quote the passage it rests on (`Finding.quote`), and only whoever read the page may
    quote it: when a separate research run did the reading, `cite.quoted` keeps a quote only if that
    run's memo (`Receipt.memo`) carries those words. The page always says the passage is the model's
    copy. `pagereader.checked` then holds each passage of the memo against the page it names, as
    `read_page` fetched it for that run (`Door.opened`): nothing is fetched for the check, and the page
    goes when the run ends. Kept are the verdict, the address, the time and the passage
    (`context.research.page_checks`), and a memo used again keeps its own. `analytics/pagecheck.py`
    forgives spacing, quotation marks, case and full-width forms, never a digit, sign, decimal point,
    percent sign, currency or unit, and finds nothing in a passage that begins or ends inside a figure
    or a range ("5%" where the page gives 5% to 10%).
    It is given `Page.plain` only, since a link's address written into the text can hide a missing unit.
    A page that was cut passes nothing, whatever was found in it.
    A page not fetched, fetched in part or without the passage is said as what it is; an excerpt with
    no verdict, as in every analysis from before this, reads 未核对 and never as a pass.
    Verify a quotation with its source, URL and original passage. Preserve numeric punctuation,
    signs, currency, percentages and units. A textual match does not establish factual truth.
15. **The reader may reword any prompt, so nothing may rest on one.** Every prompt in
    `prompts.SYSTEM` can be read and reworded on the Models page. No caller passes a system prompt:
    `LLM.answer` looks up the one its task is told (`llm.PROMPT_OF`) in the wording in force
    (`prompts.in_force`). A version that only adds to ours follows ours as we change it; one that
    changed the text itself is sent exactly as written, and the page says when ours has moved on
    since and shows what changed (`prompts.state`, `described`). So a prompt can ask for behaviour
    and never guarantee it: whatever must hold is enforced after the model has answered (the strict
    schema, `apply_guardrails`, `analytics/`), and a feature that leans on a prompt's wording says so
    in that prompt's `caution`. A wording may travel on a command line, so it enters only through
    `prompts.revised`, by the door of its own in `api.py`; the Settings forms cannot write one. One too
    long for an argument is handed to Claude Code in a file of the run's own (`llm.LONG_ARGUMENT`).
    Whatever only a model reads is in English: the prompts, the descriptions of a schema and of a tool,
    what a tool answers, and the fixed text around the material. `LLM.told` ends each prompt with
    `prompts.language_note`: think and search in English, and write what the reader is shown in the
    reader's language. That includes what an advisor is asked and what it answers, which the pages show
    (`prompts.advisor_note`). A task in `prompts.ENGLISH_ONLY` writes nothing a page shows and answers in
    English throughout. The language is the reader's to change at any time, so whatever is signed or cached is
    bound to the wording without that note (`told(task, language=False)`), and an event carried over
    unchanged is copied in the language it was written in (invariant 12). A label the pages show as well
    keeps its Chinese in the code and is said through `wording.say`, in the material too. The model is
    shown a stored analysis through `schemas.as_asked`, which names the scenarios as its schema does.

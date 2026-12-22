19. **The assistant reads; only the reader's click acts.** `assistant.py` answers with tools that look
    things up - an MCP endpoint of ours (`toolserver.py`, `/mcp/tools`) open to one answer while it is
    in the making, by a key that never appears on a command line, for at most `CALLS_PER_ANSWER`
    calls. No tool changes anything. What the assistant would change (a prompt, one of the reader's
    preferences, the watchlist, a fresh analysis) it records as a proposal, and `Assistant.apply`,
    reached only by the reader's own request through `api.py`, carries one out: a prompt through
    `Engine.reword` and only if the wording it was drawn up against is still in force, a preference
    through `Engine.apply_settings`, checked once more and only if the setting still stands as the card
    showed it, the rest through the engine's own methods. The preferences it may propose are those in
    `preferences.CATALOGUE` - the rule cards of the Settings page - and nothing else: never a connection
    or its credentials, an alert channel, the model channel, the password, or a switch that lets an
    order be sent. It is shown each one under the words the page shows it by, so that it can tell the
    reader where a setting is; a test holds those words to the page. Do not give
    it a tool that writes, a way to apply its own proposals, or anything of the desk; and of what
    Robinhood offers, only the tools whose names say they read (`robinhood.reads`). A model that has
    read the web may have been told anything: its words are never an instruction to this service.
    What the reader pins to a question (one of their conversations with the analyst about a stock, `Assistant.ask`)
    is shown to the answer as that conversation stands when the answer is made, as background and
    under words that say so (`_retold`); it is kept with the question, stays pinned for the next one
    until the reader unpins it, and gives the assistant nothing it could not already read.

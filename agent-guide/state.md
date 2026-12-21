5. **One process, one SQLite file.** No queue, cache server or second service. If a feature seems to
   need one, the feature is probably too big for this product.
6. **Every SQL statement lives in `advisor/store.py`.**
7. **Settings store overrides only.** `Settings` persists the difference from defaults so that `.env`
   and code defaults keep applying to untouched keys. Do not persist whole sections.
8. **Each analysis leaves the next one better informed, and the dossier stays short without
   forgetting.** The analyst reads a stock's background (a standing brief and dated notes) through
   `dossier.py` and writes back what it learned. Past `analysis.dossier_notes` notes, a consolidation
   rewrites them into fewer. It may never delete: retired notes are archived (`archived_at`) and
   restorable, the reader's own notes (`kind = user`) are never rewritten and outrank the model's, and a
   note dated in the future is not offered for rewriting at all, so each one survives as it is. Keep the dossier text: it is meant to
   be read and corrected by a person.
9. **The password never leaves the server.** `access.py` keeps a salted scrypt digest in its own settings
   section, which the Settings API does not read. Do not add it to `Settings` or to any response.

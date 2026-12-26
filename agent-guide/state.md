5. **One process, one SQLite file.** No queue, cache server or second service. If a feature seems to
   need one, the feature is probably too big for this product.
   Check `user_version` before applying schema changes and stamp only a successful migration.
   A file is stamped 1 until the first watch signed with `wait_review`, which raises it to 2 in the
   transaction that files it (`Store.add_event_watch`) and for good. Releases that would ignore the
   term accept only 1. A new signed term an older release would ignore needs the same treatment.
   Use `advisor.backup` for online snapshots of committed WAL data. Verify the snapshot
   independently. The isolated recovery copy disables writes, retires permissions and
   holds uncertain deliveries. Never infer non-delivery from a missing record in a copy.
   The service only reads the names of the snapshots and the word a drill leaves beside them
   (`backup.DRILLED`), to say when copies stop arriving or one could not be read back.
   A health check must work independently of a blocked service loop and cannot place orders.

   Save an alert and its chosen channels in the same transaction. Claim one attempt for each
   destination, honour current mute and delivery rules, and recheck the destination before a
   send. Retry only a confirmed failure to connect. A timeout after sending or an interruption
   has an unknown outcome and requires manual review. Never use alert retries for broker writes.
   On New York weekends and scheduled full NYSE holidays, record automatic alerts silently,
   including urgent ones. Only a normal intraday entry or exit result identified by the desk
   can bypass the calendar. Persist that distinction with the destination. Check the date at
   enqueue and dispatch, expire retries due on a day off, and never flag an intentional skip as
   a failed delivery. Keep the unread count and health probe exit status. A fresh check can
   report a continuing problem on a trading day. Never replay a suppressed warning.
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
   Store only the digest of a dashboard session with its expiry. Logout revokes the session
   on the server and a password change revokes all. A restored copy accepts no old session.
   A signed-in reader can mint a read-only token once. Keep only its keyed digest and
   management metadata outside Settings. Revoke on password change, removal and recovery.
   Never fall back to a cookie with a reader token. Allow only three rate- and size-limited
   GET feeds under `/api/open/v1/`, with explicit columns, no prose, no cache or CORS.

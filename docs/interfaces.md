# Read-only API

[简体中文](zh/interfaces.md)

In **Settings → Access and orders**, set a dashboard password and create a named read-only token. Copy it at once and keep it private. No token exists by default. The server stores only a digest and shows the name, creation time and last use. Keep up to 20 tokens. Revoke one there, or change or remove the password to revoke them all. Restoring a backup also clears them.

Use the local address below or your own trusted HTTPS endpoint. Read the token into a shell variable without putting it in shell history. Never put it in a URL.

```bash
read -rs TOKEN
curl --fail -H "Authorization: Bearer $TOKEN" 'http://127.0.0.1:8600/api/open/v1/advisories?limit=10'
unset TOKEN
```

Only GET under `/api/open/v1/` works. Each response is a JSON array, newest record first. Every row includes `id` (record number), `symbol` (null for a general alert) and `created_at` (UTC). The only query parameter is `limit`, from 1 to 100, default 20.

| Path | Additional fields |
| --- | --- |
| `advisories` | `stance` (decision code), `conviction` and `importance` (scores) |
| `plans` | Latest version per stock. `id` is the advisory number, `suspended` is 1 after a split and 0 otherwise, `due_steps` counts steps recorded as due |
| `alerts` | `level` (priority code), `advisory_id` (linked advisory number or null) |

The summaries exclude prose, personal notes, accounts, positions, prices, amounts, orders and credentials. A token cannot open dashboard pages or call dashboard APIs. Responses use `no-store` and grant no cross-origin access. An invalid token returns 401, unsupported methods return 403 and a bad limit returns 400. After 60 requests per token in a rolling minute, wait before retrying (429).

## Export an audit archive

Sign in and open **Logs → Export audit archive**. Enter one stock symbol and inclusive UTC dates, then click **Download archive**. Only a password-protected dashboard session can download it. Keep the ZIP private even with account numbers masked and links removed.

1. Start with `timeline.json` or `timeline.csv` (UTF-8 with BOM). The latter quotes potential spreadsheet formulas as text. Times have one-second resolution. The sequence of events in the same second may be ambiguous.
2. Find the order request and latest receipt in `orders.json`. A pending record precedes dispatch. A submission alone does not establish a fill. Match `client_order_id` to `standing_orders.json` for the terms the reader confirmed and, where applicable, `watch_id` to `event_watches.json` for the document and result. For parallel strategies follow `portfolio_children` to the position and grant.
3. For an advance order, follow `signed_advisory_id` and `signed_step_id` to the plan and step the reader confirmed. Each later transfer has its own `inherited` event. The latest assignment is `advisory_id` and `step_id`. If the earliest surviving plan postdates the signature, the original references are null. Find the corresponding versions in `advisories.json`. Read `analysis.original_stance` when present, `analysis.guardrails`, the resulting stance and `analysis.plan`. Compare successive versions and check `context.sources`, `context.evidence`, the research memo, plan steps and alerts. The archive includes earlier linked evidence where available. Current rows reflect the snapshot at export, including any later updates. `audit_changes.json` records changes to the status of orders, authorisations, disclosure watches and plan steps, and to plan sizing or execution choices, since this feature was installed. For the records in the archive it includes status changes outside the dates you chose.
4. Check `missing.json` for empty categories, missing links, fields withheld for privacy, and orders, authorisations, disclosure watches, plan steps and strategy positions with unavailable intermediate states. Older overwritten states cannot be recovered. An unlinked order is not attributed to a plan merely because it was nearby in time. Missing receipts leave delivery uncertain. Verify each file against `manifest.json` (SHA-256, excluding the manifest itself). These hashes check file integrity, not authorship.

One export runs at a time. Each covers at most 366 calendar days, 5,000 records, 8 MiB of input and 16 MiB of uncompressed files. The database read has a 10-second budget. Shorten the range if a limit is reached.

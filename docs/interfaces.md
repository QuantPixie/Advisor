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

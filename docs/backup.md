# Online backups and restore drills

Languages: [English](backup.md) | [中文](zh/backup.md)　·　[Back to the README](../README.md)

## Before an upgrade and at least daily

Use the installed project environment on a Unix host. Supply the actual database path. SQLite's online
backup reads an existing database read-only, including committed changes still in its WAL. Leave the
live database and its side files together. Copying just the live main file can lose orders.

Mount a **separate encrypted drive** first. Create a dedicated directory per database there. Use
trusted paths owned by the service user, directories mode `0700`, files `0600`, no symlinks. The tool
requires hard links and directory sync. It compares device IDs, which cannot prove physical separation
or encryption. Use `--allow-same-device` only for local tests. The tool does **no encryption**. Snapshots
include settings, credentials and trading permissions. Protect the volume and recovery keys separately.
Back up external configuration (including `.env`) separately under encryption.

From the project directory, replace the examples with your paths.

```bash
uv run --no-sync python -m advisor.backup --language en create /srv/example/data/advisor.sqlite3 /mnt/encrypted/advisor
uv run --no-sync python -m advisor.backup --language en drill /mnt/encrypted/advisor --max-age-hours 36
```

Creation checks a private temporary copy before publishing a standalone file atomically without
replacement. Keep its UTC start time and SHA-256 in the filename. The checksum detects accidental
changes. Use trusted media because anyone who can change the file can also rename it.

A drill restores the newest snapshot into a temporary directory on that drive, verifies its checksum,
runs SQLite `quick_check` and `foreign_key_check`, then removes the temporary copy. Compare the JSON
table counts and `last_order_update` with the creation log. This records the latest local order status
update, possibly null. It does not prove a broker fill. No command loads service settings, migrates
the database, starts the service or contacts a broker.

## Schedule and monitor

The example user units in [systemd](systemd/) are inactive until installed. After checking a manual run,
adapt both service working directories (default `%h/QuantPixie`, with the project installed in `.venv`).
Create `~/.config/quantpixie/backup.conf` with mode `0600` containing only the two absolute paths.

```ini
SOURCE=/srv/example/data/advisor.sqlite3
VAULT=/mnt/encrypted/advisor
```

To opt in, copy the four units into `~/.config/systemd/user/`, then run
`systemctl --user daemon-reload` and
`systemctl --user enable --now quantpixie-backup.timer quantpixie-drill.timer`.
The timers run daily at 02:15 and Sundays at 04:15 local time, catching up missed runs at activation.
Ensure the user manager runs unattended and the drive stays mounted. Check `systemctl --user list-timers`
and `journalctl --user -u quantpixie-backup.service -u quantpixie-drill.service`.
A failed drill never silently selects an older copy.

After a first manual backup you can set `ADVISOR_BACKUP_DIR` to the backup directory in the service's
environment and restart it. The service then looks at the newest snapshot's filename every hour. It
raises a notice once nothing has arrived for 36 hours and repeats it weekly while that lasts.

Every drill leaves its result in `last-drill.json` in the backup directory, which the service reads too.
A failed drill raises a notice with the reason and the time of the last one that passed. So does a last
pass more than 8 days old with no newer result. Either is repeated weekly while it lasts. Anything found
during quiet hours, or just before them, is raised when they end. Without a result file there is no
notice, so run a drill by hand after enabling the timers. The service never reads a snapshot. The journal
has the details.

On New York weekends and full NYSE holidays the dashboard records backup problems silently.
A fresh check on a trading day can report a problem that persists.

When a backup or a drill fails, preserve suspect files and check the mount, permissions, free space for
a full extra copy and database locks.

Choose a shorter interval if a day of lost order history is unacceptable. Keep at least seven daily
and four weekly copies plus the pre-upgrade snapshot. Monitor space and arrange retention separately.
These commands never prune published snapshots.

## Recover into isolation

Use a fresh private empty directory on encrypted storage. Replace SNAPSHOT with the complete filename.

```bash
uv run --no-sync python -m advisor.backup --language en restore /mnt/encrypted/advisor/SNAPSHOT /mnt/encrypted/recovery
```

This only creates `recovered.sqlite3`. Keep it disconnected from the service and broker. Before any
cutover, stop writers and preserve the current database with its WAL and side files. Verify schema and
application compatibility on isolated copies. Downgrades are not guaranteed. Only consider reverting to
the pre-upgrade snapshot if there were no later writes or broker activity. Otherwise reconcile all
orders, approvals and fills with original broker receipts first and prefer a forward repair. Never
overwrite the live database, replay an order or resume trading on the strength of a snapshot. Review
credentials, outstanding orders and trading authority before reconnecting.

The report includes the SQLite schema version. An unnumbered database starts at zero.
This release stamps version 1 after successful migrations. Signing the first 10-Q or 10-K
authorization with **Submit once both agree** raises it to 2, and revoking that authorization does not
lower it. Development builds that know only version 1 do not understand this choice and refuse a
version 2 database. A database that never held such an authorization stays at version 1. This release
refuses versions above 2 before modifying the database.
Release 1.0.0 has no version check. It opens a version 2 database, ignores the choice and submits on
the first reading alone. After updating, never open the same data with 1.0.0 again.
Both a drill and a restore clear dashboard sessions and disable trading switches **in the
recovery copy only**. The original snapshot retains the settings. The copy retires outstanding
advance permissions, including event watches and recurring mandates. Discovery and paid event monitoring are switched off. It blocks open intraday
positions for review and holds pending notifications for manual verification. A missing receipt
in a snapshot cannot show that an order or message never went out. Check orders and positions
with the broker and review delivery history before approving anything again. These local changes
do not cancel orders or manage exits at the broker.

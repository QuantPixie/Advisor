# Keep Advisor running

[中文](zh/always-on.md) · [README](../README.md)

Run Advisor on another machine that stays powered on and awake to keep checking prices and news after you shut down your laptop. Keep one active service for the account’s advance orders. Check existing grants and broker orders before moving. Select **Connect to server** in the desktop app. The image build, restart and subscription login still need testing on a real host.

- **Spare computer**. Install Docker and Compose, plug in the computer, disable automatic sleep and check what closing the lid does. Enable Docker at startup. Some desktops require a sign-in first.
- **NAS**. Check for Linux container and Compose support. Keep the named volume on local storage. Avoid SMB and NFS for the running SQLite database. Published builds target x86-64. ARM systems require a local build and dependency checks.
- **Small cloud host**. Choose a persistent Linux server with encrypted storage and private networking. Keep port 8600 closed in the firewall. Only use a trusted host. Administrators can read configuration, subscription data and broker credentials.

## Start and check

From the root of a trusted checkout, run these commands in Bash. Generate a long password with a password manager (minimum eight characters). Recreate the container after changing the fixed password. Keep passwords out of shell history and never share expanded Compose configuration.

```bash
read -rsp 'Advisor password: ' ADVISOR_PASSWORD && echo
export ADVISOR_PASSWORD
docker compose up -d --build
docker compose ps
docker compose exec advisor python -m advisor.health /var/lib/advisor
```

Open <http://127.0.0.1:8600> on the host and check that it requires login. For remote setup, use `ssh -L 8600:127.0.0.1:8600 user@host`. The `advisor-data` volume holds the data. Reboot the host, check for automatic startup and a healthy status in `docker compose ps`, then verify the watchlist, recent quotes and broker receipts. A deliberately stopped container stays stopped. Heartbeats cannot establish quote freshness or model availability. An unhealthy status alone does not restart a container.

## Connect a model and a phone

The image includes the desktop build's pinned OpenCodex. Choose the standalone instance in Models and run the commands below on the host. Follow the provider's browser prompts and check the status. Subscription terms and usage charges depend on the provider.

```bash
docker compose exec -e ADVISOR_PASSWORD= advisor advisor opencodex login codex
docker compose exec -e ADVISOR_PASSWORD= advisor advisor opencodex status
```

Container logins are separate from the host and live in `opencodex/home/` on the volume. Browser callbacks to container loopback may fail. Prefer a provider-supported device code flow if available. Otherwise use a [native installation](models.md). Keep the OpenCodex ports private and personal configuration directories outside the container.

Join the phone and host to a private network such as Tailscale. Restrict access to your own devices. On the host use Tailscale Serve to provide a private HTTPS URL for `http://127.0.0.1:8600`. Keep Funnel disabled. Export the HTTPS origin as `ADVISOR_PUBLIC_URL` and run `docker compose up -d` again. Sign in from your phone, then disconnect from the private network and verify the site becomes unreachable. Alerts use this URL.

## Back up and upgrade

Daily and before upgrades follow the [backup guide](backup.md) with a separate encrypted disk. Verify the mount and use a dedicated directory owned by the container user (default UID 10001) with mode 0700.

```bash
docker compose run --rm --no-deps -v /mnt/encrypted/advisor:/vault --entrypoint python advisor -m advisor.backup create /var/lib/advisor/advisor.sqlite3 /vault
docker compose run --rm --no-deps -v /mnt/encrypted/advisor:/vault --entrypoint python advisor -m advisor.backup drill /vault
```

Keep passwords and external configuration separately. Restore only in isolation and never reuse saved authorizations. Upgrade by checking out a trusted version in the same directory and repeating the startup checks. For a published GHCR image export `ADVISOR_IMAGE` as `ghcr.io/quantpixie/advisor:sha-FULL_COMMIT_ID`, run `docker compose pull`, then `docker compose up -d --no-build`. Avoid `docker compose down -v`, which removes the data volume.

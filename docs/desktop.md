# Desktop installation

[中文](zh/desktop.md) · [GitHub Releases](https://github.com/QuantPixie/Advisor/releases)

Download the installer for your operating system and processor from a published release. Preview packages are available as GitHub Actions artifacts to repository members. Download `SHA256SUMS.txt` from the same release or build if you want to verify the file.

The Rust desktop app uses Tauri 2 and the system WebView to display your dashboard. To connect to an existing server, install just the app. To run Advisor locally, add the runtime when prompted.

| System | Package | Install |
| --- | --- | --- |
| macOS 14 or later, Apple silicon | `QuantPixie-Advisor-mac-arm64.dmg` | Open the DMG and drag **QuantPixie Advisor** into Applications. |
| macOS 14 or later, Intel | `QuantPixie-Advisor-mac-x64.dmg` | Use the Intel DMG and drag the app into Applications. |
| Windows, x64 | `QuantPixie-Advisor-windows-x64.exe` | Run the NSIS installer and open **QuantPixie Advisor** from Start. |
| Debian or Ubuntu, x64 | `QuantPixie-Advisor-linux-amd64.deb` | Run `sudo apt install ./QuantPixie-Advisor-linux-amd64.deb` to install the app and its dependencies. |
| Linux, x64, standalone binary | `QuantPixie-Advisor-linux-x64.tar.gz` | Extract with `tar -xzf QuantPixie-Advisor-linux-x64.tar.gz` and run `./quantpixie-advisor`. |

macOS uses the system WKWebView. Preview builds without credentials have an ad hoc signature and are not notarized. If macOS blocks the app, verify the download first, then use **System Settings → Privacy & Security → Open Anyway** for this app. Windows uses WebView2 101.0.1210.32 or later. The installer needs internet access to install or update WebView2 if necessary. Windows preview packages without credentials have no publisher signature and may show a SmartScreen prompt.

The Linux archive contains only the executable. It requires GTK 3, WebKitGTK 4.1 and Ayatana AppIndicator on the host. The corresponding Debian or Ubuntu packages are `libgtk-3-0`, `libwebkit2gtk-4.1-0` and `libayatana-appindicator3-1`. The app ships without a browser engine.

To compare checksums, use `shasum -a 256 FILENAME` on macOS, `Get-FileHash -Algorithm SHA256 FILENAME` in PowerShell, or `sha256sum FILENAME` on Linux. The printed hash should match the corresponding line in `SHA256SUMS.txt`.

## Choose where Advisor runs

- **On this computer** starts Advisor on a loopback address. Choose **Continue** to download the matching runtime the first time it is needed. Advisor verifies the archive before installing it and reuses it afterward. If the download fails, try again or select **Use archive…** and choose the `QuantPixie-Advisor-Runtime-*.tar.gz` file for your platform from the same build. This also works with a GitHub Actions preview or a private release whose assets you downloaded after signing in. The desktop app does not ask for your GitHub credentials. You do not need to install Python or run a separate server.
- **Connect to a server** opens the dashboard at the address you supply without downloading local components. Enter its HTTPS origin, for example `https://advisor.example.com`. Plain HTTP is accepted on local loopback only. Sign in as you would in a browser. The server owns your connections, data, alerts and orders in this mode.

The dashboard and the tutorial work without a model. To have news and analyses written on this computer you need two tools. **Codex CLI** runs the models. The default settings require it, and only a switch to Claude Code does without it. **OpenCodex** signs in to your model accounts. Skip it if you already run your own. In the connection window, select **On this computer**, expand **Optional local tools** and choose the matching install button. They download separately. You can also choose **Use archive…** in either dialog and select the matching `QuantPixie-Advisor-OpenCodex-*.tar.gz` or `QuantPixie-Advisor-Codex-*.tar.gz` from the same build. If local Advisor is running, quit and reopen it after installing. The first time, go to step 2 of **Overview → Setup guide**, choose **Use the dashboard's own instance**, then **Sign in to a model account**, and run the test once you are signed in. Your model and account choices are unchanged. Keep using your existing OpenCodex installation in shared mode if that is how you connect. Connect market data and model services in Settings. Those services still need their own access credentials and network connections. See [Data and broker connections](connecting.md) and [Models](models.md).

Switch with **QuantPixie Advisor → Change connection…**. Local and remote mode keep separate browser sessions. You may need to sign in again after an upgrade. Local Advisor keeps using `advisor-data` in the same per-user configuration folder. By default this is `%APPDATA%\QuantPixie Advisor` on Windows, `~/Library/Application Support/QuantPixie Advisor` on macOS and `$XDG_CONFIG_HOME/QuantPixie Advisor` on Linux, with `~/.config` as the fallback. The desktop app creates its own data directory and does not take over a separate Advisor server's database.

Closing the dashboard keeps local Advisor running. Reopen it from its dock, taskbar or tray icon. **Quit Advisor** stops the local service. On exit, scheduled alerts and checks for orders you confirmed in advance stop. Orders already at the broker remain there. Sleep and shutdown also interrupt the local service. If you need monitoring while your computer is off, host Advisor on a machine that stays on and choose **Connect to a server**.

## Update to a new version

1. Choose **Quit Advisor** from the **QuantPixie Advisor** menu or the tray icon. While it is closed, prices and news are not checked and orders confirmed in advance cannot trigger. Orders already at your broker stay in force.
2. Download the new installer and install it as in the table above, replacing the old version. With the Linux archive, replace the old `quantpixie-advisor` file.
3. Open the app. If you had installed OpenCodex or Codex CLI, expand **Optional local tools** and install them again first, because they have to match the version of the app. Your model accounts and settings are still there.
4. Choose **Continue** and then **Download** to install the runtime for this version. If you connect to a server, skip steps 3 and 4. The dashboard opens directly.

Your watchlist, plans, settings and connections are in `advisor-data` and carry over. To keep a copy, duplicate that whole folder after step 1. It holds credentials and trading approvals, so look after the copy as you would the original. When you update from 1.0.0 and have a dashboard password, you sign in once more with the same password.

Components of the old version stay in the `advisor-runtime` folder next to it and take up several hundred MB. Once the new version opens normally, you can delete the older folders by date. If you delete one too many, the app downloads it again when it is needed.

Do not open the same data with 1.0.0 after updating. See [Backup and recovery](backup.md#recover-into-isolation) for the reason.

## Build on a supported system

Use Node.js 24, uv and stable Rust on a host matching the target architecture. Install the [Tauri 2 prerequisites](https://v2.tauri.app/start/prerequisites/) for your platform, including Xcode Command Line Tools on macOS or Microsoft C++ Build Tools and WebView2 on Windows. The workflow builds on macOS 15, Windows Server 2025 and Ubuntu 22.04. On Ubuntu, install the build libraries with `sudo apt install build-essential libssl-dev libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev`.

Run these commands from the repository root.

```sh
cd desktop
npm ci --ignore-scripts
npm ci --prefix ocx --ignore-scripts
npm run prepare-runtime
npm run package-runtime
npm test -- --release
npm run dist
node checksums.mjs dist --include-runtime
npm run smoke
```

Use `npm start` to open the desktop app from source. The build verifies the CPython archive, installs locked dependencies and builds the current Advisor wheel. `package-runtime` archives the local runtime, OpenCodex and Codex CLI separately. The desktop build embeds their version, platform, size and SHA-256 from `runtime-manifest.json`. Rebuild the app after changing any component. For offline installation, use the files listed in `SHA256SUMS.txt` from the same `dist` directory.

`npm run smoke` installs and verifies all three components in a temporary directory, starts a local demo service, whose data goes in the `demo` folder of its data directory, and checks the dashboard and service status. Add `-- --executable PATH` to test an installed binary. Linux CI also compares the executables from the DEB and the tarball byte for byte.

Pushes to `main` and `dev` run CI without building installers. For a preview, open **Actions → Desktop packages → Run workflow** and choose the branch and platform. Choose one platform to save storage, or keep `all` for all four. Preview artifacts expire after seven days.

Pushing a tag such as `desktop-v1.1.0` builds all four platforms. Once all packages pass their checks and the tag matches the desktop version, the workflow creates a draft release.

## Signing a release

Check the release notes or the build's `SIGNING.txt` for **your platform**. Only desktop tags and manual builds run this workflow. Each platform needs its entire group of GitHub Actions repository secrets. Missing values produce an explicitly unsigned preview (ad hoc on Mac). With complete credentials a signing or verification failure blocks that build and the draft release. Use trusted refs and disposable runners only. Keep certificates out of the repository.

- **Mac**. Enroll with [Apple](https://developer.apple.com/programs/enroll/) and request a [Developer ID Application certificate](https://developer.apple.com/developer-id/). Set `MAC_P12_BASE64` to the base64 export of the certificate and private key, `MAC_P12_PASSWORD` to its export password, `MAC_TEAM_ID` to the matching team ID, `MAC_APPLE_ID` to the account email and `MAC_APP_PASSWORD` to an [app-specific password](https://account.apple.com/). The job signs the app and native code in the three downloadable components with hardened runtime, submits the components and DMG to Apple and staples the DMG. Tar files cannot carry staples. First launch may need network access. Verify the DMG with `xcrun stapler validate FILE.dmg` and the mounted app with `codesign --verify --strict --deep "QuantPixie Advisor.app"` and `spctl --assess --type execute "QuantPixie Advisor.app"`.
- **Windows**. Obtain a code signing certificate from a [certificate authority](https://www.digicert.com/signing/code-signing-certificates). This path requires a policy permitting a password-protected PFX including the private key on a hosted runner. Hardware-only and cloud-only keys cannot be used here. Never export a restricted key. Set `WINDOWS_PFX_BASE64` to the base64 file and `WINDOWS_PFX_PASSWORD` to its password. Check `Get-AuthenticodeSignature .\QuantPixie-Advisor-windows-x64.exe` for Valid and the expected publisher. CI checks the installed program too. The separately downloaded archives are verified by hash.

Fees, eligibility and approval times are up to the issuer.

### Mac release checklist

- [ ] Test the signed, notarized build on both Apple silicon and Intel. Install the matching optional Codex CLI through the app, start it under hardened runtime and run an offline task against a fake provider. Check for system denials and unexpected exits. A version check alone does not exercise this path.
- [ ] Record the OS, architecture, component hash and outcome. Whether Codex needs JIT permission is **still unverified**. Only Bun has that entitlement. Investigate any failure before considering a change.

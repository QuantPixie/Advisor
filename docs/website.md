# QuantPixie website

[中文](zh/website.md) · [Back to the README](../README.md)

The public site runs on [quantpixie.com](https://quantpixie.com/) in English and at
[/zh/](https://quantpixie.com/zh/) in simplified Chinese. The homepage starts with an interactive,
simulated research case. It never reads from a running Advisor. The [read-only paper portfolio](paper-demo.md) uses the Advisor dashboard to show selected research alongside the agent’s independent account.

## Edit the site

Use the `website/` directory in the full Git checkout. The site is independent of the Python and
desktop packages. Use Node.js 22.19 or later and npm.

```sh
cd website
npm ci
npm test
npm run dev
```

If the machine still uses Node 20, npm can run a temporary Node 22 without changing your system
installation. In `website/`, use the following equivalent commands. Use the same prefix for
subsequent npm scripts or for the locally installed Wrangler CLI.

```sh
npx --yes --package=node@22.24.0 -- npm ci
npx --yes --package=node@22.24.0 -- npm test
npx --yes --package=node@22.24.0 -- npm run dev
```

Open [the local Worker](http://127.0.0.1:8794/). In a second terminal in `website/`, run
`npm run build` after edits. The build replaces the contents of `dist/`. To check both themes,
languages, responsive layouts, access by keyboard and read-only controls, run these commands.

```sh
npx playwright install chromium
npm run test:browser
```

Alternatively set `CHROMIUM` to an installed Chrome executable. To check another installed
Playwright engine, set `BROWSER` to `webkit` or `firefox`. Set `SCREENSHOTS` to an output directory
outside `dist/` to record previews.

- `scripts/build.mjs` writes paired pages, metadata and a sitemap. `scripts/hero.mjs`,
  `scripts/product.mjs` and `scripts/pages.mjs` keep both languages together. Maintain the original
  anchors for features, views, safety, sources and setup.
- `scripts/demo.mjs` builds the public viewer from the adjacent `advisor/web/` directory. It copies
  the shared pages, fonts and styles and substitutes the session, transport and public panels
  from `readonly/`. The public build has no path to the private API. Local browser tests inject
  fictional snapshots. On a public URL, tests read the deployed snapshots.
- `scripts/sources.en.json` and `scripts/sources.zh.json` preserve the former site's provider
  comparison. Update both and the verification date when the underlying checks change.
- `scripts/views.mjs` draws the product previews as SVG using the demo cases. The overview and stock
  views switch to a stacked layout on smaller screens. Keep screenshots in the documentation only.
  Keep credentials, account data, the Advisor database and private project files out of the public directory.
- The [brand page](https://quantpixie.com/brand/) has SVG logos and downloadable artwork.
  The Q and spark in `assets/mark.svg` share one ink, black or white, with the outlined
  `assets/wordmark.svg`. Keep the symbol in sync with the dashboard, desktop setup and app icons.
  Use blue for actions and links. `assets/style.css` defines type, colors and motion.
- At build time, `scripts/terrain.mjs` renders the particle ridge at two widths. `scripts/hero.mjs`
  draws the candles, moving point and drifting particles along the same fictional price path.
  The homepage pauses animation off screen or in a hidden tab and starts still when reduced motion
  is enabled. Check all three event links by touch and keyboard with motion paused. After artwork
  changes, run `npm run social` with Chinese fonts installed, then rebuild and check both share cards.

## Publish and verify

Worker `quantpixie-web` serves `quantpixie.com/*` over the existing proxied apex record. The Worker
serves its own static assets. Keep the apex proxied. Subdomains are outside this route.
Every page and direct asset request reaches the Worker first so HTTP requests redirect to HTTPS.
Include asset traffic when checking Worker request usage. The asset headers keep the browser on first party resources and ask the proxy to leave HTML
unchanged. Neither the Worker nor the build needs a brokerage account, model credentials or API secrets.

From `website/`, check `npx wrangler whoami`. If needed, authenticate in your own terminal with
`npx wrangler login --device`. Use the account with access to the zone, Worker scripts and routes.
Check the current version before deployment.

```sh
npx wrangler deployments list
npm run deploy
SITE_URL=https://quantpixie.com npm run test:browser
```

Verify both homepages, mobile navigation, redirects, static files, 404s and the paper portfolio. The retired community, pricing and cloud routes return 410 in both languages. Check navigation, stock details, languages, both views and the download link. Restricted actions should only offer the download.

The Worker binds `STORE` to the SQLite Durable Object `DemoSnapshot` with separate instances for paper and research. It accepts independent Base64 Ed25519 public keys in `VERIFY_KEY` and `VERIFY_RESEARCH` respectively. Preserve both bindings on every deployment. Configure it through an untracked deployment configuration or the CLI. An absent key disables its own feed. Test the data boundary with `npm test`. Each private key stays with its own publisher. See [paper operations](paper-demo.md).

After verifying the public desktop release and all checksums, set `DESKTOP_PREVIEW=desktop-v1.0.0` for the build and deployment to enable direct downloads. Without it the site offers the source ZIP and setup guide. Publish the software separately. A deployment creating a Durable Object requires an initial migration. For a later rollback retain the object and its binding, then repeat the checks. DNS and routes are independent of Worker versions.

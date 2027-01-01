# QuantPixie website

[中文](zh/website.md) · [Back to the README](../README.md)

The public site runs on [quantpixie.com](https://quantpixie.com/) in English and at
[/zh/](https://quantpixie.com/zh/) in simplified Chinese. The homepage follows one fictional company
from a headline to an order, and the example plan shows that plan in full. A page for professionals
lists what has been tested, and the download page walks through the first start. None of them reads
from a running Advisor. The [read-only paper portfolio](paper-demo.md) uses the Advisor dashboard to show selected research alongside the agent’s independent account.
The [online tutorial](https://quantpixie.com/demo/guide/) is the dashboard’s own [tutorial](first-plan.md), so visitors can practise without installing anything.

The [public track record](paper-demo.md#public-track-record) lives at `/demo/#/results` and `/zh/demo/#/results`. Upgrade the display backend and the site's catalog checks before updating the renderer and publisher. Verify total, underperforming, pending and missing counts in both languages and open matching reports from the list. Only the separate library publisher records receipts.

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
languages, responsive layouts, access by keyboard and read-only controls, run these commands. They
need the Python environment from `uv sync --locked` too, which builds the fictional snapshots.

```sh
npx playwright install chromium
npm run test:browser
```

`npm run test:local` does the same in one step, as CI does. It builds the site, serves it on a free
port and stops the Worker afterwards, so no second terminal is needed.

Alternatively set `CHROMIUM` to an installed Chrome executable. To check another installed
Playwright engine, set `BROWSER` to `webkit` or `firefox`. Set `SCREENSHOTS` to an output directory
outside `dist/` to record previews.

- `scripts/build.mjs` writes paired pages, metadata and a sitemap. Both languages of a text stand side
  by side in `scripts/hero.mjs`, `home.mjs`, `plan.mjs`, `pro.mjs`, `download.mjs` and `pages.mjs`.
  Maintain the original anchors for features, views, safety, sources and setup.
- `scripts/example.mjs` holds the figures of the fictional company. The homepage, the example plan and
  the share cards read them from there. The tests compare its limits, its button labels and the rule
  on manipulation risk with the dashboard’s code, so change both together.
- `scripts/compare.json` holds the comparison by type of product, with an official source for every
  cell. The build leaves the comparison out 120 days after the date in `checked`, and a page that is
  already online hides it then. Open every source again before you change that date.
- The broker table on the professional page is read from `docs/broker-trials.json`, which
  `tests/support/broker_table.py` writes from the trial records.
- `scripts/demo.mjs` builds the public viewer from the adjacent `advisor/web/` directory. It copies
  the shared pages, fonts and styles and substitutes the session, transport and public panels
  from `readonly/`. The public build has no path to the private API. Local browser tests inject
  fictional snapshots. On a public URL, tests read the deployed snapshots.
- `scripts/demo.mjs` builds the online tutorial as well. The dashboard puts the exercise data in place
  of `api.js` with an import map, and the site’s content security policy refuses inline scripts.
  `buildTutorial` therefore copies the tutorial’s modules once more to `dist/static/guide/` with the
  exchange already made. The build stops if `advisor/web/guide.html` changes its structure.
  `tests/tutorial.mjs` enters from the demo, goes through all ten exercises and checks that no request
  reaches an API.
- `scripts/sources.en.json` and `scripts/sources.zh.json` preserve the former site's provider
  comparison. Update both and the verification date when the underlying checks change.
- `assets/shots/` holds the screenshots of the five steps on the homepage. They come from the real
  dashboard with a fictional company, a stand-in broker and a fake model. When a page they show has
  changed, take them again [as described below](#take-the-screenshots-again). Keep credentials, account
  data, the Advisor database and private project files out of the public directory.
- The [brand page](https://quantpixie.com/brand/) has SVG logos and downloadable artwork.
  The Q and spark in `assets/mark.svg` share one ink, black or white, with the outlined
  `assets/wordmark.svg`. Keep the symbol in sync with the dashboard, desktop setup and app icons.
  Use blue for actions and links. `assets/style.css` defines type, colors and motion.
- At build time, `scripts/terrain.mjs` renders the particle ridge at two widths. `assets/home.js`
  draws the light that runs from the summit to the three outcomes. The homepage pauses animation off
  screen or in a hidden tab and starts still when reduced motion is enabled. Check all three outcomes
  by touch and keyboard with motion paused. After a change to the artwork or the headline, run
  `npm run social` with Chinese fonts installed, then rebuild and check both share cards.

### Take the screenshots again

Install the website’s Node packages first, then run this from the root of the repository. Set
`CHROMIUM` to an installed Chrome if Playwright has no browser of its own.

```sh
uv run python tests/browser/site_shots.py
```

It starts the dashboard twice on this computer, once in each language, with temporary data and a fixed
clock. The article, the filing and the order pass through the service’s own code, and no model, broker
or data source is called. It writes 40 pictures and `shots.json`, which lists the text in each picture.
`npm test` refuses a missing picture, a ticker other than the fictional one, and figures that differ
from the example plan. Look at the pictures in both languages, both themes and both widths before you
commit them.

## Publish and verify

Worker `quantpixie-web` serves `quantpixie.com/*` over the existing proxied apex record. The Worker
serves its own static assets. Keep the apex proxied. Subdomains are outside this route.
Every page and direct asset request reaches the Worker first so HTTP requests redirect to HTTPS.
Include asset traffic when checking Worker request usage. The asset headers keep the browser on first party resources and ask the proxy to leave HTML
unchanged. The build uses no credentials. The Worker has no access to a broker or model.

From `website/`, check `npx wrangler whoami`. If needed, authenticate in your own terminal with
`npx wrangler login --device`. Use the account with access to the zone, Worker scripts and routes.
Check the current version before deployment.

```sh
npx wrangler deployments list
npm run deploy
SITE_URL=https://quantpixie.com npm run test:browser
```

Verify both homepages, mobile navigation, redirects, static files, 404s, the paper portfolio and the tutorial. Check navigation, stock details, languages, both views and the download link. Try a few restricted actions. Their dialog should offer the tutorial and the download, and nothing else.

Addresses of earlier versions of the site redirect in both languages. `/open-source` leads to the
download page. `/pricing` and `/cloud` lead to the answers about cost and about a computer that is
off, and `/community` leads to the homepage.

### Count the visits

The Worker counts how often each page is opened in a day. It keeps one total per page in the existing
Durable Object, under the name `visits-v1`. It sets no cookie, stores no address and cannot tell what
one visitor read. Robots and prefetches are left out. The privacy page says the same, so change both
together.

Only the holder of a private token can read the totals. Make one, keep it in a private file and give
the Worker its SHA-256 as the variable `VISITS_SHA256`.

```sh
mkdir -p ~/.config/quantpixie-website
(umask 077 && openssl rand -hex 32 > ~/.config/quantpixie-website/visits-token)
npx wrangler deploy --var VISITS_SHA256:$(tr -d '\n' < ~/.config/quantpixie-website/visits-token | sha256sum | cut -d ' ' -f 1)
node scripts/visits.mjs 7
```

The last command prints the totals of the past seven days and three ratios between them. The ratios
compare totals, so they do not follow one visitor from page to page. GitHub reports installer
downloads as a running total. The script keeps the first reading of each UTC day in
`downloads.json` beside the token, and counts downloads and visits from the same day. The third ratio
therefore appears from the second day on. Run the script daily for an even record.

The counter writes every 10 seconds at most. The interval grows to a minute after 2,000 visits in a
UTC day and to ten minutes after 10,000. At 50,000 the day's total stops, so read a figure near that
as a minimum. This keeps the counter within the free plan's daily limit for Durable Objects.

### Preserve the demo connection

The public site serves both demo pages at their original addresses. With `DISPLAY_BACKEND=sites`,
`website/sites.mjs` forwards only the named read paths and signed publications to the private
ChatGPT Sites API. The Worker secret `SITES_SERVICE` holds a JSON object with the Site's HTTPS
`origin` and its service `token`. Keep this secret out of builds, source control, command arguments
and browser requests. The gateway drops visitor credentials and rejects redirects.

Preserve the Base64 Ed25519 public keys `VERIFY_VIEW`, `VERIFY_KEY` and `VERIFY_RESEARCH` for the
reviewed display, paper portfolio and research summary respectively. Each publisher keeps its own
private key. The gateway and Site must agree on the public keys and `VIEW_DISTRIBUTION=licensed`.
Keep the Site's existing D1 database, cutover time (`CUTOVER`) and paper inception (`PAPER_START`)
when updating it. Both times are Unix seconds. Check the bindings before switching traffic.
`keep_vars` in `wrangler.jsonc` retains the deployed variables during website updates.

Check the catalog and quote timestamps at `/api/view/index` and `/api/view/pulse` across an update.
Also check that `/api/demo` and `/api/research` return fresh snapshots. Both can return HTTP 200
with `null` when unavailable. Open a stock page directly in both languages and check its chart.
See [paper operations](paper-demo.md) for freshness and withdrawal rules.

With both Sites settings absent, self-hosted installations use the `STORE` binding to the SQLite
Durable Object `DemoSnapshot`. A partially configured or unreachable Site never falls back to
that store. When rolling back, select a version connected to the active data source.

After verifying the public desktop release and all checksums, set `DESKTOP_PREVIEW=desktop-v1.1.0` for the build and deployment to enable direct downloads. Without it the site offers the source ZIP and setup guide. Publish the software separately. A deployment creating a Durable Object requires an initial migration. For a later rollback retain the object and its binding, then repeat the checks. DNS and routes are independent of Worker versions.

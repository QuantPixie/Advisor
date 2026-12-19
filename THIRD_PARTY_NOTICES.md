# Third-party notices

QuantPixie Advisor is licensed under the MIT License ([LICENSE](LICENSE)). It distributes
libraries and fonts with its front end, unmodified, under `advisor/web/vendor/`, each under its own terms:

| File | What it is | License |
| --- | --- | --- |
| `lightweight-charts.js` | TradingView Lightweight Charts™ 5.0.9, the published standalone build (`dist/lightweight-charts.standalone.production.js`) | Apache-2.0 |
| `preact-htm.module.js` | htm 3.1.1's standalone build for Preact (`preact/standalone.module.js`): htm bundled with Preact 10 and its hooks | htm: Apache-2.0 · Preact: MIT |
| `fonts/Inter-latin.woff2`, `fonts/Inter-latin-ext.woff2` | Inter, Google Fonts v21, Latin and Latin Extended, variable weights 400–700 | OFL-1.1 |

The JavaScript files and font subsets are byte-for-byte what their upstream sources publish.
When you replace a file, update this notice.

## TradingView Lightweight Charts™

```text
TradingView Lightweight Charts™
Copyright (с) 2025 TradingView, Inc. https://www.tradingview.com/
```

Licensed under the Apache License, Version 2.0; the text is in
[LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt). The library
incorporates parts of [tslib](https://github.com/Microsoft/tslib) (© Microsoft Corporation), which
are covered by the BSD Zero Clause License.

Its license asks that TradingView be named as the product's creator, with a link to
<https://www.tradingview.com/> on the page that shows the charts. The dashboard leaves the library's
own attribution logo on every chart (`attributionLogo`, on by default), which carries that link.
Do not switch it off without putting the notice and the link on the page some other way.

## htm

```text
Copyright 2018 Google Inc.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```

The text of that license is in [LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt).

## Preact

```text
The MIT License (MIT)

Copyright (c) 2015-present Jason Miller

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Inter

Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter).

The dashboard serves these files locally under the SIL Open Font License, Version 1.1
([LICENSES/OFL-1.1.txt](LICENSES/OFL-1.1.txt)).

| File | SHA-256 |
| --- | --- |
| `Inter-latin.woff2` | `7607354f1c7c3affaa83d5efbc70b35528d5f4a9d2976f5537c21a5ffc9caa90` |
| `Inter-latin-ext.woff2` | `8bfb02595f5ea5b0869793008207c2b3cd9f8bebb4760c53f761c23c5d80b110` |

## Public website

The separate [website](docs/website.md) serves the Geist Latin variable font from
`@fontsource-variable/geist` (© 2024 The Geist Project Authors, SIL OFL 1.1) and inlines selected SVGs
from `@phosphor-icons/core` (© 2023 Phosphor Icons, MIT). The wordmark uses outlined Geist lettering.
The build includes both packages’ license texts at
[quantpixie.com/assets/licenses.txt](https://quantpixie.com/assets/licenses.txt).

## Python dependencies

These are installed by `uv sync` from the package index and are not distributed with this
repository. Their licenses, as their own metadata states them:

| Package | License |
| --- | --- |
| anthropic | MIT |
| cryptography | Apache-2.0 OR BSD-3-Clause |
| fastapi | MIT |
| httpx | BSD-3-Clause |
| numpy | BSD-3-Clause (with bundled components under 0BSD, MIT, Zlib and CC0-1.0) |
| pydantic | MIT |
| python-dotenv | BSD-3-Clause |
| uvicorn | BSD-3-Clause |
| websockets | BSD-3-Clause |

## Services

The software talks to services it does not include and whose terms are their own: Alpaca, moomoo,
Tradier, Public.com, tastytrade, Charles Schwab, Webull, TradeStation and Robinhood (market data and
brokerage, with your credentials), Tiingo, Alpha Vantage, Twelve Data, Financial Modeling Prep, EODHD,
Massive, Finnhub, Intrinio, Marketstack and ORATS (read-only market data
under your account's usage terms),
SEC EDGAR, public news feeds, the
model vendors you configure, and [opencodex](https://www.npmjs.com/package/@bitkyc08/opencodex) with
Claude Code when that channel is used. Nothing of theirs is redistributed here.

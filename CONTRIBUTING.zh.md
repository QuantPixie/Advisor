# 参与贡献

语言：[English](CONTRIBUTING.md) | [中文](CONTRIBUTING.zh.md)

谢谢你愿意花时间。这是一个承诺很窄的小产品：替人盯自选股的新闻，把每件事和实测的证据放在一起掂量，告诉人这意味着
什么；人没有确认的订单，一张也不会发出去。欢迎一切让这个承诺保持简单的改动；issue 和 pull request 用中文或英文都可以。

## 动手之前

- **先读 [AGENTS.md](AGENTS.md)。** 里面的不变量不是编码习惯，而是对出钱的那个人的承诺，其中好几条有测试守着。
  见[代码结构](docs/zh/code-layout.md)和[模块与测试对照表（英文）](agent-guide/modules.md)。
- **大的改动先商量**，会放松某条不变量的改动更要先商量：写代码之前先开一个 issue，把要解决的问题说清楚。
- **安全问题不要开 issue。** 请按 [SECURITY.md（英文）](SECURITY.md) 私下报告。

## 环境

需要 Python 3.12 或更新的版本，以及 [uv](https://docs.astral.sh/uv/)。前端没有构建步骤。

**先试试演示。** 设置 `ADVISOR_DEMO=1` 启动，不用填凭证，也不调用模型，不花额度。研判和回答是内置示例，
价位按模拟行情算出，页面上都标着「示例」。断网也能用。演示模式不下单，数据单独存在数据目录下的 `demo` 文件夹，
不会动到你正式的记录、设置和密钥。想用自己的模型试模拟行情，再加上 `ADVISOR_DEMO_MODELS=1`，这时会消耗额度。只想看看界面，可以打开[只读研究台](https://quantpixie.com/zh/demo/)。

```bash
uv sync --locked
ADVISOR_DEMO=1 uv run advisor    # http://127.0.0.1:8600，模拟行情和示例回答，不需要任何密钥
```

未接入数据源和券商时，演示行情、期权链和持仓均为模拟，新闻和公告仍可来自真实来源。已接入券商时请单独核对账户。模型设置见
[模型与 OpenCodex](docs/zh/models.md)。运行 Python 一律用 `uv run python`，不要直接用 `python`。

## 检查

```bash
uv run pytest
uv run ruff check advisor paper_demo public_research tests
uv run ruff format --check advisor paper_demo public_research tests
uv run --offline --no-sync mypy
```

先用 `uv sync --locked` 安装依赖，提交前运行上面的离线 mypy 命令。
`pyproject.toml` 的 `[tool.mypy]` 列出了检查范围，涵盖访问控制、恢复、提醒、用量和分析的部分模块。
mypy 会读取导入模块的类型，只报告清单内的错误。新纳入的文件应在两个 Python 版本上都通过检查。

[CI](.github/workflows/ci.yml) 在 Python 3.12 和 3.13 上运行以上检查，另用 Node.js 24 运行
`(cd website && npm ci && npm test)`。CI 还会运行 `tests/browser/*.mjs` 中的所有看板用例。
在 Linux 上执行 `uv sync --locked` 后，用下面第一条命令安装浏览器，只需安装一次。第二条命令离线运行整套测试。

```bash
(cd website && npm ci --ignore-scripts && ./node_modules/.bin/playwright install --with-deps chromium)
uv run --offline --no-sync python tests/browser/run.py
```

测试覆盖桌面和手机宽度、中英文及深浅主题。各用例会拦截请求，或按需启动独立的模拟看板。
请留出连续七个本机端口，默认使用 18730–18736，可加 `--port 18800` 更改起始端口。
无需账户、模型或已有看板。任一用例失败或超时，整套检查就会报错。

CI 还会用浏览器打开官网。下面的命令构建官网，用一次性的本地 Worker 提供页面，再用中英文和
深浅主题把每个页面操作一遍，大约两分钟。所需环境与上面相同，不会访问线上网站。

```bash
(cd website && npm run test:local)
```

`demo` 会在 CI 结束之前跟上 `dev`。`dev` 的 CI 结束后，会在该提交上写入 `demo/verified` 状态，
说明见[哪个版本可以演示](docs/zh/paper-demo.md#demo-分支如何跟随-dev)。新增 CI 任务时，要把它列入
`demo-verified` 的 `needs`，`tests/test_ci_gates.py` 会检查有没有遗漏。

PR 改动锁文件、`pyproject.toml` 或[依赖检查工作流](.github/workflows/dependencies.yml)时，CI 会查询公开的漏洞通报。
也可以手动运行。Linux 上锁定的 Python 依赖有已知漏洞或检查不完整时，审计失败。
npm 和 RustSec 将发现的问题列为警告，请逐项核对。未能生成完整报告时，检查会失败，例如公告库无法解析时。

CI 监听创建 PR、推送新提交、重新打开 PR 和将草稿转为待审这四类事件。
如有合并冲突，请先解决。如果本仓库的分支没有出现运行记录，维护者可以将
`gh workflow run ci.yml --ref BRANCH` 中的 `BRANCH` 换成 PR 的源分支名，
执行后在 Actions 中核对提交。手动运行检查源分支，PR 自动运行检查与目标分支合并后的代码。

改动财报复核时，运行 `uv run pytest tests/test_stockanalysis.py tests/test_call_source.py tests/test_checkpoint_reviews.py tests/test_closing_stop.py`。用虚构实录和模拟 HTTP，在隔离看板上用 `tests/browser/agent-checks.mjs` 核对回答与发言人的对应关系，以及单独显示的收盘止损依据。测试样本不得收录第三方实录。

改动[日内交易台](docs/zh/intraday.md)时，运行 `uv run pytest tests/test_intraday.py`。使用带时间的行情、新闻版本、替身模型和模拟券商原始回执，核对历史回放与盯盘看到的证据一致，且退出只涉及授权新增的股数。在隔离演示环境用中英文试用模板导入、回测、盯盘和暂停。用券商替身验证回测、预览和导入都不会授权，重启后只处理新窗口，暂停会撤销后台入场授权并继续核对已提交的订单。

改动组合观察时，运行 `tests/test_intraday_portfolio.py` 核验登录要求、记录完整性和只读边界。信号程序、私有配置和组合记录都不进发行包。

改动并行策略时，加跑 `uv run pytest tests/test_parallel_portfolios.py`。使用隔离的券商替身核验独立授权、同股优先级、共享购买力、部分成交、回执不明、重启和一次余股退出。用桌面和手机尺寸检查中英文授权预览。私有信号源不能自行授予交易权限。

改动本地模拟时，运行上面的浏览器测试，或用 `node tests/browser/local-replay.mjs --engine-only` 单独检查计算。使用虚构快照，确保模拟和交易台的在线功能完全分开，包括前台盯盘回执。

只用通用示例和演示截图。私人研究和改过文件名的导出文件放在仓库之外或 `private-intraday/` 目录。发布前核对 Git 归档、源码包和 wheel，排查私人导出、数据库和策略细节。桌面端直接从源目录构建 wheel，也要单独检查。

## 巡检 dev 与审阅提案

在 Linux 上按上文准备好依赖，使用 Node.js 24 和有只读权限的 GitHub CLI。在可信的工作区运行，
依赖锁文件应与 dev 一致。若使用已安装的 Chromium，可把 `CHROMIUM` 指向可执行文件。
第一条命令更新本地的远端跟踪引用。

```bash
git fetch --no-tags origin dev
uv run --offline --no-sync python tests/inspect_dev.py
```

默认查看过去 24 小时。`--since 2026-12-23` 从纽约当天零点起算，精确时间需带时区偏移，
例如 `--since 2026-12-23T13:10:00-05:00`。包含起点，不含本次启动时刻。按 dev 实际推送记录
统计新纳入的提交，用 `--base SHA` 可单独指定 Git 比较起点。脚本只读 QuantPixie/Advisor
的公开分支、活动、最近更新的 Issue 和 PR、Actions 及发布记录。即使期间没有推送，也会核对
当前 dev 提交对应的推送 CI 和 demo 同步。是否已同步与能否演示分开报告。demo 提交没有成功的
`demo/verified` 状态时，会列出本期内最近一个有该状态的 dev 提交。历史失败与后续通过分别列出。数据缺失、引用落后
或历史截断时，报告会标为不完整。

脚本将已提交的文件导出到临时目录，使用已安装的依赖和一次性测试数据，运行 Ruff、mypy、
pytest、看板及官网浏览器测试。它会构建官网，起止版本不同时还会对照八张首屏截图。
如果 pytest 通过但有警告，报告会归为一条提案，列出 Python 版本、警告总数及最多五处
代码位置，省略警告原文与绝对路径。
有变化的画面请人工审看。要在本地复查同一范围，在命令末尾加 `--offline --base START --head END`，
用 dev 历史中的两个提交号代替起止参数。脚本的 `--offline` 跳过 GitHub，`python` 前的同名参数只约束 uv。

打开命令输出的新目录下的 `report.html` 即可查看独立中文报告。默认保存在 `~/QuantPixie-Reports`，
也可用 `--output` 指定父目录。`report.json` 保留证据和提案验收标准。P0 表示检查失败，
P1 建议优先排查，P2 供后续改进。退出码 0 表示完整通过，1 表示当前有失败，2 表示检查
不完整（含离线复查）。每次只在本地运行一轮，不设置定时任务，不写入 GitHub，不调用模型或券商。

## 一个改动需要什么

**测试。** 行为变了要有测试；规则变了要有一个点名这条规则的测试。测试不碰网络、不碰真实模型、不碰真实账户：数据源用
`httpx.MockTransport` 对着官方文档里的应答来测，模型调用用 `tests/conftest.py` 里的 `FakeLLM`，下单用
`tests/test_service.py` 里的替身 `Broker`。

改到下单路径（`advisor/trading.py`、`advisor/store.py` 里的订单表、planner 报告某一步到期的逻辑）的改动，还要过
`tests/test_order_sequences.py`：它随机组合操作顺序，每一步之后核对 invariant 1。CI 每次跑的是同一批序列；自己多跑
一些用 `ORDER_SEQUENCES=deep uv run pytest tests/test_order_sequences.py`，再用
`uv run python tests/order_defects.py` 确认植入缺陷后这些检查仍然会变红。

**放对地方。** 数字出自 `advisor/analytics/`，作为证据交给模型；绝不让模型去算指标。所有 SQL 都在 `advisor/store.py`。
只有 `advisor/trading.py` 能提交或撤销订单，而且只在读者确认之后。新的一类模型工作，是 `llm.TASKS` 里的一个任务，
外加 `prompts.SYSTEM` 里的一段提示词。

**提示词就是行为。** 改了提示词或结构字段的说明，产品的表现就变了，而单元测试看不出来。请拿真实模型验证，并在
pull request 里写明你跑了什么、结果如何。提示词只能提要求，不能作保证：必须成立的事，一律在模型作答之后由规则强制
（结构校验、护栏、`analytics/` 里的规则）。

**看板。** 后端改出了读者该看到的东西，看板上没显示就不算完成。前端是不经构建的 ES 模块（Preact + htm，已随仓库
提供）；颜色是 `advisor/web/styles.css` 里的角色变量。请在演示模式下看一遍你的改动：浅色、深色两套主题，以及手机
宽度；截图只用演示数据，绝不用真实账户。

**文字。** 页面上的字和看板说的话都用中文写，英文按中文原文去查：页面的在 `advisor/web/i18n/en.json`，看板的在
`advisor/wording.en.json`。在页面上新增或改动一句话（凡有字的模块都从 `i18n.js` 取 `html`，新写的模块也一样），要把表里对应的
那一条也补上或改掉；交给 `wording.say` 的每一句也一样，看板替读者写下的话（提醒、简报、计划的每一步）都经过它。
缺了哪条、多了哪条，`tests/test_wording.py` 会点名。改过的页面请用两种语言各看一遍。只给模型看的文字一律用英文写，
不随界面语言变：提示词、输出字段和工具的说明、工具的回答，以及材料前后的固定文字（`tests/test_model_language.py`
会检查）。具体规则见 [AGENTS.md](AGENTS.md#front-end)。

**数据源与券商。** 只用官方接口（用户自己的密钥）、SEC EDGAR、公开的订阅源，以及模型厂商自带的联网搜索。不写伪装
浏览器的爬虫，不绕过明确拒绝访问的网站。新增一家数据源或券商，是 `advisor/sources/` 里的一个适配器，加上
`connections.PROVIDERS` 里的一项。只声明实际支持的用途。凭证隔离、套餐限制、只读检查和委托核价要求见
[接入尚未列出的来源](docs/zh/sources.md#接入尚未列出的来源)。

**文档。** `README.md` 与 `README.zh.md`、`docs/` 与 `docs/zh/` 下的各篇说明，用两种语言陈述同样的事实：新增数据源、
通知渠道、设置项或局限时，在同一个改动里把两边都更新。`AGENTS.md` 保持英文。README 里的截图（`docs/images/`）取自
演示模式：浅色主题 1440 宽，深色主题 390 宽；你的改动让图里的页面变了样，就按同样的办法重新截，图里不要出现涉及
具体个人的消息。

**风格。** 排版交给 `ruff`（每行 110 列）。命名说清数据是什么；注释写为什么，不写做了什么。能小改就不大改；
没有写进 pull request 的理由，就不要新增依赖：这个服务有意只是一个进程、一个 SQLite 文件。

## Pull request

- 一个 pull request 只做一件事，并说明：对使用看板的人来说什么变了，你怎么验证的（测试、演示实例、真实模型），
  以及哪些地方没能验证。
- 代码、测试、日志和截图里都不要出现密钥、账户号、订单号或真实账户的数字。
- 贡献按本项目的许可证 [MIT](LICENSE) 接受：提交 pull request 即表示你同意你的贡献以该许可证授权。

## 报告缺陷

请写明你做了什么、预期什么、实际发生了什么，并附上版本或提交号、模型通道（opencodex、API 或命令行）和数据来源
（Alpaca、moomoo、Tradier、Public.com、Robinhood 或演示模式）。日志很有帮助；贴之前请先去掉密钥和账户信息。

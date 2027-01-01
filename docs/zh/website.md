# QuantPixie 官网

[English](../website.md) · [返回项目首页](../../README.zh.md)

[英文首页](https://quantpixie.com/)和[中文首页](https://quantpixie.com/zh/)使用同一套模板。首页用一家虚构公司讲完从消息到订单的全过程，示例计划页把这份计划完整展开，专业页列出测过和没测过的内容，下载页说明第一次怎样打开。这些页面都不读取正在运行的 Advisor。[公开模拟盘](paper-demo.md)沿用 Advisor 看板，展示精选研判和 Agent 管理的独立账户。[在线新手教程](https://quantpixie.com/zh/demo/guide/)和看板里的[新手教程](first-plan.md)是同一份，访客不用安装就能练。

## 修改与预览

使用完整 Git 仓库下的 `website/` 目录。官网独立于 Python 和桌面应用，使用 Node.js 22.19 或更新版本以及 npm。

```sh
cd website
npm ci
npm test
npm run dev
```

本机如果使用 Node 20，可在 `website/` 内用以下命令临时调用 Node 22，无需更改系统安装。后续执行 npm 脚本或本地安装的 Wrangler 时也可以加上同样的前缀。

```sh
npx --yes --package=node@22.24.0 -- npm ci
npx --yes --package=node@22.24.0 -- npm test
npx --yes --package=node@22.24.0 -- npm run dev
```

打开[本地 Worker](http://127.0.0.1:8794/zh/)。在另一个终端进入 `website/`，修改后执行 `npm run build`。构建会替换 `dist/` 下的内容。用以下命令检查两种主题、两种语言、响应式布局、键盘操作和只读演示。虚构快照由 Python 生成，需要先在仓库根目录执行 `uv sync --locked`。

```sh
npx playwright install chromium
npm run test:browser
```

`npm run test:local` 一步完成同样的检查，CI 用的也是它。它会构建官网，在空闲端口启动 Worker，测完自动停止，不需要第二个终端。

也可以将 `CHROMIUM` 设为已有的 Chrome 可执行文件路径。将 `BROWSER` 设为 `webkit` 或 `firefox` 可验证已安装的其他 Playwright 浏览器引擎。设置 `SCREENSHOTS` 时请指定 `dist/` 以外的目录。

- `scripts/build.mjs` 生成双语页面、网页元数据和站点地图。同一句话的中英文并排写在 `scripts/hero.mjs`、`home.mjs`、`plan.mjs`、`pro.mjs`、`download.mjs` 和 `pages.mjs` 里。保留原站的功能、产品界面、下单确认、数据源和使用指南锚点。
- `scripts/example.mjs` 集中存放虚构公司的数字，首页、示例计划和分享图都从这里取。测试会拿其中的上限、按钮文字和操纵风险规则与看板代码对照，修改时两边一起改。
- `scripts/compare.json` 是按产品类型做的对比，每一格都附官方出处。`checked` 所记日期满 120 天后，构建不再输出这张表，已经上线的页面也会自动隐藏。改日期之前，请逐条重新打开出处核对。
- 专业页的券商实测表读取 `docs/broker-trials.json`，由 `tests/support/broker_table.py` 根据实测记录生成。
- `scripts/demo.mjs` 从相邻的 `advisor/web/` 构建只读演示。页面、字体和样式与正式产品共用。演示专用的会话、数据读取和展示组件位于 `readonly/`，不连接正式 API。本地浏览器测试注入虚构快照，线上检查读取已发布的快照。
- [公开战绩](paper-demo.md#公开战绩)在 `/zh/demo/#/results` 和 `/demo/#/results`。升级时先更新展示后端和网站的目录校验，再更新渲染及发布进程。验收时核对两种语言的全部、跑输、待结算和缺数据数量，并从明细打开同一份研判。回执仅由独立发布端记录。
- 在线新手教程也由 `scripts/demo.mjs` 构建。看板用 import map 把 `api.js` 换成练习数据，官网的内容安全策略不允许内联脚本，所以 `buildTutorial` 把教程用到的模块另存一份到 `dist/static/guide/`，构建时就换好。`advisor/web/guide.html` 的结构变了，构建会报错停下。`tests/tutorial.mjs` 从演示页进入教程，把十项练习都走一遍，并确认没有请求发往接口。
- `scripts/sources.en.json` 和 `scripts/sources.zh.json` 保存原站的服务商对照资料。核验结果变化时，同步更新两份资料与核验日期。
- `assets/shots/` 是首页五步流程的截图，来自真实看板，配的是虚构公司、替身券商和假模型。截图里的页面有改动时，按[下文的办法](#重做截图)重新生成。发布目录中不得放入账户数据、凭据、Advisor 数据库或私有项目文件。
- [品牌资源页](https://quantpixie.com/zh/brand/)提供 SVG 标志和分享图。`assets/mark.svg` 中的 Q、星芒与已转曲的 `assets/wordmark.svg` 同为黑色或白色。看板、桌面连接页和应用图标需同步更新标志。主要操作和链接用蓝色。字体、颜色和动效定义在 `assets/style.css`。
- 构建时，`scripts/terrain.mjs` 生成两种宽度的粒子山图。`assets/home.js` 绘制从山顶流向三种结果的光。主视觉离开屏幕或标签页切入后台时，动画暂停。开启系统的减少动态效果选项后，页面默认静止。暂停动效，分别用触控和键盘检查三种结果。修改主视觉或主标题后，在有中文字体的环境中运行 `npm run social`，再构建并检查中英文分享图。

### 重做截图

先装好官网的 Node 依赖，再到仓库根目录运行下面的命令。Playwright 没有自带浏览器时，把 `CHROMIUM` 设为已安装的 Chrome 路径。

```sh
uv run python tests/browser/site_shots.py
```

脚本在本机按中英文各启动一次看板，使用临时数据和固定时钟。新闻、公告和订单都走服务自己的代码，不调用任何模型、券商或数据源。它会写出 40 张图和一份 `shots.json`，后者记下每张图里的文字。少了图、出现虚构公司以外的股票代码，或数字与示例计划对不上，`npm test` 都会报错。提交之前，请把两种语言、两种主题、两种宽度的图都看一遍。

## 发布与验证

Worker `quantpixie-web` 通过已有的根域名代理记录接管 `quantpixie.com/*`，直接提供自己的静态文件。根域名需要保持 Cloudflare 代理状态。此路由不涉及子域名。网页和直接下载的静态资源都要先经过 Worker，确保 HTTP 自动跳转到 HTTPS。查看 Worker 请求用量时要计入静态资源访问。响应头限制网页加载外部资源，并要求代理保持 HTML 原样。构建不需要凭据。Worker 不接入券商或模型。

在 `website/` 执行 `npx wrangler whoami`。如需登录，使用自己的终端运行 `npx wrangler login --device`，在有域名、Workers 脚本及路由权限的账号中授权。发布前记录当前版本。

```sh
npx wrangler deployments list
npm run deploy
SITE_URL=https://quantpixie.com npm run test:browser
```

检查中英文首页、移动导航、跳转、静态文件、404 页面、模拟盘和新手教程。核实导航、个股详情、切换语言和视图。点几个受限操作，弹窗里应该只有新手教程和下载两个入口。

旧版官网的地址在两种语言下都会跳转。`/open-source` 转到下载页，`/pricing` 和 `/cloud` 转到首页关于收费和关机的问答，`/community` 转到首页。

### 访问统计

Worker 按天统计每个页面被打开的次数，每页只记一个总数，存在已有的 Durable Object 里，名称为 `visits-v1`。这项统计不设 Cookie，不保存地址，也看不出某位访客读了哪几页。爬虫和预取不计入。隐私页写的是同一套规则，修改时两边一起改。

只有持私有令牌的人能读取这些数字。生成一个令牌，存成仅自己可读的文件，再把它的 SHA-256 作为变量 `VISITS_SHA256` 交给 Worker。

```sh
mkdir -p ~/.config/quantpixie-website
(umask 077 && openssl rand -hex 32 > ~/.config/quantpixie-website/visits-token)
npx wrangler deploy --var VISITS_SHA256:$(tr -d '\n' < ~/.config/quantpixie-website/visits-token | sha256sum | cut -d ' ' -f 1)
node scripts/visits.mjs 7
```

最后一条命令打印最近七天的总数，以及三个比值。比值由总数相除得出，不追踪任何一位访客先后看了哪些页面。GitHub 只给安装包的累计下载数，脚本把每个 UTC 日的第一次读数记进令牌旁边的 `downloads.json`，下载和访问从同一天算起。第三个比值因此要到第二天才有。想要连续的记录，请每天运行一次。

统计最多每 10 秒写入一次。一个 UTC 日满 2,000 次访问后改为每分钟一次，满 10,000 次后改为每 10 分钟一次。满 50,000 次后当天不再累加，看到接近这个数的读数，请当作下限。这样写入次数不会超过 Durable Object 免费档的每日上限。

### 保留演示数据连接

官网中英文演示沿用原网址。设置 `DISPLAY_BACKEND=sites` 时，`website/sites.mjs` 只把指定的读取请求和签名发布请求转给私有 ChatGPT Sites 接口。Worker 密文变量 `SITES_SERVICE` 保存一个 JSON 对象，包含站点的 HTTPS 源地址 `origin` 和服务令牌 `token`。不要把密文写入构建产物、代码库、命令行参数或浏览器请求。网关丢弃访客凭据，拒绝跟随重定向。

展示、模拟盘和研究摘要分别使用 Base64 编码的 Ed25519 验签公钥 `VERIFY_VIEW`、`VERIFY_KEY` 和 `VERIFY_RESEARCH`。每把私钥只留在对应的发布进程。网关与 Sites 端的公钥及 `VIEW_DISTRIBUTION=licensed` 必须一致。更新 Sites 时保留原 D1 数据库、切换时间 `CUTOVER` 和模拟盘起始时间 `PAPER_START`。两个时间都用 Unix 秒。切流前核对绑定。`wrangler.jsonc` 中的 `keep_vars` 让官网更新时保留线上变量。

发布后，跨一次更新核对 `/api/view/index` 的目录时间和 `/api/view/pulse` 的行情时间。确认 `/api/demo` 和 `/api/research` 都返回近期快照。这两个接口在不可用时也可能返回 HTTP 200，内容为 `null`。直接打开两种语言的个股页并检查图表。过期与撤回规则见[模拟盘运维说明](paper-demo.md)。

自行部署且两个 Sites 设置都未配置时，Worker 使用 `STORE` 绑定的 SQLite Durable Object `DemoSnapshot`。Sites 配置不全或连接失败时，网关不会读取旧存储。回退版本时，选择仍连接当前数据源的版本。

桌面版单独发布。确认公开版本和校验值都可以下载后，在构建和部署时设置 `DESKTOP_PREVIEW=desktop-v1.1.0`，页面才会显示各平台直接下载链接。未设置时提供源码 ZIP 和启动说明。首次创建 Durable Object 时需要迁移。之后回退站点版本请保留对象和绑定，并重新验证。Worker 版本与路由、DNS 分开管理。

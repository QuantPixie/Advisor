# QuantPixie 官网

[English](../website.md) · [返回项目首页](../../README.zh.md)

[英文首页](https://quantpixie.com/)和[中文首页](https://quantpixie.com/zh/)使用同一套模板。首页的研究案例采用模拟数据，在浏览器中运行，不读取本地 Advisor。[公开模拟盘](paper-demo.md)沿用 Advisor 看板，展示精选研判和 Agent 管理的独立账户。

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

打开[本地 Worker](http://127.0.0.1:8794/zh/)。在另一个终端进入 `website/`，修改后执行 `npm run build`。构建会替换 `dist/` 下的内容。用以下命令检查两种主题、两种语言、响应式布局、键盘操作和只读演示。

```sh
npx playwright install chromium
npm run test:browser
```

也可以将 `CHROMIUM` 设为已有的 Chrome 可执行文件路径。将 `BROWSER` 设为 `webkit` 或 `firefox` 可验证已安装的其他 Playwright 浏览器引擎。设置 `SCREENSHOTS` 时请指定 `dist/` 以外的目录。

- `scripts/build.mjs` 生成双语页面、网页元数据和站点地图。两种语言的文案放在 `scripts/hero.mjs`、`scripts/product.mjs` 和 `scripts/pages.mjs`。保留原站的功能、产品界面、下单确认、数据源和使用指南锚点。
- `scripts/demo.mjs` 从相邻的 `advisor/web/` 构建只读演示。页面、字体和样式与正式产品共用。演示专用的会话、数据读取和展示组件位于 `readonly/`，不连接正式 API。本地浏览器测试注入虚构快照，线上检查读取已发布的快照。
- `scripts/sources.en.json` 和 `scripts/sources.zh.json` 保存原站的服务商对照资料。核验结果变化时，同步更新两份资料与核验日期。
- `scripts/views.mjs` 以首页的虚构案例绘制产品 SVG。概览和个股图在窄屏上分块排列，截图只供文档使用。发布目录中不得放入账户数据、凭据、Advisor 数据库或私有项目文件。
- [品牌资源页](https://quantpixie.com/zh/brand/)提供 SVG 标志和分享图。`assets/mark.svg` 中的 Q、星芒与已转曲的 `assets/wordmark.svg` 同为黑色或白色。看板、桌面连接页和应用图标需同步更新标志。主要操作和链接用蓝色。字体、颜色和动效定义在 `assets/style.css`。
- 构建时，`scripts/terrain.mjs` 生成两种宽度的粒子山图。`scripts/hero.mjs` 沿同一条模拟价格路径绘制 K 线、移动光点和漂浮粒子。主视觉离开屏幕或标签页切入后台时，动画暂停。开启系统的减少动态效果选项后，页面默认静止。暂停动效，分别用触控和键盘检查三个事件入口。修改主视觉后，在有中文字体的环境中运行 `npm run social`，再构建并检查中英文分享图。

## 发布与验证

Worker `quantpixie-web` 通过已有的根域名代理记录接管 `quantpixie.com/*`，直接提供自己的静态文件。根域名需要保持 Cloudflare 代理状态。此路由不涉及子域名。网页和直接下载的静态资源都要先经过 Worker，确保 HTTP 自动跳转到 HTTPS。查看 Worker 请求用量时要计入静态资源访问。响应头限制网页加载外部资源，并要求代理保持 HTML 原样。构建不需要凭据。Worker 不接入券商或模型。

在 `website/` 执行 `npx wrangler whoami`。如需登录，使用自己的终端运行 `npx wrangler login --device`，在有域名、Workers 脚本及路由权限的账号中授权。发布前记录当前版本。

```sh
npx wrangler deployments list
npm run deploy
SITE_URL=https://quantpixie.com npm run test:browser
```

检查中英文首页、移动导航、跳转、静态文件、404 页面和模拟盘。中英文旧社区、定价和云服务地址都返回 410。核实导航、个股详情、切换语言和视图，确认受限操作仅弹出下载入口，并实际点击验证。

### 保留演示数据连接

官网中英文演示沿用原网址。设置 `DISPLAY_BACKEND=sites` 时，`website/sites.mjs` 只把指定的读取请求和签名发布请求转给私有 ChatGPT Sites 接口。Worker 密文变量 `SITES_SERVICE` 保存一个 JSON 对象，包含站点的 HTTPS 源地址 `origin` 和服务令牌 `token`。不要把密文写入构建产物、代码库、命令行参数或浏览器请求。网关丢弃访客凭据，拒绝跟随重定向。

展示、模拟盘和研究摘要分别使用 Base64 编码的 Ed25519 验签公钥 `VERIFY_VIEW`、`VERIFY_KEY` 和 `VERIFY_RESEARCH`。每把私钥只留在对应的发布进程。网关与 Sites 端的公钥及 `VIEW_DISTRIBUTION=licensed` 必须一致。更新 Sites 时保留原 D1 数据库、切换时间 `CUTOVER` 和模拟盘起始时间 `PAPER_START`。两个时间都用 Unix 秒。切流前核对绑定。`wrangler.jsonc` 中的 `keep_vars` 让官网更新时保留线上变量。

发布后，跨一次更新核对 `/api/view/index` 的目录时间和 `/api/view/pulse` 的行情时间。确认 `/api/demo` 和 `/api/research` 都返回近期快照。这两个接口在不可用时也可能返回 HTTP 200，内容为 `null`。直接打开两种语言的个股页并检查图表。过期与撤回规则见[模拟盘运维说明](paper-demo.md)。

自行部署且两个 Sites 设置都未配置时，Worker 使用 `STORE` 绑定的 SQLite Durable Object `DemoSnapshot`。Sites 配置不全或连接失败时，网关不会读取旧存储。回退版本时，选择仍连接当前数据源的版本。

桌面版单独发布。确认公开版本和校验值都可以下载后，在构建和部署时设置 `DESKTOP_PREVIEW=desktop-v1.0.0`，页面才会显示各平台直接下载链接。未设置时提供源码 ZIP 和启动说明。首次创建 Durable Object 时需要迁移。之后回退站点版本请保留对象和绑定，并重新验证。Worker 版本与路由、DNS 分开管理。

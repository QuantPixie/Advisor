# QuantPixie™ Advisor

[English](README.md) · [官网](https://quantpixie.com/zh/) · [查看模拟盘](https://quantpixie.com/zh/demo/) · [在 GitHub 上点星](https://github.com/QuantPixie/Advisor) · [快速开始](#快速开始) · [使用指南](#使用指南)

**盯住会改变操作计划的消息。** QuantPixie™ Advisor 跟踪自选美股的新闻和公告，
结合行情、期权和财报，告诉你发生了什么、接下来要关注什么，以及当前计划该怎么做。

个股的「新闻与历史」可以追溯一条消息最早的出处和后续更正。事件前可按同一笔美元风险预算比较正股和期权，在概览查看组合压力，并给预授权止损指定一天，等持续跌破再执行。事后在「依据」里查看回稳提醒，用当时记录的报价复盘不同做法。

![QuantPixie™ Advisor 概览页，使用模拟行情和持仓](docs/images/overview.png)

*演示模式下的看板。行情、期权链和持仓均为模拟数据。*

<details>
<summary>查看个股页与手机看板</summary>

![个股页的示例计划、走势图和当前待办](docs/images/stock.png)

<img src="docs/images/phone.png" width="390" alt="手机上的深色概览页">
<img src="docs/images/phone-plan.png" width="390" alt="手机上的长期计划操作卡片">

</details>

## 能做什么

- **AI 选股和仓位建议。** 在概览里比较自选股和已接入的异动榜，在个股计划里查看建议。拖动滑块或输入目标股数，查看各档股数、新增买入金额和预计持仓市值。采纳建议仍需自己确认。
- **看清结论的依据。** 查看研判用了哪些来源、消息是否改变计划，以及什么情况会推翻结论。
  规则会复核模型草案，并计算仓位上限。
- **[按用途组合数据源](docs/zh/sources.md)。** 主报价兼作交易核价。历史日线、历史分时、图表推送、期权研究和异动榜可以分别选来源，新闻和财报日历可以多选。RTPR 启用后默认入库并参与研判，也可关闭入库仅供个人阅读。公告狙击可为同股 RTPR 与 8-K 设置联合触发，或另开开关后仅凭 RTPR 标题触发。
- **跟踪价格和成交量。** 从 1 分钟到月线，叠加计划价位、持仓成本和券商提供的成交点。分时图可按成交、聚合 K 线或价格推送更新。仅推价格时成交量留空，周期结束后按历史分时源校对。见[走势图](docs/zh/dashboard.md#live-charts)。
- **先做计划，再下单。** 查看买入、退出的条件，以及关键事件出现不同结果时的做法。
  同时只接一个券商账户，可选 Alpaca、moomoo、Tradier、Public.com、tastytrade、Charles Schwab、Webull（美国）、TradeStation 或符合条件的 Robinhood Agentic 账户。
  可交易的品种和订单类型由券商决定。
- **[让系统先核对财报和公告](docs/zh/workflow.md)。** 系统提前查找材料，到点按公司、财季和计划条件核对原文。缺少电话会主场问答时，可自动补查带发言人信息的第三方实录。卡片先给结论和建议，材料不齐时显示缺口和下次检查时间。你可以批准建议或更正结果。
- **[到价后决定是否减仓](docs/zh/workflow.md)。** 系统核对实有持仓、挂单、期权和前一笔成交，按计划算出拟卖股数及预计底仓。批准分仓只打开订单预览，确认提交是另一步。已有预授权按原条件执行。
- **[日内交易台（Beta）](docs/zh/intraday.md)** 用自然语言拟订策略、点名重跑原规则，也可以手动微调。登录后可比较同一历史快照里的多个分组。按窗口和条件组合规则、决策模型及 Astra Fast。最多八套自建策略共用模拟本金回测，可逐套确认并行盯盘。默认前台逐笔确认，后台自动交易仅供单独授权的纯规则策略。实盘额度可另行调整，无需重跑回测。
  **本地模拟** 单独在浏览器里读取文件，检查并发持仓、分批进出和资金占用，登录后还可在 **组合观察** 查看主机提供的私有信号和回测。两处都不能下单。
- **直接问助理。** 查询看板上的新闻、研判与持仓，也可以让助理把改动拟好供你审阅。
  助理的工具只有读取权限。

## 快速开始

桌面端使用 Rust 和系统 WebView。连接服务器直接打开看板。本机运行时在应用内安装 Advisor 组件，需要时再安装 OpenCodex 或 Codex CLI。
预览版安装包可从 [GitHub Releases](https://github.com/QuantPixie/Advisor/releases) 下载，
包括 macOS DMG（Apple 芯片和 Intel）、Windows x64 和 Linux x86-64（DEB 或 tar.gz）。
打开安装包前，先对照版本页面的 SHA-256 文件核验。macOS 预览包使用临时签名，未经 Apple 公证。
Windows 预览包没有发行者证书。安装和启动方式见[桌面版指南](docs/zh/desktop.md)。

**试用前请留意模型用量。** 演示可以不填凭证直接启动。即使用空数据目录，也可能通过共享的 OpenCodex
调用本机已接入的模型。新闻初筛、研判和助理回答都可能消耗订阅额度或产生费用。
想先看看界面、避免调用本机模型，可打开[只读研究台](https://quantpixie.com/zh/demo/)。

从源码运行时，请安装 Python 3.12 或更新版本及 [uv](https://docs.astral.sh/uv/)。macOS 和 Linux 在仓库目录中运行下列命令。
Windows 在 PowerShell 里先执行 `$env:ADVISOR_DEMO = "1"`，再运行 `uv run advisor`。

```sh
uv sync --locked
ADVISOR_DEMO=1 uv run advisor
```

打开 [http://127.0.0.1:8600](http://127.0.0.1:8600)。
到「设置 → 行情与新闻」接入数据源，按用途选择并保存，逐项测试。券商账户单独设置。
在「模型 → 任务与提示词」中，每项标准模型任务都可以设置主模型和
[另一家提供商的备用模型](docs/zh/models.md#备用模型)。两者都能选 OpenCodex 组合，按组合设置在订阅额度耗尽后转为按量计费。
可用的服务商、凭证和远程访问说明
见[接入指南](docs/zh/connecting.md)。

## 订单确认

默认关闭看板下单，开启前须设置访问密码。下单时可以当场确认；对于支持的计划步骤，
也可以开启预授权，提前确认具体执行条件。服务运行期间，满足条件的预授权订单可能被提交。
交易台发送前会重新向券商核对。个股计划可为待定事件自动起草公告狙击订单，核对来源、条件和限价后，由你确认预授权。见[公告狙击](docs/zh/orders.md#公告狙击)及[来源与验证局限](docs/zh/limits.md#公告狙击)。

## 使用指南

| 指南 | 内容 |
| --- | --- |
| [桌面版](docs/zh/desktop.md) | 安装包、本机模式和服务器连接 |
| [从消息到计划](docs/zh/workflow.md) | 从采集、查证到规则复核和操作计划 |
| [日内交易台（Beta）](docs/zh/intraday.md) | 助理拟订、步骤编排、回测与用量、逐笔确认、后台预授权和复盘 |
| [看板](docs/zh/dashboard.md) | 概览、个股页、走势图、提醒和设置 |
| [按用途选择数据源](docs/zh/sources.md) | 行情、图表推送、期权链、新闻、财报和券商功能对照 |
| [行情与券商](docs/zh/connecting.md) | 行情源、券商、凭证与访问方式 |
| [投资团队](docs/zh/team.md) | 调研、计划、助理，以及谁能执行 |
| [模型与 OpenCodex](docs/zh/models.md) | 模型路由、提示词、联网查证与用量 |
| [研判材料](docs/zh/analysis-evidence.md) | 分析师看到了什么，如何核对 |
| [助理](docs/zh/assistant.md) | 可以问什么、可以用哪些工具、怎样提出改动 |
| [公开模拟盘](docs/zh/paper-demo.md) | 只读行情与 K 线、新闻、脱敏研判和独立模拟盘成交 |
| [官网](docs/zh/website.md) | 品牌资源、本地预览与 Cloudflare 部署 |
| [下单](docs/zh/orders.md) | 订单预览、公告狙击与券商支持范围 |
| [局限与验证](docs/zh/limits.md) | 数据覆盖、语言范围和券商验证记录 |
| [备份与恢复](docs/zh/backup.md) | 保存一致的快照、验证恢复结果 |
| [代码结构](docs/zh/code-layout.md) | 按功能查找模块 |
| [参与贡献](CONTRIBUTING.zh.md) | 检查与问题报告 |
| [商标政策](TRADEMARKS.zh.md) | 如何注明项目来源，区分官方版本与第三方分支 |

## 局限与许可

看板界面和内置消息有中英两种语言。模型生成的研判、讨论和助理回答按你选的语言写，提示词是中文。
换语言之前写好的内容保持原样；新计划原样沿用的事件保留原来的措辞，为它预先确认的订单因此继续有效。
目前主要覆盖美股。财报和公告覆盖取决于 SEC 申报，行情覆盖和延迟取决于数据套餐。
本机运行时，模型和数据服务仍需要联网。分析时，与任务相关的持仓和账户信息可能发给你配置的模型通道。

QuantPixie™ Advisor 是一款投研工具。研判可能出错，仅供参考。建议先用模拟账户。
安全问题按 [SECURITY.md（英文）](SECURITY.md) 的方式报告。

你可以按 [MIT 许可证](LICENSE) 使用、修改和分发项目代码。随附组件各自的许可见
[NOTICE](NOTICE) 和 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 商标

第三方分支（fork）可以如实注明源自 QuantPixie™，不得冒充官方版本，也不得暗示获得官方认可。
[商标政策](TRADEMARKS.zh.md) 不对代码的使用、修改和分发另设条件。

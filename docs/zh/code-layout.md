# 代码结构

语言：[English](../code-layout.md) | [中文](code-layout.md)　·　[返回 README](../../README.zh.md)

```text
advisor/
  sources/      数据源适配：alpaca、stream、moomoo（REST 和签名推送）、tradier、
                fmp、eodhd、massive、finnhub、intrinio、marketstack（只读行情）、public 和 tastytrade（券商与行情）、webull（券商）、
                mcp、robinhood 与 robinhood_broker（官方 MCP 登录、只读工具与 Agentic 账户）、sec、rss，以及 demo（模拟行情）
                tiingo、alphavantage、twelvedata（REST 行情，共用校验在 restmarket）
                orats（单独的期权研究数据）
                schwab、schwab_broker（Trader API 授权、行情与券商）
                tradestation、tradestation_broker（TradeStation v3 授权、行情与券商）
                wire（直连推送）、chartwire（成交、价格、K 线和共用通道的新闻）、rtpr（公司新闻稿）
  source_checks.py 按已选择的用途做只读检查
  connections.py 行情、交易凭证分开管理，维护各来源支持的用途、套餐要求和实际连接
  analytics/    确定性计算：market、options、fundamentals（含逐季的变化）、funds（ETF、基金和信托的可持有性，
                按 SEC 的持仓报告与信托申报）、credibility（单条消息的可信度）、
                newsflow（一只股票的消息面汇总，以及大幅波动之前公开了什么）、peers（相对同行、行业 ETF 和大盘）、
                track（建议走过同样长的时间之后）、ticket（拟单规则）、plan（计划规则）、overlays（持仓的风险与
                期权做法）、cite（出处标记的校验）、stress（整个账户的压力测算与预算）、valuation（期权到期前的估值与
                事件之后的波动率）、alternatives（同一笔风险预算下的几种做法）
  newsroom.py   采集 → 去噪 → 聚类 → 初筛
  research.py   一只股票的可度量画像，带缓存
  analyst.py    汇总证据与背景档案 →（联网查证）→ 模型研判 → 规则护栏 → 更新档案
  dossier.py    背景档案：每次分析带上什么，超长时怎样合并精简而不丢信息
  planner.py    盯计划：哪一步到了、关键时间点的提醒与判断、什么时候告诉你
  riskbook.py   把持仓、计划和挂单汇成组合压力，并估算事件之后的持仓和几种做法：只读，不下单
  uses.py       为计划的某一步发出的期权单：它替这一步等到什么时候，以及“一批买入只用一种做法”靠它判断
  discussion.py 和分析师讨论：解释、回答、掂量你的看法；改策略只能经由重新研判
  assistant.py  全局助理：对话、它的工具，以及等你点头的提议
  preferences.py 你自己定的规则在设置页上的位置、叫法和取值范围：助理读设置、提议修改都经过它
  toolserver.py 看板提供给模型的工具端点（MCP）：网页阅读和助理的工具共用
  notify.py     提醒渠道与推送规则
  alert_calendar.py  提醒和同期比较使用的美东周末与美股全天休市日历
  allocation.py      按需选股与目标股数上限
  pick_research.py   无计划股票的来源和失效条件检查
  engine.py     四个后台循环与看板视图
  intraday.py   日内回放、盯盘和独立记录。intraday_agents.py 执行有预算的交易员步骤
                analytics/intraday*.py 计算信号、模拟成交、分段比较和券商回执归属
  trading.py    下单台：唯一能把订单送出去的地方，只由 API 在你确认后调用
  access.py     访问密码与会话
  llm.py        模型任务统一走 OpenCodex（经 Codex 的 Python SDK，Claude Code 留作备用）
  codexrun.py   经 Codex 跑一次模型：配置、工具，以及运行中说了什么
  consult.py    Codex 运行时可以咨询的顾问，一个单独的 MCP 服务
  jev.py        可选的决策模型（TypeSafe Jev、OpenAI、Liquid）：在标准模型之前先问选择题
  decision_wire.py     三家决策模型的地址、请求和答案格式，共用一套转换
  decision_cutoffs.py  会改变流程的用途按型号定的门槛；没校准的只能试运行
  sameness.py   一条重要消息是不是已处理消息的复述
  reuse.py      最近的联网查证是否已覆盖新报道
  consistency.py  写完的研判读起来是否与结论一致
  opencodex.py  opencodex 代理：复用本机的，或启动并管理一个独立实例
  schemas.py    模型必须填写的结构（同时生成 JSON Schema）
  pagereader.py 查证时读网页：看板自己抓取公开网页，交给“网页阅读”模型按看板的提示词作答
  prompts.py    系统提示词：内置的原文，以及读者改写之后实际发出的是哪一版
  narration.py  分析进行时的旁白：每一步在做什么、答案边写边读出，供页面实时显示
  wording.py    读者的界面语言：看板说的话用中文写，换成别的语言时按中文原文去查（wording.en.json）；
                页面另有一张自己的表（web/i18n/），由 web/js/i18n.js 按同样的办法去查
  store.py      SQLite，全部 SQL 在此
  api.py        JSON API、事件流、静态文件
  web/          免构建的前端（Preact + htm、Lightweight Charts，均已内置）
tests/          不访问网络、不调用真实模型
```

状态默认保存在 `data/advisor.sqlite3`。运行中已提交的数据可能还在 WAL 里，单独复制主文件会漏数据。请用[在线备份与恢复演练](backup.md)。密钥保存在 `.env` 或该数据库里（不加密），两者都不入库。
服务会把数据库文件设成只有属主可读，它自己新建的数据目录也一样；原来就有的目录保持你给的权限。

# 公开模拟盘

[English](../paper-demo.md) · [返回 README](../../README.zh.md) · [查看模拟盘](https://quantpixie.com/zh/demo/)

访客无需登录就能查看候选股票、目标仓位、持仓、收益、决策和成交。0% 表示只观察，Agent 也可以选择空仓。点击助理、重新分析或账户操作时，页面只提供下载试用入口。

个人使用的 Advisor、设置 `ADVISOR_DEMO=1` 后启动的本地虚构示例和官网模拟盘相互独立。切换分支或访问页面不会开启交易。只有单独部署的 `paper_demo/` 程序能在指定模拟账户中自主确认模拟单，桌面安装包不包含这个程序。正式 Advisor 的订单仍需使用者确认。

## 只读行情、新闻与研判

打开 [个股详情](https://quantpixie.com/zh/demo/#/stock/NVDA)，可以切换 K 线周期、查看盘前盘后成交、叠加指标、浏览事件分支、核对消息来源和历次研判。官网与正式 Advisor 使用同一套页面和图表组件。访客可以查看 NVDA、AAPL 和 TSLA，市场基准为 SPY。名单独立于持仓，移出自选的股票会在同步后退出展示。报价、历史 K 线和期权来自正式产品的行情源，新闻来自获准展示的渠道。行情中断时请留意更新时间。

研判保留生成日期、方向、理由、情景、依据、价格条件和两类读者的建议。涉及个人资金、持股、合约、成本、委托、成交和笔记的内容会在发布前剔除。部分建议会改成“若持有”之类的条件句。设置和权限页面使用独立演示环境的默认值。公开的持仓、收益和成交仅来自专用模拟盘。访客无法从演示发起对话、重新分析、修改设置或交易。

在侧栏切换[简体中文](https://quantpixie.com/zh/demo/#/stock/NVDA)和[English](https://quantpixie.com/demo/#/stock/NVDA)，会留在当前页面。两种语言共用行情、K 线、研判编号和引用。新闻标题或摘录经过翻译时，详情中可点**对照原文**。原文和译文都会公开。模型可能译错，涉及数字和条件请核对来源。

## 如何隔离和同步

默认关闭。只有在行情及新闻来源允许向网站访客展示时，才可在运营主机启用。自行部署时，先把 `public_research/delivery.py`、Worker 主机校验和路由设置为自己控制的站点。配置单独的 Ed25519 密钥对，私钥为 32 字节原始文件，权限 0600。Worker 的 `VERIFY_VIEW` 只接收 Base64 编码的原始公钥，`VIEW_DISTRIBUTION` 设为 `licensed`。模拟盘密钥及旧版摘要发布密钥没有这个权限。

1. 正式服务的 `ADVISOR_DISPLAY_DIR` 指向专用的 `$MARKET` 目录，目录权限 0700，位于网站目录之外。它复用现有报价、推送和图表缓存。切勿让公开服务访问正式 Advisor、券商或原始数据库。
2. 离线审核进程只读挂载数据库和配套 WAL、SHM 文件。只提取允许的字段。主机使用本地 Qwen2.5-3B-Instruct 检查片段及必要的上下文，另按整句复查可能透露既有持仓、挂单或历史交易的内容。每次只读取两个分类分数。模型不续写研判。缓存只含摘要值和分数。缺失判断会阻止本批更新，访客人数、搜索或刷新不会增加模型调用。单独准备带 PyTorch、Transformers 和本地 safetensors 模型的审核环境。
3. 渲染进程只读挂载审核后的数据库和行情文件，在独立的临时目录生成完整页面数据。发布前再检查最终标题、提醒、研判和计划，发现未处理的交易信息就阻止整批更新。行情更新进程只需要行情文件。二者与审核进程分别使用无外网、清空环境变量的隔离环境。缓存、审核输出和展示目录分别创建，权限均为 0700。
4. 两个联网发布进程只读挂载 `$VIEW` 和专用签名密钥。不要挂载数据库、模型、审核缓存或账户配置。下列命令分属独立进程。每次审核使用未占用的输出文件名，审核与渲染成功后再替换本机副本。先送行情，再提交研判。

```sh
# 离线审核
uv run --offline --no-sync python -m public_research.build --licensed-display review \
  --source "$INPUT/advisor.sqlite3" --model "$MODEL" --cache "$CACHE" --output "$REVIEWED/next.sqlite3"
# 离线渲染
uv run --offline --no-sync python -m public_research.build --licensed-display render \
  --reviewed "$REVIEWED/next.sqlite3" --market "$MARKET" --directory "$VIEW"
# 离线整理报价和图表
uv run --offline --no-sync python -m public_research.build --licensed-display tape \
  --market "$MARKET" --directory "$VIEW"
# 两个独立发布进程
uv run --offline --no-sync python -m public_research.delivery market \
  --licensed-display --directory "$VIEW" --key "$SIGNING_KEY" --follow
uv run --offline --no-sync python -m public_research.delivery library \
  --licensed-display --directory "$VIEW" --key "$SIGNING_KEY" --follow
```

网站校验签名、时效、股票名单和字段，仅接收有变化的文件。中断后补齐缺少的文件，再一次性切换完整目录。没有新研判时，行情仍可单独更新。若行情超过 15 分钟未同步，或 15 分钟内既未收到完整目录也未收到签名的待复核通知，网站会暂停展示。需要主动撤回时，先停止两个发布进程，再执行 `uv run --offline --no-sync python -m public_research.delivery withdraw --key "$SIGNING_KEY"`。模拟盘另有独立的停单开关。自动脱敏有遗漏风险，发布前应复查最终输出，已经被访客保存的内容无法收回。

连续发布时，进程每 10 秒检查一次报价，每分钟检查一次 1 分钟 K 线，每 5 分钟检查一次其他周期的 K 线。计算下次更新时间时，会扣除 K 线从生成到发布已经过去的时间，避免启动时让旧数据再等一个完整周期。按当前三只演示股票和上述频率估算，行情持续变化时每天约发送 28,512 份行情文档。研判与新闻、模拟盘快照、进程重启和重试另计。

[官网](website.md)将已签名的更新转交给私有 ChatGPT Sites 服务。D1 数据库保存当前目录、待发布的变更和两份独立摘要。大文件可能分成多行存储，版本校验和旧文件清理也会产生写入。请分别统计上传流量、留存容量和访客读取量。自行部署且使用 `STORE` 时，请留意整个账户的 [Durable Objects 用量](https://developers.cloudflare.com/durable-objects/platform/pricing/)。

目录暂时不可用时，前台的等待页每 30 秒检查一次。目录和看板配置恢复后，页面自动回到原来的位置。若当天的存储额度用完，保持发布进程运行即可。恢复写入后，进程会重新读取近期数据并重试。不得修改时间戳来延长展示期限。

## 双语发布

双语网站用以下步骤替换上面的 `render`。原先的单套新闻存档模式仍可使用。为暂存、队列、译文缓存和展示文件分别建立权限为 0700 的目录，暂存目录必须为空。每步使用独立的断网进程并清空环境变量。`prepare` 只读挂载审核后的数据库和行情文件。`localize` 只读挂载暂存文件和译文缓存，只能写入队列和展示目录。

```sh
uv run --offline --no-sync python -m public_research.build --licensed-display prepare \
  --reviewed "$REVIEWED/next.sqlite3" --market "$MARKET" --directory "$STAGE"
uv run --offline --no-sync python -m public_research.build --licensed-display localize \
  --source "$STAGE" --cache "$LANG_CACHE/target.sqlite3" --queue "$QUEUE/input.json" --directory "$VIEW"
```

遇到缺译或校验失败的片段时，`localize` 返回退出码 2。此时运行翻译进程，只读挂载队列和模型权重，只写译文缓存。可在独立环境使用 vLLM 0.35.0 和本地 Qwen3-4B-Instruct-2507 权重。翻译完成后，对同一批暂存文件再次运行 `localize`。仍有问题的片段请在本机复核。若数据已过期，请重新生成。不要发布工作目录或译文缓存。

```sh
uv run --offline --no-project --python "$TRANSLATOR_PYTHON" python -m public_research.translator \
  --queue "$QUEUE/input.json" --model "$LOCAL_WEIGHTS" --cache "$LANG_CACHE/target.sqlite3"
```

本地模型只接收经过审核、需要翻译的新片段。访客浏览或切换语言不会触发模型调用。发布前应复核两版页面中的金额量级、引用、条件和隐私信息。两种语言和原文必须同时齐全，缺失或未通过检查的版本不会覆盖正在展示的版本。

### 新研判和新闻何时更新

官网同步程序空闲时每 5 秒检查三只演示股票的新研判、新闻和近期分类变化。每轮发布结束后立即再查，并定期复查历史修订。脱敏、翻译和发布还需要额外时间。演示页在前台时每 10 秒检查新版。停在新闻列表第一页顶部时，内容自动更新。向下滚动、打开报道或加载更多后，页面保留阅读位置，出现更新时可点提示刷新。

只有已发布版本中通过核验的片段才能沿用核验结果。私有目录用摘要值核对原文、译文、语言、隐私要求、当前发布版本和核验代码。任何一项变化或缺失时都会重新核验。每次发布仍会对最终文档执行隐私检查。

### 翻译待复核时

官网按条目更新。页面会列出待复核的新闻和研判数量，并按美东时间标明最早待复核时间、其他内容的同步时间和行情同步时间。新闻待复核时，引用它的研判也会暂缓。研判自身的翻译有问题时，对应新闻仍能更新。已经核验过的旧版可以保留，日期沿用原来的发布时间。没有通过核验的版本时，相关内容暂不公开。中英文、新闻原文、链接、历史记录、计划、图表标记和统计数据随同一版目录切换。每轮同步都从完整的审核库开始，修正通过后自动补回。

开启分条复核时，只让一个进程负责写入。复核决定、候选库和已通过的展示库各用一个仅所有者可访问的目录。每次执行 `prepare` 时增加 `--candidate "$CANDIDATE/next.sqlite3"`，每次执行 `localize` 时增加 `--state "$DECISIONS"`。每次渲染都使用新的暂存目录和候选库目录。仅渲染进程能读取展示库。核验进程只挂载复核决定、暂存文件、译文缓存、队列和展示目录。

1. 返回退出码 2 时，保留 `input.json` 供本机复核。若 `ready` 大于零，只挂载 `ready.json` 作为翻译输入。完成一轮翻译后，在同一暂存目录运行 `localize` 并增加 `--attempted`。反复失败的片段一小时后重试，此后间隔逐次加倍，最长一天。每轮仍会立即检查新片段和已修正的译文。
2. 如果复查仍返回 2 且 `selectable` 为真，使用原来那份审核库重新执行 `prepare`，增加 `--selection "$DECISIONS/selection.json"`，只读挂载该文件。如果有上次通过的展示库，也以只读方式挂载，增加 `--previous "$RETAINED/accepted.sqlite3"`。核验进程会核对它与当前发布版本的对应关系。渲染进程逐条核实来源，排除未通过的修订，重新生成完整页面，再对新暂存目录进行双语核验。保留最初读取数据的时间。
3. 只有成功生成完整发布目录后，才在同一文件系统内将对应候选库原子改名为 `$RETAINED/accepted.sqlite3`。翻译和对外发布进程都不能挂载这个文件。数据过期时重新导出。若仍无法确定受影响的范围，保留上次通过的完整版本。

复核耗时较长或无法按条目隔离时，在隔离的离线渲染进程里读写上一版已通过审核的展示目录。每轮复核仍未通过时，运行以下命令。它会核对上一版每个文件和最新行情，不会把待复核原文写入展示目录。

```sh
uv run --offline --no-sync python -m public_research.build --licensed-display review-pending --directory "$VIEW"
```

发布进程对待复核通知签名，通知只对原来完整的中英双语版本生效。页面用美东时间标明研判版本和行情同步时间，报价与 K 线照常更新。新版通过后自动清除提示。若已经发布的内容可能泄露隐私，应直接撤回。待复核通知无法恢复已撤回的版本。

## Agent 如何运作

- 本地岭回归模型使用 16 只美股和 ETF 最近 120 个完整交易日的复权日线，根据近期涨跌、波动率和相对 SPY 的表现，估计之后五个交易日的收益。训练标签只用已经收盘的数据。模型按扣除波动风险后的分数排序，分数不为正时目标设为零。
- 最多持有 3 只，每只目标仓位不超过模拟净值的 10%。买入时要求现金和购买力充足，预计买入后总仓位不超过 30%。后续价格变化会影响实际权重。优先处理减仓，只能卖出可用的正股。
- 以券商时钟为准，仅在美东常规交易时段操作。每天 10:05、11:05、12:05 开始的十分钟内各决策一次，错过不补。每个时段最多提交一笔，每只股票每天最多一次。只用当日有效的整股限价单，不做期权、融资、做空、夜盘、改价或撤单。
- 每笔单先由交易台重新预览。模拟盘网络层在发送前再次核对单次授权、完整委托、账户、可用资金、持仓、回报、综合报价、时钟和暂停标记。未完结的订单会阻止新单。发送不重试。账目不符、提交结果不明或净值自启用以来下跌达到 5% 时停止新单。已经被券商接受的订单不会因为程序停止就撤回。

收益率以启用时的模拟净值为基准。曲线保留起点和最近最多 127 天的观测。页面展示最近最多 25 笔成交和 12 项决策，成交必须有启用后的券商回报。页面收不到订单号、账户标识、余额、原始报价、凭据、私有提示词或正式账户数据。模拟结果和模型估计都可能与实盘有较大差异。参见 [Alpaca 模拟交易说明](https://docs.alpaca.markets/us/docs/paper-trading)。

## 独立部署与核对

使用受信任的 Linux 主机、干净的源码目录、空仓且没有挂单的专用模拟账户，以及仓库外仅本人可访问的空目录。禁止复用正式看板的数据目录和凭据。单独给运行进程注入 `DEMO_PAPER_KEY` 和 `DEMO_PAPER_SECRET`。首次启用时，独立核对模拟账户 ID，将 `paper_demo.ledger.binding` 对该 ID 的返回值传给 `DEMO_ACCOUNT_DIGEST`。绑定信息和起始净值只保存在本机。不要输出账户 ID 或密钥。

执行 `uv sync --locked` 安装依赖。自行部署时先将发布地址和 Worker 配置为自己控制的站点。官方版本只能向官网提交，官网拒绝其他密钥的签名。在本机生成 Ed25519 密钥对，将 32 字节原始私钥保存为状态目录内的 `publish.key`，权限为 0600。仅将原始公钥的 Base64 编码设为 [Worker 的验签公钥](website.md)。密钥和运行目录都不能进入版本库或安装包。

1. 专用账户确认后执行一次 `uv run python -m paper_demo launch --state "$STATE"`。它会核对账户、记录起点并退出，不下单。
2. 用 `uv run python -m paper_demo check --state "$STATE"` 只读核对账目，不发布也不提交。
3. 得到明确授权后，才用 `uv run python -m paper_demo operate --state "$STATE"` 启动唯一的受管进程。进程持有独占锁。更新时先停旧进程，重启沿用原账本。
4. 创建 `$STATE/PAUSE` 可暂停新单。程序因异常创建这个文件时，先按原始订单回报核对并排除原因，再移除暂停标记。证据不足时保持停单，不能清空账本恢复。

官网每次只接收一份签名和字段都通过校验的快照。常规交易时段通常每分钟更新一次，其他时间每三分钟一次。读取或发布失败时不发新单。快照超过六分钟会标为延迟。官网不能反向连接 Agent。更新运行程序前须验证候选版本并保留专用账本。工作流和浏览器都不应接触券商密钥。

## demo 分支如何跟随 dev

将改动推送到 `dev` 后，[同步工作流](https://github.com/QuantPixie/Advisor/actions/workflows/demo.yml)会把 `demo` 快进到 `dev` 的最新提交。官方仓库另有一台主机每 10 秒检查一次两个分支。发现差异并等待 10 秒后，如果分支仍未对齐，即使 GitHub Actions 正在排队或没有收到推送事件，主机也能直接快进 `demo`。更新前核对仓库身份和提交历史，更新后再次读取两个分支。连续推送时，可能一次跟上多条提交，所有中间提交都会保留。

可用 `git ls-remote origin refs/heads/dev refs/heads/demo` 核对两个提交 ID 是否一致。分支分叉时会保留两边的历史。网络或权限异常可能导致延迟。分支更新不会部署官网、重启模拟盘或发布数据快照。

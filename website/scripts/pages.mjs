import { readFileSync } from "node:fs";
import { brandPage } from "./brand.mjs";
import { hero } from "./hero.mjs";
import { research, gallery, questions } from "./product.mjs";

export const escapeText = (text) =>
  text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
export const repo = "https://github.com/QuantPixie/Advisor";

function homepage(ctx) {
  const { t, home, action, icon } = ctx;
  const mission = t(
    "Every investor deserves the tools to question a headline and the evidence to decide for themselves.",
    "让每一位个人投资者都有能力追溯消息源，检验市场叙事，独立作出判断。",
  );
  return `${hero(ctx)}
  ${research(ctx)}
  <section class="statement section wrap">
    <p class="overline">${t("Our vision", "我们的愿景")}</p>
    <h2>${mission
      .split(t(" ", ""))
      .map((w) => `<span>${w}</span>`)
      .join(t(" ", ""))}</h2>
  </section>
  ${gallery(ctx)}
  <section class="wrap section paths reveal" id="get-started">
    <div><p class="overline">${t("Get started", "开始使用")}</p>
      <h2>${t("Choose your setup.", "选择适合你的方式。")}</h2>
      <a class="text-link" href="${repo}" target="_blank" rel="noopener noreferrer">${icon("star")}${t("Star on GitHub", "在 GitHub 上点星")}</a></div>
    <div class="list">
      ${[
        [
          home + "open-source/",
          "desktop",
          t("Run Advisor locally", "本地运行 Advisor"),
          t(
            "Your computer, your data sources and your choice of models.",
            "在自己的设备上选择数据源和模型。",
          ),
        ],
        [
          home + "sources/",
          "database",
          t("Check your data sources", "查看数据接入"),
          t("Compare supported feeds, delays and brokerage connections.", "比较行情覆盖、时效和券商连接。"),
        ],
        [
          home + "demo/",
          "chart-line",
          t("Explore the read-only dashboard", "浏览只读研究台"),
          t("Inspect charts and research, then review the agent’s paper holdings, decisions and fills.", "对照行情和研判，查看 Agent 的模拟持仓、决策与成交。"),
        ],
      ]
        .map(
          ([url, symbol, name, sub]) =>
            `<a href="${url}"${symbol === "database" ? ' id="sources"' : ""}>${icon(symbol)}<span><strong>${name}</strong>${sub}</span></a>`,
        )
        .join("")}
    </div>
  </section>
  ${questions(ctx)}
  <section class="closing section wrap"><h2>${t("What changes your mind?", "什么会改变你的判断？")}</h2>${action}</section>`;
}

function coverageTable(key, title, matrix, tips, t) {
  const { columns, rows, docs } = matrix;
  const options = [t("All features", "全部功能"), ...columns.slice(1)];
  const name = "table-" + key;
  const initial = key === "data" ? "live" : "orders";
  const codes = key === "data"
    ? ["all", "quote", "daily", "intraday", "live", "news", "earnings", "options", "movers", "clock", "checks"]
    : ["all", "account", "holdings", "contracts", "reprice", "fills", "orders", "equity", "extended", "night", "limits"];
  if (codes.length !== options.length) throw new Error("Missing filter for " + key);
  return `<section class="coverage" id="${key}">
    <h2 id="label-${key}">${title}</h2>
    <div class="coverage-tools" hidden>
      <label for="task-${key}">${t("Compare by feature", "按功能查看")}</label>
      <select id="task-${key}" aria-controls="${name}" aria-describedby="tip-${key}" data-initial="${initial}">
        ${options.map((item, i) => `<option value="${codes[i]}" data-tip="${escapeText(tips[codes[i]] || "")}">${escapeText(item)}</option>`).join("")}
      </select>
      <output for="task-${key}" aria-live="polite"></output>
    </div>
    <p class="note coverage-tip" id="tip-${key}">${escapeText(tips.all)}</p>
    <div class="coverage-view" role="region" tabindex="0" aria-labelledby="label-${key}">
      <table id="${name}" aria-labelledby="label-${key}">
        <thead><tr>${columns.map((v) => `<th scope="col">${escapeText(v)}</th>`).join("")}</tr></thead>
        <tbody>${rows.map(([vendor, ...cells]) => {
          const href = new URL(docs[vendor]);
          if (href.protocol !== "https:" || cells.length !== columns.length - 1)
            throw new Error("Invalid provider row for " + vendor);
          return `<tr><th scope="row"><a href="${escapeText(href.href)}" target="_blank" rel="noopener noreferrer">${escapeText(vendor)}</a></th>
            ${cells.map((cell) => `<td${cell === "—" ? " data-absent" : ""}>${escapeText(cell)}</td>`).join("")}</tr>`;
        }).join("\n")}</tbody>
      </table>
    </div>
  </section>`;
}

function sources({ lang, t }) {
  const { data, accounts, accountNote, notes, trials, groups, tips } =
    JSON.parse(readFileSync(`scripts/sources.${lang}.json`));
  const tabs = [
    ["data", t("Market data", "行情与研究")],
    ["accounts", t("Broker features", "券商功能")],
    ["checks", t("Verification", "验证记录")],
    ["group0", t("Order limits", "委托限制")],
    ["group1", t("Plans", "数据套餐")],
    ["group2", t("Not connected", "未接入")],
  ];
  const fields = (items) => `<dl class="provider">${items.map(([label, value]) =>
    `<div><dt>${escapeText(label)}</dt><dd>${escapeText(value)}</dd></div>`).join("")}</dl>`;
  return `<p>${t(
    "Combine news feeds and earnings calendars. Choose daily bars, intraday history, live charts, options data and a broker independently.",
    "新闻和财报日历可多选。日线、历史分时、实时分时和期权研究可以分别选来源。只看行情无需接入券商。",
  )}</p>
    <p class="note">${t(
      "Checked 16 December 2026 on the main branch. Select a provider to see its official documentation.",
      "2026 年 12 月 16 日按主分支核对。点击来源名称可查官方资料。",
    )}</p>
    <nav class="jump source-jump" aria-label="${t("On this page", "页内导航")}">
      ${tabs.map(([id, label]) => `<a href="#${id}">${label}</a>`).join("")}
    </nav>
    ${coverageTable("data", tabs[0][1], data, tips, t)}
    <p class="note">${t(
      "For example, you can get historical bars from Tiingo, stream trades from Finnhub and take company press releases from RTPR Wire. Installed releases may have fewer options. Check your plan and data rights.",
      "例如，用 Tiingo 取历史 K 线，用 Finnhub 的成交更新当前分时，再用 RTPR Wire 接收公司新闻稿。已发布的安装包可能少一些选项，实际可用范围以套餐和授权为准。",
    )}</p>
    <ul class="coverage-notes">${[3, 0, 4, 5, 1, 2].map((i) => `<li>${escapeText(notes[i])}</li>`).join("")}</ul>
    <p class="note"><a href="https://rtpr.io/terms" target="_blank" rel="noopener noreferrer">${t("RTPR terms of use", "RTPR 使用条款")}</a></p>
    ${coverageTable("accounts", tabs[1][1], accounts, tips, t)}
    <p class="note">${escapeText(accountNote)}</p>
    <p class="note">${escapeText(groups[0].note)}</p>
    <section id="checks"><h2>${escapeText(trials.name)}</h2>${fields(trials.rows)}</section>
    ${groups.map(({ name, columns, rows, note }, i) => `
      <section id="group${i}"><h2>${escapeText(name)}</h2>
        ${i && note ? `<p class="note">${escapeText(note)}</p>` : ""}
        ${rows.map(([vendor, ...cells]) => `<details>
          <summary>${escapeText(vendor)}<span aria-hidden="true">+</span></summary>
          ${fields(cells.map((v, j) => [columns[j + 1], v]))}
        </details>`).join("")}
      </section>`).join("")}`;
}

function sourceGuide({ t, icon, home }) {
  const published = process.env.DESKTOP_PREVIEW === "desktop-v1.0.0";
  const assets = repo + "/releases/download/desktop-v1.0.0";
  const installers = [
    ["macOS · Apple silicon", "mac-arm64.dmg"], ["macOS · Intel", "mac-x64.dmg"],
    ["Windows · x64", "windows-x64.exe"], ["Linux · DEB", "linux-amd64.deb"],
    ["Linux · tar.gz", "linux-x64.tar.gz"],
  ];
  const downloads = published ? `<div class="downloads">${installers.map(([title, suffix]) =>
    `<a href="${assets}/QuantPixie-Advisor-${suffix}">${icon("download-simple")}${title}</a>`).join("")}</div>
    <p><a href="${assets}/SHA256SUMS.txt">${t("Verify SHA-256 checksums", "查看 SHA-256 校验值")}</a> · <a href="${repo}/releases/tag/desktop-v1.0.0">${t("Release notes", "版本说明")}</a></p>` : "";

  return `<p>${t("Run QuantPixie Advisor on a machine you control. The code uses the MIT License. The name and logo identify official releases.", "把 QuantPixie Advisor 运行在自己的电脑或服务器上。代码采用 MIT 许可。名称和标志用于识别官方版本。")}</p>
    <div class="actions">${published ? `<a class="button" href="#desktop">${icon("desktop")}${t("Desktop preview", "下载桌面预览版")}</a>` : ""}<a class="${published ? "text-link" : "button"}" href="${repo}/archive/refs/heads/main.zip">${icon("download-simple")}${t("Download source (.zip)", "下载源码（ZIP）")}</a>
    <a href="${repo}" target="_blank" rel="noopener noreferrer">${icon("star")}${t("Star on GitHub", "在 GitHub 上点星")}</a></div>
    <section id="get-started"><h2>${t("Run from source", "从源码启动")}</h2>
      <p>${t("Install Python 3.12+ and uv. Clone the repository, or extract the ZIP and start at the uv sync step in the extracted directory.", "安装 Python 3.12 或更高版本和 uv。克隆仓库，或解压 ZIP 后在解压目录从 uv sync 这一步开始运行。")}</p>
      <p>${t("Even with an empty data directory, the demo can use a local model already connected through shared OpenCodex. News triage, analyses and assistant replies can use subscription quota or incur charges.", "即使用空数据目录，演示也可能通过共享的 OpenCodex 调用本机已接入的模型。新闻初筛、研判和助理回答都可能消耗订阅额度或产生费用。")}
      <a href="${home}demo/">${t("Explore the read-only dashboard without running local models", "浏览只读研究台，无需调用本机模型")}</a></p>

      <pre><code>git clone ${repo}.git
cd Advisor
uv sync --locked
ADVISOR_DEMO=1 uv run advisor</code></pre>
      <p>${t("For Windows PowerShell, replace the last line with", "Windows PowerShell 请将最后一行替换为")}</p>
      <pre><code>$env:ADVISOR_DEMO = "1"
uv run advisor</code></pre>
      <p>${t("Open", "打开")} <code>http://127.0.0.1:8600</code>${t(" in your browser. Start with an empty data directory and no API keys for the demo.", "。演示时请使用空的数据目录，不要配置 API 密钥。")}</p>
      <p><a href="${repo}/blob/main/README${t("", ".zh")}.md">${t("Read the setup guide", "查阅仓库内的部署指南")}</a></p>
    </section>
    <section id="desktop"><h2>${t("Desktop preview", "桌面预览版")}</h2>
      <p>${t("Check the SHA-256 file before installation. The macOS previews use ad hoc signing and are not notarized by Apple. Windows installers have no publisher signature. Your system may display a security warning.", "安装前请核对 SHA-256 校验值。macOS 预览版采用临时签名，未经 Apple 公证。Windows 安装包没有发行者签名，系统可能提示安全警告。")}</p>
      ${downloads}
      <p>${t("The desktop app is built with Rust and Tauri 2 and shows the dashboard in your system’s WebView. Connecting to your own Advisor server needs nothing more than the app. To run Advisor on this computer, the app downloads a runtime the first time you ask for it, verifies the archive and reuses it afterward. OpenCodex and Codex CLI are optional and download separately inside the app.", "桌面版使用 Rust 和 Tauri 2，通过系统 WebView 显示仪表盘。只连接自己的 Advisor 服务器时，安装桌面程序即可。需要在本机运行时，应用会在首次使用时下载运行组件，校验后安装并复用。OpenCodex 和 Codex CLI 均为可选，在应用内分别按需下载。")}</p>
      <p>${t("Builds target macOS 14 or later on Apple silicon and Intel, Windows x64, Debian or Ubuntu (DEB) and Linux x86‑64 (tar.gz). Check GitHub Releases for available installers.", "目标平台包括 macOS 14 及以上的 Apple 芯片和 Intel Mac、Windows x64、Debian 或 Ubuntu（DEB）以及 Linux x86‑64（tar.gz）。已发布的安装包可在 GitHub Releases 查看。")} <a href="${repo}/releases">GitHub Releases</a></p>
      <p>${t("Verify the SHA‑256 checksum before opening a preview. The Mac build uses an ad hoc signature without notarization. The Windows build has no publisher certificate.", "使用预览版之前请核对 SHA‑256 校验值。macOS 版本使用临时签名，未经公证。Windows 版本暂无发布者证书。")}</p>
    </section>`;
}

export function pageList(ctx) {
  const { home, t } = ctx;
  return {
    "": [
      t("AI Investment Research for Individual Investors", "面向个人投资者的 AI 投资研究"),
      t(
        "QuantPixie tracks US stocks, compares news with SEC filings and price action, and helps individual investors decide when to revisit a plan.",
        "QuantPixie 用 AI 跟踪美股新闻、交叉验证公告与行情，帮助个人投资者发现信息差，及时复查投资判断。",
      ),
      homepage,
    ],
    demo: [
      t("Read-only demo and paper portfolio", "只读演示与 Agent 模拟盘"),
      t("Explore Advisor with saved stock research and the agent’s Alpaca paper portfolio.", "在 Advisor 中查看精选股票的存档研判，以及 Agent 的模拟持仓、成交和收益。"),
    ],
    brand: [
      t("Brand assets", "品牌资源"),
      t(
        "Download the QuantPixie logo, symbol and social artwork. Explore the website’s type, color and motion.",
        "下载 QuantPixie 标志、字标与分享图，查看网站字体、色彩和动效规范。",
      ),
      brandPage,
    ],
    "open-source": [
      t("The Advisor project", "Advisor 项目"),
      t(
        "Check source access, code licensing and setup instructions for QuantPixie Advisor.",
        "查看项目源码访问、许可和自托管部署说明。",
      ),
      sourceGuide,
    ],
    sources: [
      t("Data sources and brokers", "数据源与券商"),
      t(
        "Explore market coverage, research data and brokerage connections in Advisor.",
        "查阅 Advisor 支持的研究数据、行情范围和券商连接。",
      ),
      sources,
    ],
    privacy: [
      t("Privacy", "隐私说明"),
      t(
        "How the website and Advisor handle information.",
        "了解官网和 Advisor 如何使用信息。",
      ),
      () => `
      <p>${t("This site is served by Cloudflare. Your browser sends ordinary web request information, including your IP address, to load the pages. We store your theme preference in your browser. Clear site data to remove it.", "本站由 Cloudflare 提供访问服务。浏览器会发送加载网页所需的常规请求信息，包括你的 IP 地址。主题偏好保存在本机浏览器，可通过清除网站数据删除。")}</p>
      <p>${t("The interactive example on the home page uses simulated data in your browser. You can open the public dashboard without providing a login or brokerage credentials. This website includes no advertising pixels or analytics scripts.", "首页互动示例使用浏览器中的模拟数据。访问公开看板无需登录，也无需提供券商凭据。网站不含广告跟踪或访问分析脚本。")}</p>
      <p>${t("The read-only dashboard shows market prices, charts, news and redacted Advisor reports for selected stocks. The positions, returns and fills belong to a separate paper portfolio. Searches and display preferences stay in your browser. GitHub and the data or model providers you choose handle information under their own policies. In Advisor, review what is sent to your selected model and what you export before sharing.", "只读演示展示部分股票的行情、K 线、新闻和脱敏后的 Advisor 研判。持仓、收益和成交来自独立的模拟账户。搜索内容和显示偏好留在本机浏览器。GitHub 及你选择的数据或模型服务商按各自的规则处理信息。在 Advisor 中，请核对发给模型和导出分享的内容。")}</p>`,
    ],
    terms: [
      t("Terms of use", "使用说明"),
      t(
        "Research limitations, software licensing and the QuantPixie brand.",
        "研究局限、代码许可和品牌使用。",
      ),
      () => `
      <p>${t("QuantPixie is a research tool. Examples are simulated. AI analysis can contain mistakes, and feeds can be delayed. Check original sources before making investment decisions. Nothing on this site is investment advice.", "QuantPixie 是研究工具。网站案例使用模拟数据。AI 分析可能出错，行情可能延迟。作出投资决策前请核对原始资料。本站内容不构成投资建议。")}</p>
      <p>${t("The MIT License covers the project code. It does not grant trademark rights to the QuantPixie name or logo. Independent releases must identify themselves as such.", "项目代码采用 MIT 许可，不包含 QuantPixie 名称与标志的商标权。第三方发行版应说明其独立身份。")}</p>
      <p><a href="/assets/licenses.txt">${t("Website and dashboard licenses", "官网与看板许可声明")}</a></p>`,
    ],
    404: [
      t("Page not found", "页面未找到"),
      "404",
      () =>
        `<p>${t("This address may have changed.", "这个地址可能已经改变。")}</p><a class="button" href="${home}">${t("Back to QuantPixie", "返回 QuantPixie")}</a>`,
    ],
  };
}

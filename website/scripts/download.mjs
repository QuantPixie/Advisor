// A reader who has never used a command line picks an installer on the first screen. The source
// install follows for those who want it. Each direct link appears once.
import { guide, outside, published, release, repo, version } from "./parts.mjs";

const file = (suffix) => `${repo}/releases/download/${release}/QuantPixie-Advisor-${suffix}`;

// A small drawing of the system's own dialog, with the button to press picked out.
const dialog = (title, text, buttons, press) => `<div class="mock" aria-hidden="true"><b>${title}</b><p>${text}</p><div>${buttons.map((name) => `<span${name === press ? ' class="press"' : ""}>${name}</span>`).join("")}</div></div>`;

export function downloadPage(ctx) {
  const { t, icon, home } = ctx;
  const direct = published();
  const systems = [
    ["mac", "apple-logo", "macOS", t("macOS 14 or later", "macOS 14 或更高版本"), [
      [t("Apple silicon", "Apple 芯片"), "mac-arm64.dmg", true], [t("Intel", "Intel 芯片"), "mac-x64.dmg"],
    ], t("Not sure which one? Open the Apple menu, choose About This Mac and look for Chip or Processor.", "分不清是哪种芯片，可点屏幕左上角的苹果菜单，在“关于本机”里看“芯片”或“处理器”一项。")],
    ["windows", "windows-logo", "Windows", t("64-bit (x64) PC", "64 位（x64）电脑"), [
      [t("Installer (.exe)", "安装程序（.exe）"), "windows-x64.exe", true],
    ], t("If Microsoft WebView2 is missing, the installer downloads it, so stay online.", "如果缺少微软的 WebView2 组件，安装时会自动下载，请保持联网。")],
    ["linux", "linux-logo", "Linux", t("64-bit (x64)", "64 位（x64）"), [
      ["Debian / Ubuntu (.deb)", "linux-amd64.deb", true], [t("Other (.tar.gz)", "其他发行版（.tar.gz）"), "linux-x64.tar.gz"],
    ], t("The archive needs GTK 3, WebKitGTK 4.1 and Ayatana AppIndicator from your distribution.", "压缩包需要系统已装有 GTK 3、WebKitGTK 4.1 和 Ayatana AppIndicator。")],
  ];
  const card = ([os, symbol, name, needs, files, hint]) => `<article data-os="${os}">${icon(symbol, "fill")}<h2>${name}<span class="mine">${t("This computer", "这台电脑")}</span></h2><p class="needs">${needs}</p>
      ${direct ? `<div class="files">${files.map(([label, suffix, main]) => `<a class="button${main ? "" : " ghost"}" href="${file(suffix)}">${icon("download-simple")}${label}</a>`).join("")}</div>` : ""}<p class="hint">${hint}</p></article>`;
  const steps = (items) => `<ol class="steps">${items.map((item) => `<li>${item}</li>`).join("")}</ol>`;
  const need = [
    ["chat-circle-text", t("An AI model", "一个 AI 模型"), t(
      "It writes the research. Sign in with a ChatGPT or Claude plan you already have, or enter an API key. If Advisor runs on this computer, install OpenCodex and Codex CLI first. Both are under Optional local tools in the connection window.",
      "用来写研判。登录已有的 ChatGPT 或 Claude 订阅，或填一个 API 密钥。在本机运行的，先装 OpenCodex 和 Codex CLI，两个都在连接窗口的“可选本机工具”里。",
    )],
    ["chart-line", t("A source of quotes", "一个行情来源"), t(
      `Several have free plans. They differ in coverage and delay. <a href="${home}sources/">Compare them</a>`,
      `有几家提供免费档，覆盖范围和延迟各有不同。<a href="${home}sources/">比较数据源</a>`,
    )],
    ["bank", t("A brokerage account, if you want one", "一个券商账户，可接可不接"), t(
      "You can use the research without it. Order submission is off until you turn it on.",
      "只看研判，不必接券商。从看板下单默认关闭。",
    )],
  ];
  return `<div class="wrap fetch">
    <header><p class="overline">${t("Free and open source", "开源免费")}</p><h1>${t("Download QuantPixie", "下载 QuantPixie")}</h1>
      <p>${t("Pick your system. There is nothing to pay and no account to create.", "选好系统，下载安装。不收费，也无须注册。")}</p></header>
    <p class="phone" hidden>${t(
      `The installers are for computers. Open this page on one, or <a href="${home}demo/">look around the live demo</a> first.`,
      `安装包要在电脑上使用。请用电脑打开这一页，或先<a href="${home}demo/">逛逛在线演示</a>。`,
    )}</p>
    <section class="systems" id="desktop" aria-label="${t("Installers", "安装包")}">${systems.map(card).join("")}</section>
    ${direct ? "" : `<p class="note">${t("Installers are listed on GitHub Releases.", "安装包见 GitHub Releases。")} ${outside(icon, repo + "/releases", "GitHub Releases")}</p>`}
    <section id="first-open"><h2>${t("Opening it the first time", "第一次打开")}</h2>
      <p>${t(
        "The installers are not signed yet. The macOS app is not notarized by Apple and the Windows installer has no publisher signature, so your system will stop it once. Check the file against its checksum first, then let it through.",
        "安装包目前还没有签名。macOS 版未经 Apple 公证，Windows 版没有发行者签名，所以系统会先拦一次。请先核对校验值，确认文件无误，再放行。",
      )}</p>
      <div class="opens">
        <article><h3>macOS</h3>${steps([
          t("Open the DMG and drag QuantPixie Advisor into Applications.", "打开 DMG，把 QuantPixie Advisor 拖进“应用程序”。"),
          t("Double-click the app once. When the warning appears, choose Done, or Cancel on macOS 14.", "双击打开一次，看到警告后点“完成”。macOS 14 上是“取消”。"),
          t("Open System Settings, then Privacy & Security. Under Security, choose Open Anyway. The button stays for about an hour.", "打开“系统设置”，进入“隐私与安全性”，在“安全性”一栏点“仍要打开”。这个按钮约一小时内有效。"),
          t("When the warning appears again, choose Open. The system may ask for your login password.", "警告再次出现时，点“打开”。系统可能要你输入登录密码。"),
        ])}${dialog(t("Privacy & Security", "隐私与安全性"), t("“QuantPixie Advisor” was blocked to protect your Mac.", "已阻止“QuantPixie Advisor”，以保护 Mac。"), [t("Open Anyway", "仍要打开")], t("Open Anyway", "仍要打开"))}
          <p class="note">${t("Apple warns that software which is not signed and notarized may expose your computer and personal information to malware. Do this only for a file you have checked.", "Apple 提醒，运行未经签名和公证的软件，可能让电脑和个人信息受到恶意软件侵害。只对核对过的文件这样做。")} ${outside(icon, t("https://support.apple.com/en-us/102445", "https://support.apple.com/zh-cn/102445"), t("Apple’s instructions", "Apple 官方说明"))}</p></article>
        <article><h3>Windows</h3>${steps([
          t("Run the installer you downloaded.", "运行下载好的安装程序。"),
          t("When “Windows protected your PC” appears, choose More info.", "出现“Windows 已保护你的电脑”时，点“更多信息”。"),
          t("Choose Run anyway and follow the installer.", "点“仍要运行”，再按提示装完。"),
        ])}${dialog(t("Windows protected your PC", "Windows 已保护你的电脑"), t("Publisher: Unknown publisher", "发布者：未知发布者"), [t("Run anyway", "仍要运行"), t("Don’t run", "不运行")], t("Run anyway", "仍要运行"))}
          <p class="note">${outside(icon, "https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation", t("Why Windows shows this", "Windows 为何提示（英文）"))}</p></article>
        <article><h3>Linux</h3><p>${t("Install the DEB with your package manager, or unpack the archive and run the program.", "DEB 交给包管理器安装。压缩包解开之后，直接运行里面的程序。")}</p>
          <pre><code>sudo apt install ./QuantPixie-Advisor-linux-amd64.deb</code></pre><pre><code>tar -xzf QuantPixie-Advisor-linux-x64.tar.gz
./quantpixie-advisor</code></pre></article>
      </div></section>
    <section id="update"><h2>${t("Updating from 1.0.0", "从 1.0.0 更新")}</h2>
      ${steps([
        t("Choose Quit Advisor from the QuantPixie Advisor menu or the tray icon. Nothing is watched while it is closed, and orders already at your broker stay in force.", "在 QuantPixie Advisor 菜单或托盘图标里点“退出 Advisor”。关着的时候不盯盘，已经挂在券商的订单仍然有效。"),
        t("Download the new installer and go through the steps above again, replacing the old version.", "下载新的安装包，照上面的步骤再装一遍，替换旧版。"),
        t("Open Advisor. If you had installed OpenCodex or Codex CLI, install them again under Optional local tools.", "打开 Advisor。装过 OpenCodex 或 Codex CLI 的，先在“可选本机工具”里重装一遍。"),
        t("Choose Continue, then Download, to get the runtime for this version.", "点“继续”，再点“下载”，装上这一版的运行组件。"),
      ])}
      <p class="note">${t("Your watchlist, plans, settings and connections stay. If you set a password for the dashboard, you sign in once more. Do not open the same data with 1.0.0 afterwards.", "自选股、计划、设置和账户连接都会保留。设过访问密码的，要重新登录一次。更新之后，不要再用 1.0.0 打开这份数据。")} ${outside(icon, `${guide(t, "desktop")}#${t("update-to-a-new-version", "更新到新版本")}`, t("More about updating", "更新的详细说明"))}</p></section>
    <section id="needs"><h2>${t("What it needs after that", "装好之后，还要准备什么")}</h2>
      <div class="needs-list">${need.map(([symbol, name, text]) => `<article>${icon(symbol)}<h3>${name}</h3><p>${text}</p></article>`).join("")}</div>
      <p class="note">${t("These come from other companies, and whether they charge is up to them. QuantPixie itself is free.", "这些服务由第三方提供，是否收费以各家说明为准。QuantPixie 本身免费。")}</p></section>
    <section id="verify"><h2>${t("Checking the file", "核对文件")}</h2>
      <p>${t("Run the command for your system and compare the result with the value published for the same file.", "运行对应系统的命令，把结果与公布的校验值对照，须一字不差。")}${direct ? `${t(" ", "")}<a href="${repo}/releases/download/${release}/SHA256SUMS.txt">${t("See the published values", "查看公布的校验值")}</a>` : ""}</p>
      <dl class="commands">${[["macOS", "shasum -a 256 QuantPixie-Advisor-mac-arm64.dmg"], ["Windows PowerShell", "Get-FileHash -Algorithm SHA256 QuantPixie-Advisor-windows-x64.exe"], ["Linux", "sha256sum QuantPixie-Advisor-linux-amd64.deb"]].map(([name, line]) => `<div><dt>${name}</dt><dd><code>${line}</code></dd></div>`).join("")}</dl></section>
    <section id="get-started"><h2>${t("Installing from source", "从源码安装")}</h2>
      <p>${t(
        `Install Python 3.12 or later and uv. Clone the repository, or download the <a href="${repo}/archive/refs/heads/main.zip">source as a ZIP file</a>, unpack it and start at uv sync.`,
        `先装好 Python 3.12 或更高版本，以及 uv。克隆仓库，或下载<a href="${repo}/archive/refs/heads/main.zip">源码压缩包</a>，解压后从 uv sync 这一步做起。`,
      )}</p>
      <pre><code>git clone ${repo}.git
cd Advisor
uv sync --locked
ADVISOR_DEMO=1 uv run advisor</code></pre>
      <p>${t("In Windows PowerShell, replace the last line with these two.", "用 Windows PowerShell 时，把最后一行换成下面两行。")}</p>
      <pre><code>$env:ADVISOR_DEMO = "1"
uv run advisor</code></pre>
      <p>${t("Then open", "然后在浏览器打开")} <code>http://127.0.0.1:8600</code>${t(". Use an empty data directory and leave API keys out for the demo.", "。演示请用空的数据目录，不要填 API 密钥。")}</p>
      <p class="note">${t(
        "Prices in this demo are simulated and its research comes from built-in samples. It calls no model and places no order. Leave out ADVISOR_DEMO=1 to run the real service.",
        "演示里的行情是模拟的，研判用的是内置示例，不调用模型，也不下单。去掉 ADVISOR_DEMO=1，便是正式运行。",
      )}</p>
      <p>${outside(icon, `${repo}/blob/main/README${t("", ".zh")}.md`, t("The full setup guide", "完整的安装说明"))}</p></section>
    <section id="version"><h2>${t("About this version", "关于这个版本")}</h2>
      <p>${t(
        `The installers are version ${version}, and the live demo on this site shows the same dashboard. A new installation opens with the setup guide. Choose Tutorial there to practice with highlights, before you connect a model, quotes or a broker. If you already use Advisor, open Setup guide from the sidebar.`,
        `现在的安装包是 ${version}，在线演示用的是同一版看板。第一次打开就能看到使用引导，点“新手教程”跟着高亮练习，不用先接模型、行情和券商。已经在用的，从侧边栏的“使用引导”进去。`,
      )}</p>
      <p>${t(
        "Version 1.0.0 had a fault in its number fields. A price typed with decimals could come out wrong, so that 134.79 became 79134. The order preview showed the price that would really be sent. This is fixed in 1.1.0, so please update.",
        "1.0.0 的数字输入框有个问题。用键盘打带小数的价格，数字会错位，134.79 会变成 79134。下单预览里显示的是实际会提交的价格。1.1.0 已经修好，建议尽快更新。",
      )}</p>
      <p>${outside(icon, `${repo}/releases/tag/${release}`, t("Release notes", "版本说明"))}</p></section>
  </div>`;
}

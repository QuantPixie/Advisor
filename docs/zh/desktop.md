# 安装桌面版

[English](../desktop.md) · [GitHub Releases](https://github.com/QuantPixie/Advisor/releases)

从已发布的 GitHub Release 下载与你的操作系统和处理器对应的安装包。仓库成员也可以从 GitHub Actions 下载预览包。需要校验文件时，请同时下载同一次发布或构建的 `SHA256SUMS.txt`。

桌面程序使用 Rust 和 Tauri 2，通过系统自带或另行安装的 WebView 显示仪表盘。只连接已有服务器时，安装桌面程序即可。需要本机运行时，再按提示安装下方的运行组件。

| 系统 | 安装包 | 安装方法 |
| --- | --- | --- |
| macOS 14 及以上，Apple 芯片 | `QuantPixie-Advisor-mac-arm64.dmg` | 打开 DMG，把 **QuantPixie Advisor** 拖进「应用程序」。 |
| macOS 14 及以上，Intel 芯片 | `QuantPixie-Advisor-mac-x64.dmg` | 打开 Intel 版 DMG，把应用拖进「应用程序」。 |
| Windows，x64 | `QuantPixie-Advisor-windows-x64.exe` | 运行 NSIS 安装程序，再从「开始」菜单打开 **QuantPixie Advisor**。 |
| Debian 或 Ubuntu，x64 | `QuantPixie-Advisor-linux-amd64.deb` | 运行 `sudo apt install ./QuantPixie-Advisor-linux-amd64.deb`，由包管理器安装依赖。 |
| Linux，x64，单文件程序 | `QuantPixie-Advisor-linux-x64.tar.gz` | 运行 `tar -xzf QuantPixie-Advisor-linux-x64.tar.gz` 解压，再运行 `./quantpixie-advisor`。 |

macOS 使用系统的 WKWebView。未配置证书的预览版使用临时签名，未经 Apple 公证。如果 macOS 拦截，请先核对安装包，再到「系统设置 → 隐私与安全性」为该应用选择「仍要打开」。Windows 使用 WebView2 101.0.1210.32 或更高版本。若缺少该组件或版本太旧，安装程序需联网获取。未配置证书的 Windows 预览包没有发行者签名，可能出现 SmartScreen 提示。

Linux 压缩包里只有可执行文件，需要系统已安装 GTK 3、WebKitGTK 4.1 和 Ayatana AppIndicator。Debian 或 Ubuntu 上对应的包是 `libgtk-3-0`、`libwebkit2gtk-4.1-0` 和 `libayatana-appindicator3-1`。桌面程序不附带浏览器引擎。

macOS 可运行 `shasum -a 256 文件名`，Windows 可在 PowerShell 运行 `Get-FileHash -Algorithm SHA256 文件名`，Linux 可运行 `sha256sum 文件名`。核对命令结果是否与 `SHA256SUMS.txt` 中对应文件的值相同。

## 选择 Advisor 在哪里运行

- **在本机运行**会在回环地址启动 Advisor。首次需要运行组件时，点击「继续」在应用内下载。应用会先校验压缩包再安装，以后可以复用。下载失败时，可以重试，也可以点「选用压缩包…」，选择同一次构建、对应平台的 `QuantPixie-Advisor-Runtime-*.tar.gz`。GitHub Actions 预览包和私有 Release 可在浏览器登录后下载，再回到应用中选用。桌面应用无需你的 GitHub 凭据，也无需另装 Python 或另行搭建服务器。
- **连接服务器**会直接打开指定的仪表盘，无需下载本机组件。填写 HTTPS 地址，例如 `https://advisor.example.com`。只有本机回环地址可以使用 HTTP。按网页上的流程登录，数据、服务连接、提醒和订单都由该服务器处理。

看板和新手教程不接模型也能用。要在本机整理新闻、写研判，还需要两个工具。**Codex CLI** 负责调用模型，默认设置下必须安装，改用 Claude Code 调用时才不需要。**OpenCodex** 负责登录模型账号，已经在用自己的 OpenCodex 就不必再装。在连接窗口选择「在本机运行」，展开「可选本机工具」，点对应的安装按钮。两者分别下载，也可在各自的安装对话框中点「选用压缩包…」，选择同一次构建的 `QuantPixie-Advisor-OpenCodex-*.tar.gz` 或 `QuantPixie-Advisor-Codex-*.tar.gz`。如果本机 Advisor 已在运行，装好后退出并重新打开。第一次用，到「概览 → 使用引导」的第 2 步，点「改用看板自带的实例」，再点「登录模型账号」，登录后测试。现有模型和账户设置保持原样，使用共享模式的用户可以继续连接已有的 OpenCodex。需要实时行情或研判时，在「设置」里连接相应服务。这些服务仍需要联网及各自的凭据。见[数据与券商连接](connecting.md)和[模型](models.md)。

在 **QuantPixie Advisor → 更改连接…** 切换模式。本机和远程模式分别保存浏览器会话。升级后可能需要重新登录。本机服务沿用用户配置目录下的 `advisor-data` 文件夹。默认位置在 Windows 为 `%APPDATA%\QuantPixie Advisor`，在 macOS 为 `~/Library/Application Support/QuantPixie Advisor`，在 Linux 为 `$XDG_CONFIG_HOME/QuantPixie Advisor`，未设该变量时使用 `~/.config`。桌面版使用独立的数据目录，原有 Advisor 服务器的数据库照常由服务器管理。

关闭窗口后，本机 Advisor 继续运行。可从 Dock、任务栏或托盘图标重新打开。选择「退出 Advisor」会停止本机服务。退出后，定时提醒及预授权订单检查会停止，已提交的订单仍在券商处。电脑休眠或关机也会中断本机服务。需要在关机后继续监控时，可把 Advisor 部署到持续运行的机器，再选择「连接服务器」。

## 更新到新版本

1. 在 **QuantPixie Advisor** 菜单或托盘图标里点 **退出 Advisor**。关着的时候不检查价位和消息，预授权也不会触发。已经挂在券商的订单仍然有效。
2. 下载新版安装包，照上表重新安装，替换旧版。用 Linux 压缩包的，换掉原来的 `quantpixie-advisor` 即可。
3. 打开应用。装过 OpenCodex 或 Codex CLI 的，先展开「可选本机工具」重装一遍，它们要和应用的版本一致。模型账号和设置都还在。
4. 点 **继续**，再点 **下载**，装上这一版的运行组件。选了「连接服务器」的没有第 3、4 步，会直接打开看板。

自选股、计划、设置和账户连接都存在 `advisor-data` 里，更新后照常使用。想留一份底，可在第 1 步之后复制整个文件夹。里面有凭据和交易授权，副本要像原件一样保管好。从 1.0.0 更新时，设过访问密码的要重新登录一次，密码不变。

旧版的组件还留在同一处的 `advisor-runtime` 文件夹里，占几百 MB。新版能正常打开之后，可以把日期较早的几个文件夹删掉。删多了，应用会在下次需要时重新下载。

更新之后，不要再用 1.0.0 打开同一份数据，原因见[备份与恢复](backup.md#隔离恢复)。

## 在对应系统上构建

在目标架构的主机上安装 Node.js 24、uv 和稳定版 Rust，按 [Tauri 2 的系统要求](https://v2.tauri.app/start/prerequisites/) 准备原生开发工具。macOS 需要 Xcode 命令行工具，Windows 需要 Microsoft C++ 生成工具和 WebView2。工作流使用 macOS 15、Windows Server 2025 和 Ubuntu 22.04。Ubuntu 构建主机可运行 `sudo apt install build-essential libssl-dev libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev`。

从仓库根目录执行以下命令。

```sh
cd desktop
npm ci --ignore-scripts
npm ci --prefix ocx --ignore-scripts
npm run prepare-runtime
npm run package-runtime
npm test -- --release
npm run dist
node checksums.mjs dist --include-runtime
npm run smoke
```

`npm start` 从源码启动桌面窗口。打包时会校验 CPython 压缩包，安装锁定的依赖，并把当前 Advisor 构建成 wheel。`package-runtime` 分别归档本机运行组件、OpenCodex 和 Codex CLI。生成的 `runtime-manifest.json` 含版本、平台、大小和 SHA-256，构建时会编入桌面程序。更换任一组件后需重建桌面程序。离线使用时，请从同一次构建的 `dist` 目录中选取与 `SHA256SUMS.txt` 一致的文件。

`npm run smoke` 用临时目录安装并校验三个组件，启动本机演示服务（数据放在其数据目录下的 `demo` 文件夹），检查仪表盘和服务状态。要运行安装包里的程序，可以加 `-- --executable 路径`。Linux 构建还会检查 DEB 和压缩包中的可执行文件是否完全一致。

向 `main` 或 `dev` 推送代码时只运行 CI，不生成安装包。需要试装时，在 **Actions → Desktop packages → Run workflow** 选择分支和平台。只选需要的平台可以节省空间，保留默认的 `all` 会构建全部四个平台。预览包保留 7 天。

推送 `desktop-v1.1.0` 这类标签时会构建全部四个平台。四组安装包都通过检查且标签与桌面版版本号一致后，工作流会创建一份 Release 草稿。

## 为安装包签名

先在发布说明或构建产物 `SIGNING.txt` 里核对自己平台的签名状态。只有桌面版标签和手动构建会启动这套流程。各平台分别读取 GitHub Actions 仓库密钥。缺任意一项，就明确标注为无发行者签名的预览包（Mac 只有临时签名）。密钥齐全后，签名或验证失败会中止该平台的构建，也不会生成发布草稿。只在一次性构建机上构建可信版本，证书不要提交到仓库。

- **Mac**。加入 [Apple 开发者计划](https://developer.apple.com/programs/enroll/)，申请 [Developer ID Application 证书](https://developer.apple.com/developer-id/)。把证书和私钥一起导出为加密的 P12 文件。将文件的 Base64 编码填入 `MAC_P12_BASE64`，导出密码填入 `MAC_P12_PASSWORD`。另填团队编号 `MAC_TEAM_ID`、账户邮箱 `MAC_APPLE_ID` 和[应用专用密码](https://account.apple.com/) `MAC_APP_PASSWORD`。构建时会为应用和三个下载组件里的原生程序启用强化运行时并签名，再将组件和 DMG 送交 Apple 公证，把票据装订到 DMG。tar 文件无法装订票据，首次运行可能需要联网。用 `xcrun stapler validate FILE.dmg` 查票据。挂载后进入磁盘映像，运行 `codesign --verify --strict --deep "QuantPixie Advisor.app"` 和 `spctl --assess --type execute "QuantPixie Advisor.app"` 验证应用。
- **Windows**。向[证书机构](https://www.digicert.com/signing/code-signing-certificates)申请代码签名证书。仅当发证机构允许在托管构建机上使用含私钥的加密 PFX 文件时，才可用此流程。仅限硬件或云端使用的密钥不适用，请勿违规导出。将文件的 Base64 编码填入 `WINDOWS_PFX_BASE64`，密码填入 `WINDOWS_PFX_PASSWORD`。用 `Get-AuthenticodeSignature .\QuantPixie-Advisor-windows-x64.exe` 核对状态是否为 Valid、发行者是否相符。构建时还会验证安装后的主程序。另行下载的压缩包按哈希值校验。

费用、申请资格和审批时间以各发证机构的官方说明为准。

### Mac 发布前检查

- [ ] 在 Apple 芯片和 Intel 两种 Mac 上分别安装已签名、公证的版本。通过桌面应用安装配套的 Codex CLI，在强化运行时下启动，用模拟服务跑一次离线任务。检查系统是否拦截、程序是否意外退出。只查版本号还不够。
- [ ] 记录系统版本、芯片架构、组件哈希值和测试结果。Codex 是否需要即时编译（JIT）权限**仍待实测**。目前只给 Bun 这项权限。若测试失败，先查明原因，再考虑是否需要调整。

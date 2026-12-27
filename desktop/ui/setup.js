const byId = (id) => document.getElementById(id);
const form = document.querySelector("form"), fields = form.querySelector("fieldset");
const address = byId("address"), url = byId("url");
const button = byId("continue"), archive = byId("archive"), cancel = byId("cancel");
const installation = byId("installation"), installationMessage = byId("installation-message");
const installationProgress = byId("installation-progress");
const tools = byId("optional-tools"), toolsMessage = byId("tools-message");
const toolButtons = tools.querySelectorAll("button");
const error = byId("error"), errorMessage = byId("error-message"), logs = byId("logs");
const chinese = navigator.language.startsWith("zh");
const text = (en, zh) => chinese ? zh : en;
const starter = text("Continue", "继续");
const busy = text("Opening Advisor…", "正在打开 Advisor…");
const stages = {
  downloading: text("Downloading the local runtime…", "正在下载本机运行组件…"),
  reading: text("Checking the selected archive…", "正在校验所选压缩包…"),
  verifying: text("Preparing and verifying the local runtime…", "正在解压并验证本机运行组件…"),
};
let current = {};

if (chinese) {
  document.documentElement.lang = "zh-CN";
  const labels = {
    "mode-heading": "在哪里运行 Advisor？",
    "local-label": "在本机运行",
    "local-help": "首次使用时下载运行组件，数据保存在本机。",
    "remote-label": "连接服务器",
    "remote-help": "直接打开已有看板，无需下载运行组件。",
    "address-label": "服务器地址",
    "log-label": "启动日志",
    "archive": "从文件安装…",
    "cancel": "取消安装",
    "tools-summary": "可选本机工具",
    "tools-help": "要在本机调用模型，两个都要装。已经在用自己的 OpenCodex，只装 Codex CLI 就行。",
    "tool-opencodex": "安装 OpenCodex…",
    "tool-codex": "安装 Codex CLI…",
  };
  for (const [id, label] of Object.entries(labels)) byId(id).textContent = label;
}
button.textContent = starter;

function showAddress() {
  address.hidden = form.elements.mode.value !== "remote";
  url.required = !address.hidden;
  archive.hidden = !current.allowArchive || current.busy || !address.hidden;
  tools.hidden = !current.allowArchive || !address.hidden;
}
function render(state) {
  current = state;
  if (state.opening) {
    form.elements.mode.value = state.mode || "local";
    url.value = state.url || "";
  }
  showAddress();
  fields.disabled = state.busy;
  button.disabled = state.busy;
  button.textContent = state.busy ? busy : starter;
  cancel.hidden = !state.cancellable;
  for (const control of toolButtons) control.disabled = state.busy;
  toolsMessage.hidden = !state.toolNote;
  if (toolsMessage.textContent !== (state.toolNote || "")) toolsMessage.textContent = state.toolNote || "";
  installation.hidden = !state.stage;
  const message = stages[state.stage] || "";
  if (installationMessage.textContent !== message) installationMessage.textContent = message;
  if (Number.isInteger(state.progress)) installationProgress.value = state.progress;
  else installationProgress.removeAttribute("value");
  form.setAttribute("aria-busy", Boolean(state.busy));
  errorMessage.textContent = state.error || "";
  error.hidden = !state.error;
  logs.querySelector("pre").textContent = state.log || "";
  logs.hidden = !state.log;
}

// Only the bundled connection window has these capabilities.
const invoke = window.__TAURI__.core.invoke;
const failed = (reason) => render({ ...current, opening: false, busy: false, error: String(reason) });
const open = (mode, url = "") => invoke("connect", { mode, url }).catch(failed);
form.addEventListener("change", showAddress);
archive.addEventListener("click", () => open("archive"));
cancel.addEventListener("click", () => invoke("cancel").catch(failed));
for (const control of toolButtons) control.addEventListener("click", () => open(control.id.slice(5)));
form.addEventListener("submit", (event) => {
  event.preventDefault();
  open(form.elements.mode.value, url.value);
});
async function init() {
  await window.__TAURI__.event.listen("connection", ({ payload }) => render(payload));
  const state = await invoke("preferences");
  render(state);
  if (state.auto) await open("resume", state.url);
}
init().catch(failed);

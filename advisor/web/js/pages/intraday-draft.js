// Only the current reader's explicit Build and backtest click may replay an unchanged
// rules study or a read-only snapshot. New studies and model steps remain drafts.
import { combinationCount } from "./intraday-commands.js";
import { HistoryStudy, historyTarget } from "./intraday-history.js";
import { api } from "../api.js";
import { html, language, t } from "../i18n.js";
import { useEffect, useRef, useState } from "../lib.js";
import { Markdown } from "../markdown.js";
import { Card, Icon, useLive } from "../ui.js";

const examples = [
  ["clock", t("定时筛选"), t("每天开盘后在一组 ETF 中筛选强势标的，成交额不足时跳过，收盘前退出。")],
  ["news", t("事件触发"), t("只在收到匹配关键词的新闻时检查价格和成交量，排除重复事件。")],
  ["layers", t("并行组合"), t("把开盘突破和午后回落反弹做成两套并行策略。用同一笔模拟本金回测，冲突时优先突破。")],
];

// Navigation requests never go to the assistant, including follow-ups in a draft thread.
// Editable watch limits and priority stay local. Orders and confirmations never take form
// values from this text, and apparent credentials must not reach the assistant.
function localIntent(text, runs) {
  // A known run ID can be pasted from this page. Keep rejecting unknown key-like text.
  const known = new Set(runs.map((r) => r.id));
  text = text.replace(/\b[a-f0-9]{32}\b/gi, (id) => known.has(id) ? " run " : id);
  const words = text.normalize("NFKC").toLowerCase().replace(/[\s，,。！？!?]+/g, "");
  if (/密码|口令|验证码|密钥|私钥|账号|帐号|账户号|令牌|授权码|password|passcode|secret|api[_-]?key|bearer|access[_-]?token|account(number|id)|\d{9,}/i.test(words) ||
      /\bsk-[\w-]{8,}|[a-z\d_-]{32,}/i.test(text)) return "sensitive";
  if (/^(请|帮我|请帮我|please)?(打开|进入|查看|open|show)?(本地模拟|本地回放|localreplay)$/.test(words)) return "local";
  if (/^(打开|查看|看|open|show)?(盯盘执行记录|执行记录|executionhistory)$/.test(words)) return "ledger";
  if (/^(打开|进入|开始|open)?(手动编排|手动调整|manualeditor)$/.test(words)) return "manual";
  if (/^(新增|添加|新建|加一套|add)(一套)?(并行策略|并行组合|parallelstrategy)$/.test(words)) return "parallel";
  if (/优先级|priorit(y|ies)/.test(words) && !/回测|模拟|草稿|复算|重跑|回放|对照|比较|重测|backtest|simulate|rerun|replay|draft|compare/.test(words)) return "priority";
  if (/预览授权|授权预览|核对授权|自动交易条件|preview(authori[sz]ation|consent|mandate)/.test(words)) return "preview";
  const limits = words.replace(/(?:不|不要|别)(?:改|动|调整|改变|修改|影响)(?:动)?(?:盯盘|实盘)(?:交易)?(?:资金|额度|预算)/g, "")
    .replace(/(?:donot|don't|never)(?:change|touch)(?:live|watch)(?:funds|funding|limits|budget)/g, "");
  if (/(盯盘|实盘)(交易)?(资金|额度|预算)|(?:live|watch)(funds|funding|limits|budget)/.test(limits)) return "funding";
  if (/^(请|帮我|请帮我|please)?(调整|修改|改|微调|编辑|edit|change|adjust|tune)(当前|现有|正在运行的|盯盘|active|current|watch)(的)?(策略|规则|strategy)$/.test(words)) return "active";
  if (/^(请|帮我|请帮我|please)?(调整|修改|改|微调|编辑|edit|change|adjust|tune)(上次|上个|上一个|上一次|最近|最新|last|latest)(的)?(策略|回测|strategy|backtest)$/.test(words)) return "edit";
  if (/^(请|帮我|请帮我|please)?(看|看下|看看|查看|打开|显示|show|open|view)?(上次|上个|上一个|上一次|最近|最新|last|latest)(的)?(回测|回测结果|回测报告|backtest|report)$/.test(words)) return "report";
  return null;
}

// Match only already displayed titles and group labels, entirely in the browser.
// Titles are data. A match cannot select a strategy or submit a question.
const plain = (s) => s.normalize("NFKC").toLowerCase().replace(/\s+/g, "");
function namesHistory(text, profiles) {
  const words = plain(text);
  return profiles.some(({ profile }) => [profile.name, ...profile.groups.map((g) => g.label)]
    .some((title) => Object.values(title).some((v) => {
      // A short acronym on its own can also be part of a generic strategy request.
      const parts = v.match(/[a-z0-9][a-z0-9-]*(?:\s*\d+)?|[\u3400-\u9fff]{2,}/gi) || [];
      return (plain(v).length >= 3 && words.includes(plain(v))) || parts.some((part, i) =>
        [part, part + (parts[i + 1] || "")].some((k) => plain(k).length >= 4 && words.includes(plain(k))));
    })));
}

function namesRun(text, runs) {
  const words = plain(text);
  return runs.some(({ id, spec }) => words.includes(id) || [spec.strategy, ...(spec.parallel || [])]
    .some((s) => {
      const name = plain(s.name.split("·")[0]);
      return name.length >= 3 && words.includes(name);
    }));
}

export function DraftGuide({ drafts = [], profiles = [], draft, append, refresh, edit, manual, selected, dismissed, locate, data, Curve, Facts, archive, replay, underway }) {
  const input = useRef(null);
  const [include, attach] = useState(false);
  useEffect(() => { if (!draft) attach(false); }, [!!draft]);
  const [words, write] = useState("");
  const [thread, choose] = useState(0);
  const [answer, show] = useState(null);
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const [retry, again] = useState(0);
  const [all, expand] = useState(false);
  useEffect(() => {
    const linked = drafts.find((row) => row.id === selected);
    if (linked) choose(linked.thread);
  }, [selected]);
  const pending = ["pending", "queued"].includes(answer?.status);
  const locked = busy || pending;
  const [history, setHistory] = useState(null);
  const [started, markStarted] = useState(null);
  const [lookup, setLookup] = useState(null);
  const requested = useRef(null);
  const intent = localIntent(words, data.history);
  const original = /之前|原来|原版|原策略|历史策略|曾经|已接入|跑通|复算|快照|已跑|既有|原规则|上次|重跑|previous|original|last run|snapshot|registered|replay|rerun/i.test(words);
  const namedRun = namesRun(words, data.history);
  const catalogue = data.portfolio && profiles.length > 0;
  const archived = !intent && catalogue && !include &&
    (lookup ?? (!!history || namesHistory(words, profiles) || (original && !namedRun)));
  const repeat = !intent && !underway && !draft && (original || namedRun || thread > 0) && data.history.some((r) =>
    r.state === "complete" && r.context.source === data.source);
  // A conditional refusal is lifted only by the signed-in catalogue, a click
  // explicitly requesting replay, and a matching version in this very reply.
  const named = archived ? profiles.filter((p) => namesHistory(words, [p])) : [];
  const request = named.length ? words.replace(
    /(?:没有|找不到|缺少|没找到)(?:对应的?)?原(?:来版本|版本|版|策略)(?:就|则)(?:先)?(?:不|别)(?:跑|回测|复算)/g, "") : words;
  const required = request !== words ? named.map((r) => r.profile.history) : null;
  const expected = combinationCount(words);
  const calculate = (archived || repeat) && /回测|跑(?!通|过)|复算|重算|回放|对照|比较|压测|压力测试|重测|再测|一起测|算一下|backtest|replay|rerun|simulate|compare|stress.test/i.test(words) &&
    !/先别|只拟|只要草稿|只编排|只看|先看草稿|先给.{0,6}草稿|(?:不|不要|别|不用|无需|暂缓)(?:再|先|做|启动|进行|直接|自动|实际)?(?:跑|运行|回测|复算|重算|回放|执行)|draft only|only draft|(?:do not|don't|no|never) (?:auto[- ]?)?(?:run|backtest|replay|simulate)/i.test(request);
  useEffect(() => {
    if (archive) {
      const linked = drafts.find((r) => r.id === archive && r.archive);
      if (linked) { choose(linked.thread); setLookup(true); expand(true); }
    }
  }, [archive]);
  useEffect(() => {
    // A completed answer in another window, a link or a reopened conversation cannot start a run.
    const click = requested.current;
    if (!click || answer?.id !== click.id || pending) return;
    requested.current = null;
    if (answer.status !== "done" || answer.thread !== thread || answer.proposals?.length !== 1 ||
        location.hash !== click.hash || Date.now() > click.until) return;
    const [p] = answer.proposals;
    if (p.status !== "open" || p.id !== `${answer.id}-1`) return;
    // An explicitly requested number of strategies also bounds an unconditional
    // replay. A partial answer stays a draft even when every returned ID is valid.
    const members = p.archive ? p.archive.options.groups.length + Number(!!p.archive.benchmark) + Number(!!p.archive.priority)
      : p.study ? 1 + (p.study.parallel?.length || 0) : 0;
    if ((click.expected && members !== click.expected) || (click.required && (!p.archive ||
        !click.required.every((r) => r === p.archive.revision || r === p.archive.benchmark?.revision)))) {
      fail(t("未核齐要求的历史版本或策略数量，请先核对草稿。"));
      return;
    }
    if (click.archive && p.kind === "intraday_history" && p.archive) {
      setHistory({ ...p, thread });
    } else if (p.kind === "intraday" && p.study && click.runs && !underway && !draft &&
        p.replay_source === click.source && p.replay_source === data.source &&
        [p.recipe?.strategy, ...(p.recipe?.parallel || [])].every((m) => click.runs.has(m?.run_id)) &&
        [p.study.strategy, ...(p.study.parallel || [])].every((s) => s.steps.every((v) => v.agent === "rule"))) {
      replay(p.id).then(() => markStarted(answer.id)).catch((e) => fail(e.message));
    } else {
      fail(t("请先核对这份新草稿，再决定是否启动回测。"));
    }
  }, [answer, pending]);
  const cards = drafts.filter((d) => d.id !== history?.id);
  const shortcuts = [
    data.history.length && ["report", t("看上次回测")],
    data.history.length && ["edit", t("调整上次策略")],
    data.active && ["active", t("调整当前策略")],
    (data.active || data.tracks?.length) && ["funding", t("改盯盘资金")],
    data.live.length && ["ledger", t("盯盘执行记录")],
    ["local", t("本地模拟")],
    (data.portfolio || data.active) && ["preview", t("预览授权")],
    data.portfolio && ["priority", t("看优先级")],
  ].filter(Boolean);
  const jump = (action, request = "") => {
    const problem = locate(action, request);
    fail(problem || "");
    if (!problem) write("");
  };
  const send = async (run = false) => {
    if (locked || !words.trim()) return;
    if (intent === "sensitive") return;
    if (intent) return jump(intent, words);
    wait(true); fail("");
    try {
      const question = archived ? t`【日内回测】【历史策略】${words.trim()}` : t`【日内回测】${words.trim()}`;
      const view = await api.post("/assistant", { thread, text: question,
        ...(include && draft && !archived ? { study: draft } : {}) });
      attach(false);
      setHistory(null);
      requested.current = run && calculate ? {
        id: view.messages.at(-1).id, hash: location.hash, until: Date.now() + 300000, archive: archived, required, expected,
        source: data.source, runs: repeat && new Set(data.history.filter((r) => r.state === "complete").map((r) => r.id)),
      } : null;
      setLookup(archived ? true : lookup);
      choose(view.thread); show(view.messages.at(-1)); write("");
      refresh();
    } catch (e) { fail(e.message); }
    finally { wait(false); }
  };
  // Follow this particular answer even if a second tab adds another question.
  useEffect(() => {
    if (!pending || !thread || error) return;
    let live = true, timer;
    const poll = async () => {
      try {
        const view = await api.get(`/assistant?thread=${thread}`);
        if (!live) return;
        const next = view.messages.find((r) => r.id === answer.id);
        if (!next) { show(null); choose(0); fail(t("这段对话已结束，请重新描述策略。")); return; }
        if (["pending", "queued"].includes(next.status)) timer = setTimeout(poll, 1800);
        else { show(next); refresh(); }
      } catch (e) { if (live) fail(e.message); }
    };
    timer = setTimeout(poll, 700);
    return () => { live = false; clearTimeout(timer); };
  }, [thread, answer?.id, pending, error, retry, refresh]);
  useLive(["assistant"], (event) => {
    if (event?.done) {
      refresh();
      if (pending && event.thread === thread) again((n) => n + 1);
    }
  });
  const dismiss = async (row) => {
    if (!confirm(t`搁置“${row.title}”这份助理草稿？已运行的策略不受影响。`)) return;
    wait(true); fail("");
    try {
      await api.del(`/assistant/proposals/${encodeURIComponent(row.id)}`);
      if (history?.id === row.id) setHistory(null);
      dismissed(row.id);
      refresh();
    } catch (e) { fail(e.message); }
    finally { wait(false); }
  };
  const startOver = () => { setHistory(null); setLookup(null); requested.current = null; attach(false); choose(0); show(null); fail(""); write(""); };
  const manualReplay = ({ key, profile: p }) => {
    const options = { start: p.start, end: p.through, capital: p.capital, groups: p.groups.map((g) => g.code),
      separate: false, compare: [] };
    setLookup(true); attach(false);
    setHistory({ id: "manual-" + p.history + key, archive: { ...historyTarget({ key, profile: p }), options } });
    fail(""); show(null);
  };
  const open = (row) => {
    choose(row.thread); fail(""); show(null); attach(false); setLookup(row.archive ? true : null);
    setHistory(row.archive ? row : null);
    if (row.archive) requestAnimationFrame(() => document.querySelector(".day-history-study")?.scrollIntoView({ block: "nearest" }));
    else edit(row);
  };
  return html`<div class="stack"><${Card} class="day-guide" title="让助理编排策略" icon="chat"
    actions=${html`<div class="row wrap day-buttons">
      ${thread > 0 && html`<button class="btn small ghost" disabled=${busy || (pending && !error)} onClick=${startOver}>新对话</button>`}
      <button type="button" class="btn small day-manual" onClick=${manual}><${Icon} name="settings" size=${14} />手动编排</button>
    </div>`}>
    <div class="stack tight">
      ${answer && !pending && (history || answer.id === started ? html`<details class="small muted">
        <summary>助理的编排说明</summary><div class="day-reply"><${Markdown} text=${answer.text} /></div></details>` :
        html`<div class="day-reply" role="status"><${Markdown} text=${answer.text} /></div>`)}
      <textarea ref=${input} class="input day-instruction" aria-label="策略思路" rows="3" maxlength="3950" value=${words}
        placeholder=${thread ? t("继续补充，例如只调整下午的筛选条件，保留其他规则。") :
          t("比如，开盘找放量突破，午后找反弹。分成两套并行回测，其余参数你来定。")}
        disabled=${busy} onInput=${(e) => write(e.target.value)}
        onKeyDown=${(e) => { if (!e.isComposing && e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } }} />
      <div class="parallel-bar day-submit">
        ${!intent && catalogue && (words || thread) ? html`<div class="stack tight">
          <label class="day-check small"><input type="checkbox" checked=${!!archived}
            onChange=${(e) => { setLookup(e.target.checked); if (e.target.checked) attach(false); }} />允许助理查看历史策略目录</label>
          ${archived && html`<span class="small muted">目录只含引用编号、名称、分组、日期、模拟本金和标价口径。快照留在本机。</span>`}
          ${!archived && draft && html`<label class="day-check small"><input type="checkbox" checked=${include}
            onChange=${(e) => attach(e.target.checked)} />把当前草稿和手动修改发给助理</label>`}
        </div>` : draft && !intent ? html`<label class="day-check small"><input type="checkbox" checked=${include}
          onChange=${(e) => attach(e.target.checked)} />把当前草稿和手动修改发给助理</label>` :
          html`<span class="small muted">${!intent && (thread ? t("沿用这次对话中的草稿。手动改动仅保留在本页。") :
            t("助理会调用模型拟稿。你可以先看规则，再决定是否回测和授权。"))}</span>`}
        <div class="row wrap day-buttons">
          ${calculate && html`<button type="button" class="btn small ghost" disabled=${locked} onClick=${() => send()}>先看草稿</button>`}
          <button class="btn primary" type="button" disabled=${locked || !words.trim() || intent === "sensitive"} onClick=${() => send(calculate)}>
            <${Icon} name="arrow" size=${14} />${pending ? t("正在拟稿…") : intent ? t("仅在本页处理") : calculate ? t("编排并回测") : thread ? t("继续修改") : t("生成草稿")}
          </button>
        </div>
      </div>
      ${calculate && html`<div class="small muted">仅重放历史快照或原区间、原参数的已完成纯规则策略。其他草稿需另行确认。</div>`}
      ${intent === "sensitive" ? html`<div class="note" role="alert">请先移除账户、密码或密钥等敏感信息。这段内容没有发送。</div>` :
        intent === "funding" ? html`<div class="small muted">仅在本页预填，例如“改盯盘资金，每笔 500 美元，每日亏损上限 40 美元”。核对后再保存。</div>` :
          intent === "priority" ? html`<div class="small muted">输入“优先级：”和全部策略名称，用逗号分隔。核对后再保存。</div>` :
          intent ? html`<div class="small muted">只打开对应内容，不会发送给模型、保存设置或授权交易。</div>` :
          null}
      ${!thread && !words && html`<div class="day-examples">
        ${examples.map(([icon, label, text]) => html`<button type="button" class="btn small" key=${icon} title=${text}
          onClick=${() => { write(text); input.current.focus(); }}><${Icon} name=${icon} size=${15} />${label}</button>`)}
      </div>`}
      ${shortcuts.length > 0 && html`<details class="day-shortcuts small">
        <summary>本页操作</summary>
        <div class="row wrap">
          ${profiles.map((item) => html`<button class="btn small ghost" type="button" key=${item.key}
            disabled=${locked} onClick=${() => manualReplay(item)}>${t`历史复算 · ${item.profile.name[language]}`}</button>`)}
          ${shortcuts.map(([action, label]) => html`<button class="btn small ghost" type="button" key=${action}
            disabled=${locked} onClick=${() => jump(action)}>${label}</button>`)}
        </div>
      </details>`}
      ${error && html`<div class="note" role="alert">${error}
        ${pending && html`<button class="btn small" onClick=${() => fail("")}>重试</button>`}</div>`}
      ${(all ? cards : cards.slice(0, history ? 0 : 2)).map((row) => html`<div class="day-proposal parallel-bar" key=${row.id}>
        <div class="small stack tight"><b>${row.title}</b><span class="muted">${row.reason}</span>
          ${[row.study?.strategy, ...(row.study?.parallel || [])].some((s) => s?.include_rtpr) && html`<span>含 RTPR 标题</span>`}</div>
        <div class="row wrap day-buttons">
          <button type="button" class="btn small ghost" disabled=${locked} onClick=${() => dismiss(row)}>搁置</button>
          ${draft && !row.archive && selected !== row.id && html`<button type="button" class="btn small"
            disabled=${locked} onClick=${() => append(row.study)}>加入当前组合</button>`}
          <button type="button" class="btn small" disabled=${locked} onClick=${() => open(row)}>
            ${row.archive ? t("运行历史回测") : selected === row.id ? t("重新载入") : t("查看草稿")}</button>
        </div>
      </div>`)}
      ${cards.length > (history ? 0 : 2) && html`<div><button class="btn small ghost" aria-expanded=${all} onClick=${() => expand(!all)}>
        ${all ? t("收起较早草稿") : t`查看另外 ${cards.length - (history ? 0 : 2)} 份草稿`}</button></div>`}
    </div>
  <//>
  ${history && html`<${HistoryStudy} key=${history.id} row=${history} profiles=${profiles} runs=${data.history} Curve=${Curve} Facts=${Facts}
    close=${() => setHistory(null)} />`}
  </div>`;
}

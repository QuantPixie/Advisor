// The assistant: one conversation about everything on the dashboard, docked beside whatever page is
// open. It looks things up and answers; what it would change it proposes, as a card the reader
// applies or sets aside. Nothing it says changes anything by itself. Another conversation - the one
// with the analyst about a stock - can be pinned to it, so that it knows what the reader is talking about.

import { confirmAnalysis, api, query } from "./api.js";
import { EventEstimate } from "./event-estimate.js";
import { ago, integer } from "./format.js";
import { html, language, t } from "./i18n.js";
import { useEffect, useRef, useState } from "./lib.js";
import { Markdown } from "./markdown.js";
import { mergeSteps, Steps, WorkLive } from "./progress.js";
import { Changes } from "./prompts.js";
import { Chip, Icon, isSample, modelName, SampleTag, toast } from "./ui.js";

const STARTERS = [
  t("我的账户现在怎么样？各只持仓的成本和盈亏是多少"),
  t("帮我调研并选出三只适合长期持有的 AI 产业链股票"),
  t("今天有哪些事需要我处理"),
  t("让研判更看重长期价值，少理会短期波动"),
];
const KIND = { prompt: "doc", setting: "settings", watch: "plus", unwatch: "minus", analyse: "spark" };
const DECIDED = { applied: t("已应用"), dismissed: t("没有采用") };
// An exercise keeps nothing: the dashboard it belongs to reads the same storage.
const remembered = (key) => { try { return !api.history && localStorage.getItem(`qp.${key}`) || ""; } catch { return ""; } };
const remember = (key, value) => { if (!api.history) try { localStorage.setItem(`qp.${key}`, value); } catch { /* private mode */ } };
// Enter is a new line, so that the Enter that ends a word in an input method never sends anything.
// ⌘ (Ctrl off a Mac) + Enter sends to the queue; with Shift as well it steers the answer in the making.
const MAC = /Mac|iPhone|iPad/.test(navigator.userAgentData?.platform || navigator.platform || navigator.userAgent);
const MOD = MAC ? "⌘" : "Ctrl";
/** What a key in a text box asks for: "queue", "steer", or nothing. */
export const sendKey = (event) => (event.key === "Enter" && (event.metaKey || event.ctrlKey) && !event.isComposing
  ? (event.shiftKey ? "steer" : "queue") : "");
export const sendKeys = { queue: `${MOD}+Enter`, steer: `${MOD}+Shift+Enter` };

/**
 * Open the assistant from anywhere. `{ text, send, pin }` hands it something to say and a conversation to
 * keep in view (`{ kind: "discussion", symbol, thread, title }`: one of the conversations with the
 * analyst about a stock); `send` asks it at once, as a new conversation.
 */
export const openAssistant = (seed = {}) => window.dispatchEvent(new CustomEvent("qp:assistant-open", { detail: seed }));

const PINNED = {
  discussion: (pin) => (pin.title ? t`与分析师关于 ${pin.symbol} 的讨论：${pin.title}` : t`与分析师关于 ${pin.symbol} 的讨论`),
};
const pinName = (pin) => PINNED[pin.kind]?.(pin) || t("一段对话");
const pinKey = (pin) => `${pin.kind}:${pin.symbol}:${pin.thread || 0}`;
const samePin = (left, right) => pinKey(left) === pinKey(right);

/** What is pinned to a question, or to the next one: `onDrop(pin)` makes each removable. */
function Pins({ pins, onDrop }) {
  if (!pins?.length) return null;
  return html`<div class="row wrap pins">${pins.map((pin) => html`<span class="chip outline" key=${pinKey(pin)} title=${pinName(pin)}>
    <${Icon} name="pin" size=${12} /><span class="pin-name">${pinName(pin)}</span>
    ${onDrop && html`<button type="button" class="pin-drop" title="不再钉着" aria-label=${t`不再钉着${pinName(pin)}`} onClick=${() => onDrop(pin)}><${Icon} name="x" size=${11} /></button>`}
  </span>`)}</div>`;
}

/** The way in from the overview page: a question typed here opens the conversation with it already asked. */
export function AssistantEntry() {
  const [text, setText] = useState("");
  const input = useRef(null);
  const fill = (words) => {
    if (api.readOnly) return api.promptDownload();
    setText(text ? text + " " + words : words);
    input.current?.focus();
  };
  const ask = (words) => {
    if (!words.trim()) return openAssistant();
    openAssistant({ text: words.trim(), send: true });
    setText("");
  };
  return html`<section class="card ask" aria-label=${t("问助理")}>
    <form class="ask-row" onSubmit=${(event) => { event.preventDefault(); ask(text); }}
      onKeyDown=${(event) => { if (event.key !== "Enter" || event.target.tagName !== "INPUT") return; event.preventDefault(); if (sendKey(event)) ask(text); }}>
      <span class="ask-mark"><${Icon} name="chat" size=${18} /></span>
      <input class="input" ref=${input} readOnly=${api.readOnly} value=${text} onInput=${(event) => setText(event.target.value)} aria-label=${t("问助理")}
        placeholder=${t("问助理：选股、查账户、让它改提示词或设置，或者任何关于这台看板的事")} title=${t`${sendKeys.queue} 提问`} />
      <button class="btn primary" title=${sendKeys.queue}><${Icon} name="arrow" size=${14} />${text.trim() ? t("提问") : t("打开对话")}</button>
    </form>
    <div class="row wrap ask-starters">
      <span class="small muted">${t("点选后可编辑：")}</span>
      ${STARTERS.map((words) => html`<button type="button" key=${words} class="chip outline ask-chip" onClick=${() => fill(words)}>${words}</button>`)}
    </div>
  </section>`;
}

/** Something the assistant proposed: what it is, why, and the two things the reader can do about it. */
function Proposal({ made, onDecided }) {
  const [busy, setBusy] = useState(false);
  const decide = async (apply) => {
    if (apply && made.kind === "unwatch" && !confirm(t`把 ${made.symbol} 移出自选？只和它有关的新闻、讨论记录会一并删除。`)) return;
    setBusy(true);
    try {
      if (apply && made.kind === "analyse" && !await confirmAnalysis()) return setBusy(false);
      const answer = await (apply ? api.post(`/assistant/proposals/${made.id}`) : api.del(`/assistant/proposals/${made.id}`));
      const result = answer.proposals.find((other) => other.id === made.id);
      const outcome = result?.outcome;
      if (apply && made.kind === "intraday" && result?.run_id) {
        location.hash = `#/intraday?run=${encodeURIComponent(result.run_id)}`;
        window.dispatchEvent(new Event("qp:assistant-close"));
      }
      if (apply) toast({ title: made.title, body: outcome, icon: "check", tone: "good" });
      onDecided();
    } catch (failure) {
      toast({ title: failure.message, icon: "alert", tone: "serious", sticky: true });
      setBusy(false);
    }
  };
  const open = made.status === "open";
  return html`<div class=${`proposal ${open ? "" : "settled"}`}>
    <div class="row between wrap" style="gap: 6px 10px">
      <span class="row" style="gap: 8px"><${Icon} name=${KIND[made.kind] || "info"} size=${15} /><b>${made.title}</b></span>
      ${!open && html`<${Chip} icon=${made.status === "applied" ? "check" : "x"}>${DECIDED[made.status]}<//>`}
    </div>
    ${made.name && made.symbol && html`<div class="small muted">${made.name}</div>`}
    <div class="proposal-why">${made.reason}</div>
    ${made.kind === "event_monitor" && made.estimate && html`<div class="stack tight small">
      <div>${made.request.recipe.query}</div>
      <${EventEstimate} estimate=${made.estimate} recipe=${made.request.recipe} limit=${made.limit} />
      <div>应用后只跟踪线索和提醒，不会确认订单。</div>
      <a href="#/events" onClick=${() => window.dispatchEvent(new Event("qp:assistant-close"))}>查看事件监测</a>
    </div>`}
    ${made.kind === "intraday" && made.study && html`<div class="stack tight small">
      <span>${made.study.start} — ${made.study.end} · ${made.study.execution === "quotes" ? t("逐笔报价") : t("分钟线")}</span>
      ${made.study.parallel && html`<b>${t`组合模拟本金 ${`$${made.study.pool_usd}`}`}</b>`}
      ${[made.study.strategy, ...(made.study.parallel || [])].map((v, i) => html`<div class="stack tight" key=${i}>
      <b>${made.study.parallel && `${v.name} · `}${v.symbols.join(" · ")}</b>
      ${v.max_shares > 0 && html`<span>${t`每笔最多 ${v.max_shares} 股`}</span>`}
      <span>${v.fund_one_share ? t`模拟目标 ${`$${v.ticket_usd}`}` :
        t`模拟上限 ${`$${v.ticket_usd}`}`} · ${t`最多 ${Math.max(...v.signals.map((s) => s.hold || v.hold))} 分钟`}</span>
      ${v.fund_one_share && html`<span>预算允许时至少按一股试算。</span>`}
      <span>${t`本轮调用上限 · 决策模型 ${v.steps.some((s) => s.agent === "decision") ? v.decisions : 0} 次，标准模型 ${v.steps.some((s) => s.agent === "astra") ? v.astras : 0} 次`}</span>
      </div>`)}
      <span>实盘资金在应用时单独设置。</span>
      ${(open || made.run_id) && html`<a onClick=${() => window.dispatchEvent(new Event("qp:assistant-close"))}
        href=${open ? `#/intraday?proposal=${made.id}` : `#/intraday?run=${made.run_id}`}>${open ? t("查看和调整参数") : t("打开回测")}</a>`}
    </div>`}
    ${made.kind === "setting" && html`<div class="small muted stack tight">
      <div>${made.where}：${made.was} <${Icon} name="arrow" size=${12} /> ${made.becomes}</div>
      <div>这一项管什么：${made.about}</div></div>`}
    ${made.kind === "prompt" && html`<details class="ticket-basis" open=${open}><summary>改动的内容（划掉的是现在的写法，底色标出的是新的）</summary>
      <div style="margin-top: 8px"><${Changes} before=${made.before} after=${made.after} /></div></details>`}
    ${made.remember && html`<div class="small muted">同时记入背景档案：${html`<i>${made.remember}</i>`}</div>`}
    ${made.outcome && html`<div class="small muted">${made.outcome}</div>`}
    ${open && html`<div class="row" style="justify-content: flex-end">
      <button type="button" class="btn small" disabled=${busy} onClick=${() => decide(false)}>不用了</button>
      ${made.kind === "intraday_history" ? html`<a class="btn small primary"
        href=${`#/intraday?archive=${made.id}`} onClick=${() => window.dispatchEvent(new Event("qp:assistant-close"))}>前往交易台复算</a>` :
        html`<button type="button" class="btn small primary" disabled=${busy} onClick=${() => decide(true)}>
        ${busy ? html`<span class="spinner"></span>` : html`<${Icon} name="check" size=${13} />`}${made.kind === "intraday" ? t("启动回测") : t("应用")}</button>`}
    </div>`}
  </div>`;
}

// A count of tokens the way the reader counts them: in 万 in Chinese, in thousands elsewhere.
const counted = (tokens) => (tokens < 10000 ? integer(tokens)
  : language === "zh" ? `${(tokens / 10000).toFixed(1)} 万` : `${(tokens / 1000).toFixed(1)}k`);

/** What an answer in the making has said: what the server had kept when the page loaded, and what was pushed since. */
function heardSoFar(kept, pushed) {
  if (!kept || !pushed) return kept || pushed;
  // A model that starts on another step clears what was being written: an empty push is news too.
  return { started_at: kept.started_at, steps: mergeSteps(kept.steps, pushed.steps), writing: pushed.writing ?? kept.writing };
}

function Message({ row, told, last, onDecided, onAsk, onWithdraw }) {
  if (row.role === "reader") return html`<div class="talk reader"><div class="bubble">${row.text}</div><${Pins} pins=${row.pins} /></div>`;
  if (row.status === "pending") return html`<${WorkLive}
    told=${heardSoFar(row.told, told)} label=${t("助理正在查证和思考")} className="talk assistant working-on" clockTitle=${false} />`;
  if (row.status === "queued") return html`<div class="talk assistant queued" role="status">
    <div class="row between small muted"><span class="row" style="gap: 6px"><${Icon} name="clock" size=${13} />排队中：前面的回答结束后再答这条</span>
      <button type="button" class="btn ghost small" onClick=${() => onWithdraw(row.id)}>撤回</button></div>
  </div>`;
  const steps = row.steps || [], advice = row.advice || [];
  if (row.status === "stopped") return html`<div class="talk assistant stopped">
    <div class="small muted row" style="gap: 6px"><${Icon} name="bolt" size=${13} />${row.text}</div>
    ${steps.length > 0 && html`<details class="ticket-basis"><summary>${t`停下前查了 ${steps.length} 步，新的回答会接着用`}</summary>
      <div style="margin-top: 8px"><${Steps} steps=${steps} /></div></details>`}
  </div>`;
  const cost = [row.model && modelName(row.model), row.seconds && t`${Math.round(row.seconds)} 秒`,
    row.tokens && `${counted(row.tokens)} tokens`].filter(Boolean).join(" · ");
  return html`<div class="talk assistant">
    ${row.status === "failed" ? html`<div class="bubble failed">${row.text}</div>` : html`<${Markdown} text=${row.text} />`}
    ${isSample(row.model) && html`<div><${SampleTag} /></div>`}
    ${(row.proposals || []).map((made) => html`<${Proposal} key=${made.id} made=${made} onDecided=${onDecided} />`)}
    ${(steps.length > 0 || cost) && html`<details class="ticket-basis"><summary>${steps.length ? t`查了 ${steps.length} 步` : t("这次回答")}${cost ? ` · ${cost}` : ""}</summary>
      ${steps.length > 0 && html`<div style="margin-top: 8px"><${Steps} steps=${steps} /></div>`}</details>`}
    ${advice.length > 0 && html`<details class="ticket-basis">
      <summary>顾问意见 · ${[...new Set(advice.map((item) => item.advisor))].join(t("、"))}</summary>
      <div class="stack" style="margin-top: 8px">${advice.map((item, index) => html`<div class="advice" key=${index}>
        <div class="label small">${item.advisor}</div>
        <div class="small muted" style="white-space: pre-wrap">${item.question}</div>
        <div style="white-space: pre-wrap">${item.opinion}</div>
      </div>`)}</div>
    </details>`}
    ${last && row.follow_ups?.length > 0 && html`<div class="row wrap" style="gap: 6px">
      ${row.follow_ups.map((words) => html`<button type="button" key=${words} class="chip outline ask-chip" onClick=${() => onAsk(words)}>${words}</button>`)}</div>`}
  </div>`;
}

/** The conversation itself. `seed` ({ text, send, pin }) arrives from wherever the assistant was opened. */
function Conversation({ seed, onSeedUsed, wide, onWide, onClose }) {
  const [view, setView] = useState(null);  // the conversation on screen, as the server has it
  const [fresh, setFresh] = useState(false);  // a new conversation is being begun: nothing of the old one is shown
  const [told, setTold] = useState({});  // answer id -> what the answer in the making has said so far
  const [text, setText] = useState("");
  const [pins, setPins] = useState([]);  // the conversations the next question goes with
  const [sending, setSending] = useState(false);
  const list = useRef(null), box = useRef(null), showing = useRef(0);
  const fill = (event, words) => {
    setText(text ? text + "\n" + words : words);
    event.currentTarget.closest("details").open = false;
    box.current?.focus();
  };
  const messages = fresh || !view ? [] : view.messages;
  const waiting = messages.some((row) => row.status === "pending" || row.status === "queued");
  const unready = view?.unready || "";
  showing.current = fresh ? 0 : view?.thread || 0;

  const load = (thread = showing.current) => api.get(`/assistant${query({ thread })}`).then((next) => { setView(next); return next; });
  useEffect(() => {
    if (!seed?.send && !seed?.pin) load(0);  // came with something to ask or to pin: the seed decides what is shown
    box.current?.focus();
  }, []);
  // A conversation keeps what its last question was asked with, until the reader unpins it.
  useEffect(() => { if (!fresh) setPins(view?.pins || []); }, [view?.thread, fresh]);
  useEffect(() => {
    const heard = ({ detail }) => {
      if (detail.thread !== showing.current) return;
      if (detail.done || detail.started) return load();
      setTold((current) => {
        const before = current[detail.answer] || { steps: [], writing: "" };
        const steps = detail.step ? [...before.steps.filter((step) => step.n !== detail.step.n), detail.step] : before.steps;
        return { ...current, [detail.answer]: { started_at: before.started_at || new Date().toISOString(), steps, writing: detail.writing ?? before.writing } };
      });
    };
    window.addEventListener("qp:assistant", heard);
    return () => window.removeEventListener("qp:assistant", heard);
  }, []);
  useEffect(() => {  // the event stream is the usual messenger; this is for when it is not connected
    if (!waiting) return undefined;
    const timer = setInterval(() => load(), 5000);
    return () => clearInterval(timer);
  }, [waiting]);
  // A conversation opens at its latest words; an empty one at the top, where the assistant says what it can do.
  useEffect(() => { list.current?.scrollTo({ top: messages.length ? list.current.scrollHeight : 0 }); }, [messages.length, waiting, fresh]);

  // `how` matters only while an answer is in the making: "queue" waits for it, "steer" stops it and answers this now.
  const send = async (words, how = "queue", thread = showing.current, pinned = pins) => {
    if (!words.trim() || sending) return;
    setSending(true);
    try {
      setView(await api.post("/assistant", { text: words.trim(), thread, pins: pinned, how }));
      setFresh(false);
      setText("");
    } catch (failure) {
      toast({ title: failure.message, icon: "alert", tone: "serious" });
    } finally {
      setSending(false);
    }
  };
  useEffect(() => {
    if (!seed) return;
    const pinned = seed.pin ? [seed.pin] : [];
    if (seed.send && seed.text) send(seed.text, "queue", 0, pinned);  // asked from elsewhere: a conversation of its own
    else {
      if (seed.text) setText(seed.text);
      // Pinned from elsewhere: the latest conversation if it is already about this, or else a new one.
      // Decided in the same breath as that conversation is shown, or its own pins would replace this one.
      if (seed.pin) api.get(`/assistant${query({ thread: 0 })}`).then((latest) => {
        setView(latest);
        if (latest.pins.some((other) => samePin(other, seed.pin))) return setFresh(false);
        setFresh(true);
        setPins(pinned);
      });
      box.current?.focus();
    }
    onSeedUsed();
  }, [seed]);
  const forget = async () => {
    if (!confirm(t("删除这段对话？"))) return;
    setView(await api.del(`/assistant/${view.thread}`));
  };
  const withdraw = async (id) => {
    try { setView(await api.del(`/assistant/messages/${id}`)); } catch (failure) { toast({ title: failure.message, icon: "alert", tone: "serious" }); }
  };
  const canSend = !unready && !sending && text.trim();
  const answering = messages.some((row) => row.status === "pending");
  const threads = view?.threads || [];

  return html`<aside class=${`dock assistant ${wide ? "wide" : ""}`} role="complementary" aria-label="助理">
    <div class="drawer-head">
      <div class="card-title"><${Icon} name="chat" />助理</div>
      <div class="row" style="gap: 4px; min-width: 0">
        ${threads.length > 1 && html`<select class="select thread-pick" aria-label="历史对话" value=${fresh ? "" : view.thread}
          onChange=${(event) => { setFresh(false); load(Number(event.target.value)); }}>
          ${fresh && html`<option value="">新对话</option>`}
          ${threads.map((row) => html`<option key=${row.thread} value=${row.thread}>${ago(row.created_at)} · ${row.text.slice(0, language === "zh" ? 24 : 72)}</option>`)}</select>`}
        <button class="btn ghost icon" onClick=${() => { setFresh(true); setPins([]); box.current?.focus(); }} title="开始一段新对话" aria-label="新对话"><${Icon} name="plus" /></button>
        ${messages.length > 0 && !waiting && html`<button class="btn ghost icon" onClick=${forget} title="删除这段对话" aria-label="删除"><${Icon} name="trash" /></button>`}
        <button class="btn ghost icon hide-narrow" onClick=${onWide} title=${wide ? t("收窄") : t("展开，给表格和长回答更多地方")} aria-label="宽度"><${Icon} name="expand" /></button>
        <button class="btn ghost icon" onClick=${onClose} aria-label="关闭"><${Icon} name="x" /></button>
      </div>
    </div>
    <div class="dock-body" ref=${list}>
      ${messages.length === 0 && html`<div class="empty" style="padding: 24px 8px">
        <div class="empty-title">想知道什么，直接问</div>
        <div>它会去查你的账户、任何一只股票的行情与财报、看板存下的新闻和研判，也会上网查证，然后回答你。它只读不改：要改提示词、调整设置、增减自选股或重新研判时，
          它把改动拟成卡片，你点“应用”才生效；它没有任何办法下单。和分析师聊到一半的事，可以在那段讨论上点“钉给助理”，它就知道你在谈什么。</div>
      </div>`}
      ${messages.map((row, index) => html`<${Message} key=${row.id} row=${row} told=${told[row.id]} last=${index === messages.length - 1}
        onDecided=${() => load()} onAsk=${(words) => send(words)} onWithdraw=${withdraw} />`)}
    </div>
    <div class="dock-foot">
      ${unready && html`<div class="note"><${Icon} name="alert" /><div>${unready}</div></div>`}
      <${Pins} pins=${pins} onDrop=${(pin) => setPins(pins.filter((other) => !samePin(other, pin)))} />
      <details class="ticket-basis"><summary>常用问题（点选后可编辑）</summary>
        <div class="stack tight" style="align-items: stretch; width: 100%; margin-top: 4px">
          ${STARTERS.map((words) => html`<button type="button" key=${words} class="btn starter" disabled=${Boolean(unready)} onClick=${(event) => fill(event, words)}>${words}</button>`)}</div>
      </details>
      <textarea class="input" rows="3" ref=${box} value=${text} disabled=${Boolean(unready)}
        placeholder=${answering ? t("助理还在答。可以接着写：排入队列等它答完，直接引导让它停下改答这条")
          : t`问点什么。回车换行，${sendKeys.queue} 发送`}
        onInput=${(event) => setText(event.target.value)}
        onKeyDown=${(event) => { const how = sendKey(event); if (how) { event.preventDefault(); if (canSend) send(text, how); } }}></textarea>
      <div class="row between wrap send-row">
        <span class="small muted">内容仅供参考，不构成投资建议</span>
        <div class="row" style="gap: 6px">
          <button type="button" class="btn" disabled=${!canSend} onClick=${() => send(text, "steer")}
            title=${answering ? t`停下正在写的回答，带着它已经查到的内容马上答这条（${sendKeys.steer}）` : t`现在没有在答的问题，会直接发送（${sendKeys.steer}）`}>
            <${Icon} name="bolt" size=${14} />直接引导</button>
          <button type="button" class="btn primary" disabled=${!canSend} onClick=${() => send(text, "queue")}
            title=${answering ? t`等正在写的回答结束，再答这条（${sendKeys.queue}）` : t`现在没有在答的问题，会直接发送（${sendKeys.queue}）`}>
            ${sending ? html`<span class="spinner"></span>` : html`<${Icon} name="arrow" size=${14} />`}排入队列</button>
        </div>
      </div>
      <div class="small muted send-keys">${t`回车换行 · ${sendKeys.queue} 排入队列 · ${sendKeys.steer} 直接引导`}</div>
    </div>
  </aside>`;
}

/** The assistant's panel, mounted once beside every page and opened from anywhere. */
export function AssistantDock() {
  const [open, setOpen] = useState(false);
  const [seed, setSeed] = useState(null);
  const [wide, setWide] = useState(remembered("assistant.wide") === "1");
  useEffect(() => {
    const asked = ({ detail }) => { setOpen(true); setSeed(detail?.text || detail?.pin ? detail : null); };
    const escape = (event) => event.key === "Escape" && !event.defaultPrevented && setOpen(false);
    const close = () => setOpen(false);
    window.addEventListener("qp:assistant-close", close);
    window.addEventListener("qp:assistant-open", asked);
    window.addEventListener("keydown", escape);
    return () => {
      window.removeEventListener("qp:assistant-close", close);
      window.removeEventListener("qp:assistant-open", asked);
      window.removeEventListener("keydown", escape);
    };
  }, []);
  if (!open) return null;
  const widen = () => { remember("assistant.wide", wide ? "" : "1"); setWide(!wide); };
  return html`<${Conversation} seed=${seed} onSeedUsed=${() => setSeed(null)} wide=${wide} onWide=${widen} onClose=${() => setOpen(false)} />`;
}

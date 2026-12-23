// Talking the analysis over with the analyst: a panel that stays beside the page while the reader
// keeps reading, and a small bar that appears when they select a passage of the analysis.
// Nothing said here changes the advice by itself; an answer can offer a fresh analysis, and the
// reader decides whether to ask for it. What the analyst cannot look up it can offer to the assistant,
// and the reader decides that too; the conversation can be pinned to the assistant at any time.
// A stock may have several conversations: a new one begins with nothing of the others, and the
// earlier ones stay, to be read or taken up again.

import { confirmAnalysis, api, query } from "./api.js";
import { openAssistant, sendKey, sendKeys } from "./assistant.js";
import { ago } from "./format.js";
import { html, t } from "./i18n.js";
import { useEffect, useRef, useState } from "./lib.js";
import { useWork, WorkLive } from "./progress.js";
import { Chip, Icon, isSample, modelName, SampleTag, toast, useLive } from "./ui.js";

const KIND = { explain: t("解释这段"), ask: t("提问"), challenge: t("我有不同看法") };
const CHANGES = { no: t("不改变结论"), partly: t("细节上有调整"), yes: t("结论或计划需要改") };
const PLACEHOLDER = { ask: t("想问什么？比如：为什么第二批定在这个价位？"), challenge: t("说说你的看法和理由，分析师会判断策略要不要改。"),
  explain: t("可以补充你哪里没看懂（也可以直接发送）。") };
const MAX_QUOTE = 1200;

/**
 * The bar that follows a selection inside `[data-discuss]`. `onPick(kind, passage)` gets the choice.
 * Pressing a button must not clear the selection, hence the mousedown guard.
 */
export function SelectionBar({ onPick }) {
  const [picked, setPicked] = useState(null);  // { text, top, left }
  useEffect(() => {
    const read = () => {
      const selection = document.getSelection();
      const text = selection && !selection.isCollapsed ? selection.toString().trim() : "";
      const anchor = selection?.anchorNode?.parentElement;
      const inside = anchor?.closest("[data-discuss]") && !anchor.closest("input, textarea, button, .ticket, .dock, .tv-stage");
      if (text.length < 4 || !inside) return setPicked(null);
      const box = selection.getRangeAt(0).getBoundingClientRect();
      setPicked({ text: text.slice(0, MAX_QUOTE), top: box.top > 60 ? box.top - 46 : box.bottom + 8,
        left: Math.min(Math.max(box.left + box.width / 2, 150), window.innerWidth - 150) });
    };
    const hide = () => setPicked(null);
    document.addEventListener("mouseup", read);
    document.addEventListener("keyup", read);
    window.addEventListener("scroll", hide, true);
    return () => {
      document.removeEventListener("mouseup", read);
      document.removeEventListener("keyup", read);
      window.removeEventListener("scroll", hide, true);
    };
  }, []);
  if (!picked) return null;
  const choose = (kind) => {
    onPick(kind, picked.text);
    document.getSelection()?.removeAllRanges();
    setPicked(null);
  };
  return html`<div class="select-bar" style=${`top:${picked.top}px; left:${picked.left}px`} onMouseDown=${(event) => event.preventDefault()}>
    <button type="button" onClick=${() => choose("explain")}><${Icon} name="info" size=${13} />解释这段</button>
    <button type="button" onClick=${() => choose("ask")}><${Icon} name="search" size=${13} />就这段提问</button>
    <button type="button" onClick=${() => choose("challenge")}><${Icon} name="scale" size=${13} />我有不同看法</button>
  </div>`;
}

/** An answer in the making: what the analyst does and the words as it writes them. */
function Answering({ id }) {
  const told = useWork(`discussion:${id}`, true);
  return html`<${WorkLive} told=${told} label=${t("分析师正在想…")} />`;
}

function Message({ row, symbol, pin, onReanalysed, onWithdraw }) {
  const [busy, setBusy] = useState(false);
  const [handed, setHanded] = useState(false);
  // The reader's own click hands it over: the task as the analyst worded it, with this conversation pinned.
  const handOver = () => {
    openAssistant({ text: row.verdict.hand_over, send: true, pin });
    setHanded(true);
  };
  const redo = async () => {
    setBusy(true);
    try {
      if (!await confirmAnalysis()) return setBusy(false);
      await api.post(`/stocks/${symbol}/discussion/${row.id}/reanalyse`);
      toast({ title: t("已开始重新研判"), body: t("你的看法已记入背景档案；新的结论和计划出来后会提醒你。"), icon: "check", tone: "good" });
      onReanalysed();
    } catch (failure) {
      toast({ title: failure.message, icon: "alert", tone: "serious" });
      setBusy(false);
    }
  };
  if (row.role === "reader") {
    return html`<div class="talk reader">
      ${row.quote && html`<blockquote>${row.quote}</blockquote>`}
      <div class="bubble">${row.text}</div>
      <div class="small muted">${KIND[row.kind]} · ${ago(row.created_at)}</div>
    </div>`;
  }
  if (row.status === "pending") return html`<div class="talk analyst working-on"><${Answering} id=${row.id} /></div>`;
  if (row.status === "queued") return html`<div class="talk analyst queued" role="status">
    <div class="row between small muted"><span class="row" style="gap: 6px"><${Icon} name="clock" size=${13} />排队中：前面的回答结束后再答这条</span>
      <button type="button" class="btn ghost small" onClick=${() => onWithdraw(row.id)}>撤回</button></div>
  </div>`;
  if (row.status === "stopped") return html`<div class="talk analyst stopped">
    <div class="small muted row" style="gap: 6px"><${Icon} name="bolt" size=${13} />${row.text}</div>
  </div>`;
  const verdict = row.verdict;
  return html`<div class="talk analyst">
    <div class=${`bubble ${row.status === "failed" ? "failed" : ""}`}>${row.text}</div>
    <div class="row wrap small muted" style="gap: 6px">
      ${row.kind === "challenge" && verdict && html`<${Chip} icon=${verdict.changes_view === "no" ? "check" : "refresh"}>${CHANGES[verdict.changes_view]}<//>`}
      ${isSample(row.model) ? html`<${SampleTag} />` : row.model && html`<span>${modelName(row.model)}</span>`}
    </div>
    ${verdict?.remember && html`<div class="small muted">已记进背景档案，以后每次研判都会读到：${html`<i>${verdict.remember}</i>`}</div>`}
    ${verdict?.reanalyse && html`<div class="talk-offer">
      <div class="small">分析师认为这足以调整结论或计划。聊天不会直接改动它们：重新研判一次，才会给出新的结论和新的计划。</div>
      <button type="button" class="btn primary small" disabled=${busy} onClick=${redo}>
        ${busy ? html`<span class="spinner"></span>` : html`<${Icon} name="spark" size=${13} />`}据此重新研判</button>
    </div>`}
    ${verdict?.hand_over && html`<div class="talk-offer">
      <div class="small">这件事分析师手头查不了，助理可以。交给它的话是这样说的，这段讨论会一并带过去：<br /><i>${verdict.hand_over}</i></div>
      <button type="button" class="btn primary small" disabled=${handed} onClick=${handOver}>
        <${Icon} name=${handed ? "check" : "chat"} size=${13} />${handed ? t("已交给助理") : t("交给助理")}</button>
    </div>`}
  </div>`;
}

/**
 * The docked conversation. `seed` ({ kind, quote }) arrives from the selection bar and goes to the
 * conversation on screen; an "explain" seed is sent at once, the other two wait for the reader's words.
 */
export function DiscussionPanel({ symbol, seed, onSeedUsed, onClose, onReanalysed }) {
  const [view, setView] = useState(null);  // the conversation on screen, as the server has it, and the others there are
  const [fresh, setFresh] = useState(false);  // a new conversation is being begun: nothing of the others is shown
  const [kind, setKind] = useState("ask");
  const [quote, setQuote] = useState("");
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const list = useRef(null), box = useRef(null), showing = useRef(0);
  const messages = fresh || !view ? [] : view.messages;
  const threads = view?.threads || [];
  const waiting = messages.some((row) => row.status === "pending" || row.status === "queued");
  const answering = messages.some((row) => row.status === "pending");
  showing.current = fresh ? 0 : view?.thread || 0;

  // Thread 0 asks for the conversation last spoken in: what the panel opens on.
  const load = (thread = showing.current) => api.get(`/stocks/${symbol}/discussion${query({ thread })}`).then(setView);
  useEffect(() => { setFresh(false); load(0); }, [symbol]);
  useLive(["discussion"], (detail) => (!detail.symbol || detail.symbol === symbol) && load(), 300);
  useEffect(() => {  // the event stream is the usual messenger; this is for when it is not connected
    if (!waiting) return undefined;
    const timer = setInterval(() => load(), 5000);
    return () => clearInterval(timer);
  }, [waiting]);
  useEffect(() => { list.current?.scrollTo({ top: list.current.scrollHeight }); }, [messages.length, waiting, showing.current]);

  // `how` matters only while an answer is in the making: "queue" waits for it, "steer" stops it and answers this now.
  const send = async (as, passage, words, how = "queue") => {
    setSending(true);
    try {
      setView(await api.post(`/stocks/${symbol}/discussion`, { kind: as, text: words, quote: passage, thread: showing.current, how }));
      setFresh(false);
      setText("");
      setQuote("");
    } catch (failure) {
      toast({ title: failure.message, icon: "alert", tone: "serious" });
    } finally {
      setSending(false);
    }
  };
  useEffect(() => {
    if (!seed || !view) return;  // which conversation is on screen has to be known first
    if (seed.kind === "explain") send("explain", seed.quote, "");
    else { setKind(seed.kind); setQuote(seed.quote); box.current?.focus(); }
    onSeedUsed();
  }, [seed, !view]);
  const begin = () => { setFresh(true); box.current?.focus(); };
  const forget = async () => {
    if (!confirm(t("删除这段对话？这只股票的其他对话不受影响。"))) return;
    setView(await api.del(`/stocks/${symbol}/discussion/${view.thread}`));
  };
  const withdraw = async (id) => {
    try { setView(await api.del(`/stocks/${symbol}/discussion/messages/${id}`)); } catch (failure) { toast({ title: failure.message, icon: "alert", tone: "serious" }); }
  };
  const ready = view?.ready !== false;
  const canSend = ready && !sending && (text.trim() || (kind === "explain" && quote));
  const kinds = quote ? ["explain", "ask", "challenge"] : ["ask", "challenge"];
  // What the assistant is handed when this conversation is pinned to it: which one, and the words it is known by.
  const pin = { kind: "discussion", symbol, thread: showing.current, title: threads.find((row) => row.thread === showing.current)?.title };

  return html`<aside class="dock" role="complementary" aria-label="和分析师讨论">
    <div class="drawer-head">
      <div class="card-title"><${Icon} name="spark" />和分析师讨论 · ${symbol}</div>
      <div class="row" style="gap: 4px">
        ${messages.length > 0 && html`<button class="btn ghost icon" onClick=${() => openAssistant({ pin })}
          title="钉给助理：让它知道你们在谈什么，接着问它" aria-label="钉给助理"><${Icon} name="pin" /></button>`}
        ${messages.length > 0 && !waiting && html`<button class="btn ghost icon" onClick=${forget} title="删除这段对话" aria-label="删除"><${Icon} name="trash" /></button>`}
        <button class="btn ghost icon" onClick=${onClose} aria-label="关闭"><${Icon} name="x" /></button>
      </div>
    </div>
    ${threads.length > 0 && html`<div class="dock-threads">
      <select class="select thread-pick" aria-label="这只股票的各段对话" value=${fresh ? "" : view.thread}
        onChange=${(event) => { setFresh(false); load(Number(event.target.value)); }}>
        ${fresh && html`<option value="">新对话</option>`}
        ${threads.map((row) => html`<option key=${row.thread} value=${row.thread}>${ago(row.created_at)} · ${row.title}</option>`)}</select>
      <button class="btn small" disabled=${fresh} onClick=${begin} title="开始一段新对话：分析师不带着之前聊过的内容，之前的对话都留着"><${Icon} name="plus" size=${13} />新对话</button>
    </div>`}
    <div class="dock-body" ref=${list}>
      ${messages.length === 0 && html`<div class="empty" style="padding: 28px 8px">
        <div class="empty-title">${fresh ? t("新的一段对话") : t("想不明白的地方，直接问")}</div>
        <div>${fresh ? t("分析师不会带着之前聊过的内容，只看研判、行情、你的持仓和背景档案。之前的对话都还在，随时可以从上面切回去接着聊。")
          : t("在研判里划选一段文字，可以让分析师讲明白，或者就它提问。也可以把你的看法告诉它：它会判断策略要不要改，不会一味附和，也不会死守原判断。")}</div></div>`}
      ${messages.map((row) => html`<${Message} key=${row.id} row=${row} symbol=${symbol} pin=${pin} onReanalysed=${onReanalysed} onWithdraw=${withdraw} />`)}
    </div>
    <div class="dock-foot">
      ${quote && html`<div class="talk-quote"><blockquote>${quote}</blockquote>
        <button class="btn ghost icon small" onClick=${() => { setQuote(""); if (kind === "explain") setKind("ask"); }} aria-label="不引用这段"><${Icon} name="x" size=${13} /></button></div>`}
      <div class="segmented" role="tablist">${kinds.map((key) => html`<button type="button" key=${key} role="tab" class=${key === kind ? "on" : ""}
        aria-selected=${key === kind} onClick=${() => setKind(key)}>${KIND[key]}</button>`)}</div>
      <textarea class="input" rows="3" ref=${box} value=${text}
        placeholder=${!ready ? t("尚未配置模型通道，请前往「模型 → 模型通道」。")
          : answering ? t("分析师还在答。可以接着写：排入队列等它答完，直接引导让它停下改答这条") : PLACEHOLDER[kind]}
        disabled=${!ready} onInput=${(event) => setText(event.target.value)}
        onKeyDown=${(event) => { const how = sendKey(event); if (how) { event.preventDefault(); if (canSend) send(kind, quote, text, how); } }}></textarea>
      <div class="row send-row" style="justify-content: flex-end; gap: 6px">
          <button type="button" class="btn" disabled=${!canSend} onClick=${() => send(kind, quote, text, "steer")}
            title=${answering ? t`停下正在写的回答，马上答这条（${sendKeys.steer}）` : t`现在没有在答的问题，会直接发送（${sendKeys.steer}）`}>
            <${Icon} name="bolt" size=${14} />直接引导</button>
          <button type="button" class="btn primary" disabled=${!canSend} onClick=${() => send(kind, quote, text, "queue")}
            title=${answering ? t`等正在写的回答结束，再答这条（${sendKeys.queue}）` : t`现在没有在答的问题，会直接发送（${sendKeys.queue}）`}>
            ${sending ? html`<span class="spinner"></span>` : html`<${Icon} name="arrow" size=${14} />`}排入队列</button>
      </div>
      <div class="small muted send-keys">${t`回车换行 · ${sendKeys.queue} 排入队列 · ${sendKeys.steer} 直接引导`}</div>
    </div>
  </aside>`;
}

// Model work under way, followed live: each step as it happens and the answer as the model writes
// it - an analysis (`useProgress`), or anything else a page waits on (`useWork`). The server keeps
// what has been said so far, for a page opened halfway, and pushes the rest.

import { api } from "./api.js";
import { html, t } from "./i18n.js";
import { useEffect, useRef, useState } from "./lib.js";
import { Icon } from "./ui.js";

const STATE = { onboarding: t("正在回补新闻"), queued: t("已排队，即将开始分析"), running: t("正在分析") };
const ICON = { stage: "clock", task: "spark", call: "arrow", search: "search", read: "doc", ask: "scale", tool: "tool" };
const LOOKUP = { search: t("搜索"), read: t("读网页"), ask: t("咨询顾问") };

/** An address as a reader would say it: the site and where on it, without the scheme and the query. */
function address(text) {
  try {
    const url = new URL(text);
    return `${url.host.replace(/^www\./, "")}${url.pathname === "/" ? "" : url.pathname}`;
  } catch {
    return text;
  }
}

export const said = (step) => (step.kind === "read" ? t`读网页：${address(step.text)}`
  : step.kind === "ask" ? t`咨询顾问${step.who ? ` ${step.who}` : ""}：${step.text}`
  : LOOKUP[step.kind] ? t`${LOOKUP[step.kind]}：${step.text}`
  : step.model ? `${step.text} · ${step.model}` : step.text);

/** The steps of work under way or done, each with the icon of its kind. */
export function Steps({ steps, box }) {
  return html`<ol class="follow-steps" ref=${box}>${steps.map((step, index) => html`<li key=${step.n ?? index} data-kind=${step.kind}>
    <${Icon} name=${ICON[step.kind] || "info"} size=${13} /><span>${said(step)}</span></li>`)}</ol>`;
}

/** What the analysis is doing right now, in one line. */
export const progressLine = (told) => (told?.steps?.length ? said(told.steps[told.steps.length - 1]) : "");

// Steps are numbered, so one that arrives both pushed and in the snapshot is counted once.
export function mergeSteps(kept, pushed) {
  const replaced = new Set(pushed.map((step) => step.n));
  return [...kept.filter((step) => !replaced.has(step.n)), ...pushed].sort((left, right) => left.n - right.n);
}

const heard = (current, detail) => ({
  ...current,
  steps: detail.step ? mergeSteps(current?.steps || [], [detail.step]) : current?.steps || [],
  writing: detail.writing ?? current?.writing ?? "",
});

/** What the analysis of `symbol` has said so far, kept up to date for as long as it is `running`. */
export function useProgress(symbol, running) {
  const [told, setTold] = useState(null);
  useEffect(() => {
    if (!running) { setTold(null); return undefined; }
    let live = true, writingPushed = false;
    const hear = ({ detail }) => {
      if (detail.symbol !== symbol) return;
      writingPushed ||= detail.writing != null;
      setTold((current) => heard(current, detail));
    };
    window.addEventListener("qp:progress", hear);
    api.get(`/stocks/${symbol}/progress`).then((snapshot) => live && setTold((current) => (
      { ...snapshot, steps: mergeSteps(current?.steps || [], snapshot.steps || []), writing: writingPushed ? current.writing : snapshot.writing || "" })), () => {});
    return () => { live = false; window.removeEventListener("qp:progress", hear); };
  }, [symbol, running]);
  return told;
}

/**
 * What other model work the page waits on has said so far - a quick read, an answer in a discussion,
 * a test of a model - kept up to date while `active`. `key` names the work as the server does
 * (`Engine.following`): `"brief:NVDA"`, `"discussion:12"`, ...
 */
export function useWork(key, active) {
  const [told, setTold] = useState(null);
  useEffect(() => {
    if (!active || !key) { setTold(null); return undefined; }
    let live = true, writingPushed = false;
    const began = new Date().toISOString();  // until the server says when it began
    setTold({ started_at: began, steps: [], writing: "" });
    const hear = ({ detail }) => {
      if (detail.key !== key || detail.done) return;
      writingPushed ||= detail.writing != null;
      setTold((current) => heard(current, detail));
    };
    window.addEventListener("qp:work", hear);
    api.get(`/work/${encodeURIComponent(key)}`).then((snapshot) => live && snapshot?.started_at && setTold((current) => (
      { ...snapshot, steps: mergeSteps(current?.steps || [], snapshot.steps || []), writing: writingPushed ? current.writing : snapshot.writing || "" })), () => {});
    return () => { live = false; window.removeEventListener("qp:work", hear); };
  }, [key, active]);
  return told;
}

const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

/** Keep the newest steps and writing in view, and tick once a second since work started. */
function useReading(told) {
  const [now, setNow] = useState(Date.now());
  const steps = useRef(null), writing = useRef(null);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
    for (const box of [steps.current, writing.current]) if (box) box.scrollTop = box.scrollHeight;
  }, [told?.steps?.length, told?.writing]);
  const elapsed = told?.started_at ? Math.max(0, Math.round((now - Date.parse(told.started_at)) / 1000)) : null;
  return { steps, writing, elapsed, written: told?.writing?.trim() || "" };
}

/**
 * Model work under way, where its answer will appear: what it is doing and the words as they are
 * written. `compact` keeps to one line - the last words written, or else the last step - for a
 * place as small as a table cell.
 */
export function WorkLive({ told, label, compact = false, className = "work-live", clockTitle = true }) {
  const { steps, writing, elapsed, written } = useReading(told);
  const time = clock(elapsed ?? 0);
  if (compact) {
    const line = written ? written.split("\n").pop() : progressLine(told);
    return html`<div class="work-live compact small muted" role="status">
      <span class="row" style="gap: 6px"><span>${label}</span>
        <span style="font-variant-numeric: tabular-nums">${time}</span></span>
      ${line && html`<span class="work-line">${line}</span>`}</div>`;
  }
  return html`<div class=${className} role="status">
    <div class="row between small muted"><span class="row" style="gap: 6px"><span class="spinner"></span>${label}</span>
      <span style="font-variant-numeric: tabular-nums" title=${clockTitle ? t("已经用了多久") : undefined}>${time}</span></div>
    ${told?.steps?.length > 0 && html`<${Steps} steps=${told.steps} box=${steps} />`}
    ${written && html`<div class="follow-writing" ref=${writing}>${written}</div>`}
  </div>`;
}

function Following({ job, told, place, waits }) {
  const { steps, writing, elapsed, written } = useReading(told);
  return html`<div class="follow-card" style=${place} role="status">
    <div class="row between"><b>${STATE[job] || t("正在处理")}</b>
      ${elapsed != null && html`<span class="small muted" style="font-variant-numeric: tabular-nums" title="已经用了多久">${clock(elapsed)}</span>`}</div>
    ${told?.steps?.length > 0 && html`<${Steps} steps=${told.steps} box=${steps} />`}
    ${job === "running" && html`<div class=${`follow-writing ${written ? "" : "idle"}`} ref=${writing}>${written
      || (told?.steps?.length ? t("模型正在查证或思考，写下的内容会出现在这里…") : t("正在开始…"))}</div>`}
    ${job !== "running" && html`<div class="small muted">${waits || (job === "queued" ? t("前面的分析做完就轮到它。") : t("新闻补齐以后会自动开始第一次分析。"))}</div>`}
  </div>`;
}

/**
 * The button that asks for an analysis. While one is under way it shows that instead, and pointing
 * at it (or clicking it, where there is nothing to point with) shows the analysis as it goes - or,
 * while it has not begun, what it waits for (`waits`, in the queue's words).
 */
export function AnalyseButton({ job, told, onStart, waits }) {
  const [pointed, setPointed] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [place, setPlace] = useState("");
  const box = useRef(null);
  const shown = Boolean(job) && (pointed || pinned);
  useEffect(() => { if (!job) { setPointed(false); setPinned(false); } }, [job]);
  useEffect(() => {
    if (!pinned) return undefined;
    const away = (event) => box.current?.contains(event.target) || setPinned(false);
    const escape = (event) => event.key === "Escape" && setPinned(false);
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [pinned]);
  // The card hangs from the button, pulled in from whichever edge of the window it would cross.
  useEffect(() => {
    if (!shown) return;
    const rect = box.current.getBoundingClientRect(), width = Math.min(460, window.innerWidth - 24);
    const left = Math.max(12, Math.min(rect.left, window.innerWidth - width - 12));
    setPlace(`left: ${Math.round(left - rect.left)}px; width: ${width}px`);
  }, [shown]);
  return html`<span class="following" ref=${box}
    onPointerEnter=${(event) => event.pointerType === "mouse" && setPointed(true)}
    onPointerLeave=${(event) => event.pointerType === "mouse" && setPointed(false)}>
    <button class="btn primary" aria-busy=${Boolean(job)} aria-expanded=${job ? shown : undefined}
      onClick=${job ? () => setPinned(!pinned) : onStart}>
      ${job ? html`<span class="spinner"></span>` : html`<${Icon} name="spark" />`}${job ? t("分析中") : t("立即重新分析")}</button>
    ${shown && place && html`<${Following} job=${job} told=${told} place=${place} waits=${waits} />`}
  </span>`;
}

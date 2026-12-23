// The analyses asked for and not yet written (`Engine.queue`): where each one stands, what it waits
// for and until when. The overview shows them all; a stock's page says the same of its own.

import { confirmAnalysis, api } from "./api.js";
import { ago } from "./format.js";
import { html, t } from "./i18n.js";
import { useEffect, useState } from "./lib.js";
import { said } from "./progress.js";
import { Card, Chip, Icon, toast } from "./ui.js";

const pad = (number) => String(number).padStart(2, "0");
const timeOf = (iso) => { const date = new Date(iso); return `${pad(date.getHours())}:${pad(date.getMinutes())}`; };

/** A moment to come as the reader would say it: the time of day, and how far off it is. */
function moment(iso) {
  const seconds = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
  if (seconds <= 0) return t("马上");
  const away = seconds < 90 ? t`${seconds} 秒后` : seconds < 5400 ? t`约 ${Math.round(seconds / 60)} 分钟后` : t`约 ${Math.round(seconds / 3600)} 小时后`;
  return t`${timeOf(iso)}（${away}）`;
}

const failed = (row) => row.state === "waiting" && row.failures > 0;

/** Where one analysis stands and what it waits for, in a sentence. */
export function standing(row, queue) {
  if (row.state === "running") return t`正在研判${row.doing ? ` · ${said(row.doing)}` : ""}`;
  if (row.state === "onboarding") return t("正在回补近期新闻，补齐后开始首次研判");
  if (row.waits === "budget") return t`已达到模型预算，美东午夜恢复（本地时间 ${timeOf(row.until)}）`;
  if (row.waits === "model") return t("没有可用的模型通道，配置好以后自动开始");
  if (row.waits === "settling") return t`新闻刚到，先等相关报道到齐再一起研判，${moment(row.until)}开始`;
  if (row.waits === "retry") return t`已经失败 ${row.failures} 次，${moment(row.until)}自动再试`;
  if (row.waits === "channel") return t`模型调用接连失败，欠下的研判隔一段时间试一份，最早 ${moment(row.until)}轮到它`;
  if (!row.ahead) return t("轮到它了，马上开始");
  const pace = queue?.slowed ? t("刚有研判失败，暂时一份一份地做") : queue?.at_once ? t`同时最多做 ${queue.at_once} 份` : "";
  return t`排队中，前面还有 ${row.ahead} 份${pace && t`（${pace}）`}`;
}

/** The same in a few words, for a table cell. */
export const brief = (row) => (row.state === "running" ? t("正在分析")
  : row.state === "onboarding" ? t("正在回补新闻")
  : row.waits === "budget" ? t("已达到预算，美东午夜恢复")
  : row.waits === "model" ? t("等模型通道")
  : row.waits === "settling" ? t`等报道到齐 · ${timeOf(row.until)} 开始`
  : row.ahead ? t`排队中 · 前面 ${row.ahead} 份` : t("即将开始"));

/** Ask for a stock's analysis now: what the reader asks for waits for no retry. */
export const analyseNow = (symbol) => confirmAnalysis().then((ok) => ok && api.post(`/stocks/${symbol}/analyze`)).then(
  (started) => started && toast({ title: t`${symbol} 已重新发起研判`, body: t("你发起的研判排在最前面，不等重试时间。"), icon: "check", tone: "good" }),
  (failure) => toast({ title: failure.message, icon: "alert", tone: "serious" }));

/** Why the last attempt failed, and what the reader can do about it. */
function Failure({ row }) {
  return html`<div class="small muted queue-error" title=${row.error}>上次没有做出来的原因：${row.error}</div>
    ${row.hint && html`<div class="small">${row.hint}</div>`}`;
}

/** The newest step each analysis under way has told of, as pushed: the page's own data is older. */
function useSteps() {
  const [steps, setSteps] = useState({});
  useEffect(() => {
    const hear = ({ detail }) => detail.step && setSteps((current) => ({ ...current, [detail.symbol]: { step: detail.step, at: Date.now() } }));
    window.addEventListener("qp:progress", hear);
    return () => window.removeEventListener("qp:progress", hear);
  }, []);
  return steps;
}

function Row({ row, queue }) {
  // A step under way can be as long as the question put to an advisor: one line here, all of it on its page.
  const running = row.state === "running", where = standing(row, queue);
  return html`<div class="feed-item queue-row">
    <div class="row between wrap" style="gap: 6px 12px">
      <div class=${running ? "row queue-doing" : "row wrap"} style="gap: 6px 10px; min-width: 0">
        <a class="symbol" href=${`#/stock/${row.symbol}`}>${row.symbol}</a>
        ${running ? html`<span class="spinner"></span>` : failed(row) && html`<${Icon} name="alert" size=${14} />`}
        <span class=${running ? "clip" : "muted"} title=${running ? where : null}>${where}</span>
      </div>
      <div class="row" style="gap: 10px">
        <span class="small muted nowrap">${row.trigger}${row.started_at ? t` · ${ago(row.started_at)}开始` : row.asked_at ? t` · ${ago(row.asked_at)}提出` : ""}</span>
        ${failed(row) ? html`<button class="btn small" onClick=${() => analyseNow(row.symbol)}>马上再试</button>`
          : running && html`<a class="btn small" href=${`#/stock/${row.symbol}`}>看过程<${Icon} name="chevron" size=${13} /></a>`}
      </div>
    </div>
    ${row.note && html`<div class="small muted">起因：${row.note}</div>`}
    ${row.news_pending && html`<div class="small muted">有新的重要新闻，正在核对以并入本次研判。</div>`}
    ${row.news_added > 0 && html`<div class="small muted">研判开始后新增 ${row.news_added} 条重要新闻，已并入本次研判。</div>`}
    ${row.again && html`<div class="small muted">这一份做着的时候又有新的请求（${row.again}），写完接着再做一份。</div>`}
    ${failed(row) && html`<${Failure} row=${row} />`}
    ${row.capped && html`<div class="small muted">今天的研判次数已经用完（${queue.today.written} / ${queue.today.ceiling}），轮到它时会跳过。
      想要这一份，到它的页面点“立即重新分析”：你发起的不受上限限制。</div>`}
  </div>`;
}

/** Every analysis asked for and not yet written, across the watchlist; nothing when there is none. */
export function QueueCard({ queue, at }) {
  const steps = useSteps();
  // A step pushed since the page's data arrived is the newer word on what a running analysis is doing.
  const rows = (queue?.rows || []).map((row) => (row.state === "running" && steps[row.symbol]?.at > at ? { ...row, doing: steps[row.symbol].step } : row));
  if (!rows.length) return null;
  const running = rows.filter((row) => row.state === "running").length, owed = rows.filter(failed).length;
  const waiting = rows.length - running - owed;
  const counted = [running && t`${running} 份正在做`, waiting && t`${waiting} 份在等`, owed && t`${owed} 份失败后等重试`].filter(Boolean).join(t("，"));
  return html`<${Card} flush class="section-gap" title="研判队列" icon="clock"
    sub=${t`${counted}。每一份在等什么、等到什么时候都写在这里`}
    actions=${html`<span class="small muted nowrap" title="每天深度研判的上限在“设置”里；你手动发起的和计划要求的不计入">今天已写 ${queue.today.written} / ${queue.today.ceiling} 份</span>`}>
    <div class="feed">${rows.map((row) => html`<${Row} key=${row.symbol} row=${row} queue=${queue} />`)}</div>
  <//>`;
}

/** A stock's own place in the queue, for its page: a line while it waits, and why when it failed. */
export function Waiting({ row }) {
  if (!row || row.state === "running") return null;
  return html`<div class="queue-note small" style="margin-top: 14px" role="status">
    <div class="row" style="gap: 8px; align-items: flex-start">
      ${failed(row) ? html`<${Icon} name="alert" size=${14} />` : html`<span class="spinner"></span>`}
      <div class="grow" style="min-width: 0">
        <div>${failed(row) ? t("上一次研判没有做出来：") : ""}${standing(row)}${failed(row) ? t("；点“立即重新分析”马上再试") : ""}。</div>
        ${failed(row) && html`<${Failure} row=${row} />`}
        ${row.capped && html`<div class="muted">今天的研判次数已经用完，轮到它时会跳过；点“立即重新分析”发起的不受上限限制。</div>`}
      </div>
    </div>
  </div>`;
}

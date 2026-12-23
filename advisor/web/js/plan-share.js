// Local export. The original names are private hints beside the editor, never canvas inputs.
import { html, t } from "./i18n.js";
import { useLayoutEffect, useRef, useState } from "./lib.js";
import { Modal, toast } from "./ui.js";

const day = (date) => date && Number.isFinite(+new Date(date))
  ? new Date(date).toLocaleDateString("sv-SE", { timeZone: "America/New_York" }) : t("日期待定", "label");
const price = (n) => Number.isFinite(n) && n > 0 ? n.toFixed(n < 1 ? 4 : 2) : "—";
const percent = (n) => Number.isFinite(n) && n >= 0 && n <= 100;
function action(row) {
  if (row.kind === "stop") return t`止损价 ${price(row.price)}`;
  const verb = row.kind === "buy"
    ? (percent(row.weight_pct) ? t`买入计划仓位的 ${row.weight_pct}%` : t("买入"))
    : (percent(row.sell_pct) ? t`卖出可卖股数的 ${row.sell_pct}%` : t("卖出"));
  return row.price == null ? verb : t`${verb} · 价位 ${price(row.price)}`;
}

function responses(outcome) {
  const steps = [...outcome.acts, ...outcome.lines].map(action);
  if (outcome.drops.length) steps.push(t`撤下 ${outcome.drops.length} 步`);
  return steps.length ? steps : [t("按原计划继续")];
}

// Only the reader can supply new words. Keep numbers, identifiers and common private terms out.
const valid = (name) => /^[\p{L} ·-]{1,30}$/u.test(name) && name.trim()
  && !/账户|账号|成本|持仓|股数|券商|订单|备注|account|cost|broker|shares|holdings|order|notes/i.test(name);

function picture(canvas, { symbol, event, names, stop, dark }) {
  const ctx = canvas.getContext("2d");
  const ink = dark ? "#f4f8fc" : "#152b39", secondary = dark ? "#b6cad8" : "#46616d";
  const accent = dark ? "#61e5c6" : "#006b5e";
  function line(value, x, y, size, color = ink, width = 936, weight = 500) {
    ctx.font = weight + " " + size + "px system-ui, sans-serif";
    ctx.fillStyle = color;
    ctx.fillText(value, x, y, width);
  }
  ctx.fillStyle = dark ? "#10202c" : "#eef5f4";
  ctx.fillRect(0, 0, 1080, 1350);
  line("QuantPixie™", 72, 90, 40, accent, 310, 750);
  line(t("消息来之前，对策已写好。"), 421, 88, 30, secondary, 588);
  line(symbol, 72, 215, 92, ink, 520, 800);
  line(t`止损价 ${price(stop)}`, 623, 210, 37, ink, 385);
  line(valid(names[0]) ? names[0] : "—", 72, 307, 54, ink, 936, 700);
  // 'at' is already a New York calendar date. 'due' is the review instant in UTC.
  const scheduled = /^\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?$/.test(event.at)
    ? event.at.slice(0, 10) : t("日期待定", "label");
  line(t`事件日期（美东） ${scheduled}`, 72, 370, 32, secondary, 450);
  line(t`计划核对（美东） ${day(event.due)}`, 555, 370, 32, secondary, 453);
  const height = 735 / event.outcomes.length;
  event.outcomes.forEach((outcome, i) => {
    const y = 415 + i * height;
    ctx.fillStyle = dark ? "#1b3343" : "#ffffff";
    ctx.beginPath();
    ctx.roundRect(70, y, 940, height - 22, 28);
    ctx.fill();
    line(valid(names[i + 1]) ? names[i + 1] : "—", 108, y + 67, 43, ink, 587, 650);
    line(percent(outcome.probability) ? t`估计 ${outcome.probability}%` : t("概率未知"), 723, y + 66, 35, accent, 250, 650);
    if (percent(outcome.probability)) {
      ctx.fillStyle = dark ? "#365466" : "#e5efee";
      ctx.fillRect(108, y + height - 56, 864, 9);
      ctx.fillStyle = accent;
      ctx.fillRect(108, y + height - 56, 8.64 * outcome.probability, 9);
    }
    const steps = responses(outcome);
    const gap = Math.min(62, (height - 150) / steps.length);
    steps.forEach((step, j) => line(step, 108, y + 78 + gap * (j + 1), Math.min(37, gap * .81), secondary, 865));
  });
  line(t`制图日期（美东） ${day(new Date())}`, 72, 1217, 32, ink);
  line(t("仅供交流，不构成投资建议。估计概率可能有误。"), 72, 1282, 30, secondary);
}

function Editor({ symbol, event, stop, dark, onDark }) {
  const canvas = useRef();
  const [names, setNames] = useState(() => [
    t("待核对事件"),
    ...event.outcomes.map((_, i) => t`结果 ${String.fromCharCode(65 + i)}`),
  ]);
  const safe = names.every(valid);
  useLayoutEffect(() => picture(canvas.current, { symbol, event, names, stop, dark }), [symbol, event, names, stop, dark]);
  const filename = symbol + ".png";
  const save = () => {
    const link = document.createElement("a");
    link.download = filename;
    link.href = canvas.current.toDataURL("image/png");
    link.click();
  };
  const share = async () => {
    try {
      const blob = await new Promise((resolve) => canvas.current.toBlob(resolve));
      if (!blob) throw new Error();
      await navigator.share({ files: [new File([blob], filename, { type: "image/png" })] });
    } catch (error) {
      if (error.name !== "AbortError") toast(t("无法分享，请下载图片。"));
    }
  };
  return html`<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:20px;align-items:start">
    <div class="stack">
      <div class="small muted">图片在本机生成。原文只供核对，请给事件和结果起个简短的名字，别写个人信息。</div>
      ${[event.what, ...event.outcomes.map((row) => row.label)].map((hint, i) => html`
        <label class="stack tight" key=${i}><span class="small" style="overflow-wrap:anywhere">${hint}</span>
          <input maxlength="30" value=${names[i]} onInput=${(e) => setNames(names.map((name, j) => j === i ? e.target.value : name))} />
        </label>`)}
      ${!safe && html`<div role="alert">请用文字填写简短名称，去掉数字、特殊符号和个人信息。</div>`}
      <label><input type="checkbox" checked=${dark} onChange=${(e) => onDark(e.target.checked)} /> 使用深色背景</label>
    </div>
    <div class="stack">
      <canvas ref=${canvas} width="1080" height="1350" style="width:100%;height:auto;border-radius:12px" aria-label="分享图预览"></canvas>
      <div class="row wrap">
        <button class="btn primary" disabled=${!safe} onClick=${save}>下载 PNG</button>
        ${navigator.share && navigator.canShare?.({ files: [new File([], filename, { type: "image/png" })] })
          && html`<button class="btn" disabled=${!safe} onClick=${share}>分享图片</button>`}
      </div>
    </div>
  </div>`;
}

export function PlanShare({ symbol, plan }) {
  const [id, choose] = useState(null);
  const [dark, setDark] = useState(document.documentElement.dataset.theme === "dark");
  const events = plan.graph?.events.filter((row) => row.awaited && row.outcomes.length);
  if (!events?.length || !/^[A-Z][A-Z.-]{0,12}$/.test(symbol)) return null;
  const event = events.find((row) => row.id === id);
  return html`<button type="button" class="btn small" onClick=${() => choose(events[0].id)}>生成分享图</button>
    ${event && html`<${Modal} title=${t("分享图预览")} wide onClose=${() => choose(null)}>
      ${events.length > 1 && html`<select aria-label="选择事件" value=${id} onChange=${(e) => choose(e.target.value)}>
        ${events.map((row) => html`<option value=${row.id}>${row.what}</option>`)}
      </select>`}
      <${Editor} key=${id} symbol=${symbol} event=${event} stop=${(plan.stop || plan.invalidation)?.price} dark=${dark} onDark=${setDark} />
    <//>`}`;
}

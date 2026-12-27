// Shared building blocks: icons, badges, meters, overlays and the data hooks every page uses.

import { api } from "./api.js";
import { dateTime, pct, price } from "./format.js";
import { html, language, t } from "./i18n.js";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from "./lib.js";

export const Meta = createContext(null);
export const useMeta = () => useContext(Meta);

// What the reader calls the broker their account is with. Dialogs and confirm() texts name it, and
// not all of them are components, so it is kept here; the shell sets it from the server's reference data.
let broker = t("券商");
export const brokerName = () => broker;
export const setBrokerName = (name) => { broker = name || t("券商"); };

/** An answer the demo wrote from its built-in samples (`sample_answers.py`): no model had a part in it. */
export const isSample = (model) => String(model || "").startsWith("builtin:");
export const modelName = (model) => isSample(model) ? t("内置示例") : String(model || "").replace(/^\w+:/, "");
export const SampleTag = () => html`<span class="demo-tag" title="演示用的内置示例，没有模型参与">示例内容</span>`;

const ICONS = {
  star: "m12 2 3.1 6.4 7 1-5.1 5 1.2 7-6.2-3.3-6.2 3.3 1.2-7-5.1-5 7-1z",
  menu: "M3 6h18M3 12h18M3 18h18",
  home: "M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z",
  news: "M4 5h13v14H6a2 2 0 0 1-2-2zM17 9h3v8a2 2 0 0 1-2 2M8 9h5M8 13h5M8 17h3",
  bell: "M6 16v-5a6 6 0 1 1 12 0v5l2 2H4zM10 20a2 2 0 0 0 4 0",
  settings: "M4 7h10M18 7h2M4 17h4M12 17h8M16 5v4M10 15v4",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-3.5-3.5",
  plus: "M12 5v14M5 12h14",
  minus: "M5 12h14",
  x: "M6 6l12 12M18 6 6 18",
  check: "M5 12.5 10 17.5 19 7",
  alert: "M12 4 2.5 20h19zM12 10v4.5M12 17.5v.01",
  arrow: "M5 12h14M13 6l6 6-6 6",
  eye: "M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12zM12 9.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 0 0 0-5.6z",
  refresh: "M20 11a8 8 0 0 0-14.3-4.3L4 8.5M4 4v4.5h4.5M4 13a8 8 0 0 0 14.3 4.3L20 15.5M20 20v-4.5h-4.5",
  external: "M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5",
  shield: "M12 3 4.5 6v5.5c0 4.6 3.1 7.9 7.5 9.5 4.4-1.6 7.5-4.9 7.5-9.5V6z",
  sun: "M12 7.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M4.9 4.9l1.8 1.8M17.3 17.3l1.8 1.8M4.9 19.1l1.8-1.8M17.3 6.7l1.8-1.8",
  moon: "M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5z",
  mute: "M6 16v-5a6 6 0 0 1 9.5-4.9M18 11v5l2 2H8M10 20a2 2 0 0 0 4 0M3 3l18 18",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6",
  edit: "M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4",
  clock: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 7.5V12l3 2",
  bolt: "M13 3 4 14h7l-1 7 10-12h-7l1-6z",
  spark: "M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z",
  info: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 11v5.5M12 7.5v.01",
  chart: "M4 20V4M4 20h16M8 16l3.5-5 3 3L20 7",
  chevron: "M9 6l6 6-6 6",
  wallet: "M4 7a2 2 0 0 1 2-2h12v4M4 7v10a2 2 0 0 0 2 2h14V9H6a2 2 0 0 1-2-2zM16 14h.01",
  target: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 12h.01",
  scale: "M12 4v16M7 20h10M5 8h14M5 8l-2.5 6a3 3 0 0 0 5 0zM19 8l-2.5 6a3 3 0 0 0 5 0z",
  logout: "M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h5M15 8l4 4-4 4M19 12H9",
  doc: "M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6",
  trend: "M3 17l6-6 4 4 8-8M15 7h6v6",
  layers: "M12 4 3 9l9 5 9-5zM3 14l9 5 9-5",
  chat: "M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-7l-4.5 3.5V17H6a2 2 0 0 1-2-2zM8.5 9h7M8.5 12.5h4.5",
  tool: "M14.5 5.5a4 4 0 0 0-5.2 5.2L4 16v4h4l5.3-5.3a4 4 0 0 0 5.2-5.2L16 12l-2.5-.5L13 9z",
  expand: "M9 4H4v5M15 4h5v5M9 20H4v-5M15 20h5v-5",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1-1",
  pin: "M9 4h6l-1 6 3.5 3.5V15h-11v-1.5L10 10zM12 15v5.5",
  people: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20a6.5 6.5 0 0 1 13 0M16 4.3a3.5 3.5 0 0 1 0 6.4M18 14.2a6.5 6.5 0 0 1 3.5 5.8",
  download: "M12 4v11M7 11l5 5 5-5M5 20h14",
  upload: "M12 16V5M7 9l5-5 5 5M5 20h14",
};

export function Icon({ name, size = 16, rotate = 0, width = 1.8 }) {
  return html`<svg width=${size} height=${size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width=${width} stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"
    style=${rotate ? `transform: rotate(${rotate}deg)` : null}><path d=${ICONS[name]} /></svg>`;
}

// ---------- semantics shared with the server ----------

const STANCE_TONE = { up: "up", down: "down", buy: "up", accumulate: "up", hold: "flat", watch: "flat", reduce: "down", avoid: "down" };
const STANCE_ANGLE = { up: -90, down: 90, sideways: 0, buy: -90, accumulate: -45, hold: 0, reduce: 45, avoid: 90 };

export const stanceTone = (stance) => STANCE_TONE[stance] || "flat";

/** Map a 0-100 risk score to a severity class; higher is worse. */
export function severity(score) {
  if (score == null) return "accent";
  return score < 30 ? "good" : score < 55 ? "warning" : score < 75 ? "serious" : "critical";
}
const SEVERITY_ICON = { good: "check", warning: "info", serious: "alert", critical: "alert", accent: "info" };
const GRADE_SEVERITY = { A: "good", B: "good", C: "warning", D: "serious", E: "critical" };
export const volatilityLabel = (gauge) =>
  gauge == null ? "—" : gauge < 30 ? t("平稳") : gauge < 55 ? t("中等") : gauge < 75 ? t("剧烈") : t("极端");

export function StanceBadge({ stance, large }) {
  const meta = useMeta();
  if (!stance) return html`<span class="chip outline">待分析</span>`;
  return html`<span class=${`stance tone-${stanceTone(stance)} ${large ? "large" : ""}`}>
    ${stance === "watch" || stance === "volatile"
      ? html`<${Icon} name="eye" size=${large ? 18 : 14} />`
      : html`<${Icon} name="arrow" size=${large ? 18 : 14} rotate=${STANCE_ANGLE[stance]} width=${2.2} />`}
    ${meta.stances[stance]}
  </span>`;
}

export function Delta({ value, digits = 2, suffix = "", dollars = false }) {
  if (value == null) return html`<span class="flat">—</span>`;
  const direction = value > 0 ? "up" : value < 0 ? "down" : "flat";
  return html`<span class=${`delta ${direction}`}>
    ${direction !== "flat" && html`<svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true">
      <path d=${direction === "up" ? "M5 1 9.5 9h-9z" : "M5 9 .5 1h9z"} fill="currentColor" /></svg>`}
    ${dollars ? `${value > 0 ? "+" : ""}${price(value)}` : pct(value, digits)}${suffix}
  </span>`;
}

/** A labelled bar. `tone` is a severity class name, or "accent" for neutral magnitude. */
export function Meter({ label, value, max = 100, tone = "accent", display, inline }) {
  const share = value == null ? 0 : Math.max(0, Math.min(1, value / max));
  const text = display ?? (value == null ? "—" : Math.round(value));
  if (inline) {
    return html`<span class=${`meter inline sev-${tone}`} title=${label ? `${label} ${text}` : null}>
      <span class="meter-track"><span class="meter-fill" style=${`width:${share * 100}%`}></span></span>
      <span class="num small">${text}</span>
    </span>`;
  }
  return html`<div class=${`meter sev-${tone}`}>
    <div class="meter-head"><span>${label}</span><b class="num">${text}</b></div>
    <div class="meter-track"><div class="meter-fill" style=${`width:${share * 100}%`}></div></div>
  </div>`;
}

export function RiskMeter({ label, score, level, inline }) {
  const tone = severity(score);
  // A level and its score are one reading: they never part at the end of a line, beside however long a label.
  const display = score == null ? "—" : level ? `${level} · ${score}` : `${score}`;
  return html`<${Meter} label=${label} value=${score} tone=${tone} display=${display} inline=${inline} />`;
}

export function SeverityIcon({ score, size = 15 }) {
  const tone = severity(score);
  return html`<span class=${`sev-icon sev-${tone}`}><${Icon} name=${SEVERITY_ICON[tone]} size=${size} /></span>`;
}

export function Grade({ grade, large }) {
  if (!grade) return html`<span class="flat">—</span>`;
  return html`<span class=${`grade sev-${GRADE_SEVERITY[grade]} ${large ? "large" : ""}`}>${grade}</span>`;
}

export function Chip({ icon, children, outline, title, wraps }) {
  return html`<span class=${`chip ${outline ? "outline" : ""} ${wraps ? "wraps" : ""}`} title=${title}>
    ${icon && html`<${Icon} name=${icon} size=${12} />`}${children}
  </span>`;
}

// The words of an analysis a reader may meet here first: what each means, and an example of it.
const TERMS = {
  conviction: [t("分析师给自己的判断打的分，满分 100。它不代表胜率，也不代表上涨的概率。"),
    t("例如 80 分表示依据比较充分，判断仍然可能出错。")],
  manipulation: [t("这条消息有多像是为了影响股价放出来的。分数是模型分和规则分的平均，到 70 分时，买入类建议会降为观望。"),
    t("例如模型给 80 分、规则给 64 分，平均 72 分，“买入”就会改成“观望”。")],
  holdability: [t("判断错了、买入后下跌，能不能拿得住的评级。A 最好，E 最差。"),
    t("例如 A 级公司被套后较有条件等它回来，E 级公司不适合硬扛。")],
  invalidation: [t("股价跌破这里，原来的买入理由就不成立了。"),
    t("例如失效位是 90 美元，跌破后应该重新判断，不要再按原来的理由买入。")],
  cap: [t("这只股票最多占你总资金的比例，由规则计算。"),
    t("例如总资金 1 万美元、上限 10%，这只股票最多放 1000 美元。")],
  standing: [t("你提前确认一张订单的条件、数量和期限。条件满足后，系统核对通过就提交，不再问你。"),
    t("例如预授权“跌破 90 美元全部卖出”。没有预授权时，到价只提醒你。")],
};
let terms = 0;

/**
 * A word with its meaning a tap away: a button that opens an explanation and an example in the page,
 * under the line it stands in, so that nothing being read is covered. Escape or a click anywhere else closes it.
 * It closes on the click and not on the press, or what is being pressed would move away first. The layout
 * effect listens before the explanation is seen, so that an Escape right after it opened is heard.
 */
export function Term({ name, chip = false, children }) {
  const [open, setOpen] = useState(false);
  const [id] = useState(() => `term-${terms += 1}`);
  const box = useRef(null), button = useRef(null);
  useLayoutEffect(() => {
    if (!open) return undefined;
    const away = (event) => box.current?.contains(event.target) || setOpen(false);
    const escape = (event) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      setOpen(false);
      if (box.current?.contains(document.activeElement)) button.current?.focus();
    };
    document.addEventListener("click", away, true);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("click", away, true);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);
  const [meaning, example] = TERMS[name];
  return html`<span class="term" ref=${box}>
    <button type="button" ref=${button} class=${`term-word ${chip ? "chip" : ""}`} aria-expanded=${open} aria-controls=${open ? id : null}
      onClick=${() => setOpen(!open)}>${children}<${Icon} name="info" size=${12} /></button>
    ${open && html`<span class="term-note" id=${id} role="note"><span>${meaning}</span> <span class="muted">${example}</span></span>`}
  </span>`;
}

export function Sparkline({ values, width = 136, height = 34 }) {
  if (!values || values.length < 2) return html`<span class="flat small">—</span>`;
  const low = Math.min(...values);
  const span = Math.max(...values) - low || 1;
  const x = (index) => (index / (values.length - 1)) * (width - 6) + 3;
  const y = (value) => height - 4 - ((value - low) / span) * (height - 8);
  const path = values.map((value, index) => `${index ? "L" : "M"}${x(index).toFixed(1)} ${y(value).toFixed(1)}`).join("");
  const last = values[values.length - 1];
  const first = values[0];
  const tone = last > first ? "var(--up)" : last < first ? "var(--down)" : "var(--ink-icon)";
  return html`<svg class="spark-slot" width=${width} height=${height} viewBox=${`0 0 ${width} ${height}`} aria-hidden="true">
    <line x1="2" y1=${y(first)} x2=${width - 4} y2=${y(first)} stroke="var(--spark-baseline)" stroke-width="1"
      stroke-dasharray="2.5 2.5" opacity="0.65" />
    <path class="spark-path" pathLength="260" d=${path} stroke=${tone} />
    <circle class="spark-dot" cx=${x(values.length - 1)} cy=${y(last)} r="2.75"
      fill=${tone} stroke="var(--surface)" stroke-width="1.5" />
  </svg>`;
}

// ---------- how much a page shows before anything is opened ----------

// Keep view and fold preferences in the current exercise, away from the reader's dashboard.
const practiceView = api.history ? new Map() : null;
const kept = (key) => {
  if (practiceView) return practiceView.get(key) || "";
  try { return localStorage.getItem(`qp.${key}`) || ""; } catch { return ""; }
};
const keep = (key, value) => {
  if (practiceView) return practiceView.set(key, value);
  try { localStorage.setItem(`qp.${key}`, value); } catch { /* private mode */ }
};
const VIEWS = [["simple", t("精简"), t("只留结论和要你做的事；细节各收成一行，点开再看")], ["full", t("完整"), t("所有细节都展开")]];
let chosen = 0;  // counts the choices made, so that choosing the same view again folds everything again

/**
 * The view the reader chose: `simple` (the default) folds what is detail to a line each, `full` opens
 * everything. Choosing one starts over what was opened or folded one by one.
 */
export function useView() {
  const [state, setState] = useState(() => [kept("view") || "simple", chosen]);
  useEffect(() => {
    const heard = () => setState([kept("view") || "simple", chosen]);
    window.addEventListener("qp:view", heard);
    return () => window.removeEventListener("qp:view", heard);
  }, []);
  const choose = (view) => {
    if (practiceView) practiceView.clear();
    else try {
      Object.keys(localStorage).filter((key) => key.startsWith("qp.fold.")).forEach((key) => localStorage.removeItem(key));
    } catch { /* private mode */ }
    keep("view", view);
    chosen += 1;
    window.dispatchEvent(new Event("qp:view"));
  };
  return [state[0], choose, state[1]];
}

/** The two views, to choose between. */
export function ViewSwitch() {
  const [view, choose] = useView();
  return html`<div class="segmented view-switch" role="group" aria-label="显示多少细节">
    ${VIEWS.map(([key, label, hint]) => html`<button type="button" key=${key} class=${view === key ? "on" : ""} title=${hint}
      aria-pressed=${view === key} onClick=${() => choose(key)}>${label}</button>`)}
  </div>`;
}

/** Set where the first dashboard password can be asked for on the spot: called instead of going to Settings for it. */
export const AskPassword = createContext(null);
export function PasswordLink({ children }) {
  const ask = useContext(AskPassword);
  return html`<a href="#/settings?group=trading" onClick=${ask && ((event) => { event.preventDefault(); ask(); })}>${children}</a>`;
}

/** Where a card may not fold whatever the view: inside a drawer that was opened to show it. */
export const Unfolded = createContext(false);

/**
 * Whether the part named `key` is open, and the function that opens or folds it (none when it does not
 * fold). Open in the full view and folded in the simple one, until the reader says otherwise for this part.
 */
export function useFold(key) {
  const [view, , stamp] = useView();
  const fixed = useContext(Unfolded) || !key;
  const [own, setOwn] = useState(() => (key ? kept(`fold.${key}`) : ""));
  useEffect(() => setOwn(key ? kept(`fold.${key}`) : ""), [key, stamp]);
  if (fixed) return [true, null];
  const open = own ? own === "open" : view === "full";
  return [open, () => { keep(`fold.${key}`, open ? "shut" : "open"); setOwn(open ? "shut" : "open"); }];
}

/**
 * A card. With `fold` (a name for it, the same on every page it appears on) its head opens and folds
 * it, and folded it says `summary` in place of its subtitle: the one line worth knowing without opening.
 */
export function Card({ title, icon, sub, actions, flush, children, class: extra = "", fold, summary }) {
  const [open, toggle] = useFold(fold);
  const heading = html`<div class="card-title">${icon && html`<${Icon} name=${icon} />`}${title}
      ${toggle && html`<span class="card-fold" aria-hidden="true"><${Icon} name="chevron" size=${14} rotate=${open ? 90 : 0} /></span>`}</div>
    ${open ? sub && html`<div class="card-sub">${sub}</div>` : summary && html`<div class="card-sub card-summary">${summary}</div>`}`;
  return html`<section class=${`card ${flush ? "flush" : ""} ${open ? "" : "folded"} ${extra}`}>
    ${(title || actions) && html`<div class="card-head">
      ${toggle ? html`<button type="button" class="card-toggle" aria-expanded=${open} title=${open ? t("收起") : t("展开细读")} onClick=${toggle}>${heading}</button>`
        : html`<div>${heading}</div>`}
      ${open && actions}
    </div>`}
    ${open && children}
  </section>`;
}

export function Empty({ icon = "info", title, children }) {
  return html`<div class="empty">
    <${Icon} name=${icon} size=${28} width=${1.5} />
    <div class="empty-title">${title}</div>
    ${children && html`<div>${children}</div>`}
  </div>`;
}

/** Keep the last good view visible when a read fails and allow that read to be retried. */
export function ReadError({ error, retry }) {
  return error && html`<div class="banner info" role="alert">
    <span class="grow">${error.message || error}</span>
    <button class="btn small" onClick=${retry}>重试</button>
  </div>`;
}

export function Segmented({ options, value, onChange, name }) {
  return html`<div class="segmented" role="tablist" aria-label=${name}>
    ${options.map(([key, label]) => html`<button type="button" role="tab" aria-selected=${key === value}
      class=${key === value ? "on" : ""} onClick=${() => onChange(key)}>${label}</button>`)}
  </div>`;
}

// What the choice of language is called: in both languages at once, and each language by its own
// name, so that a reader finds it whichever of them the page is in.
export const LANGUAGE = api.readOnly ? t("语言") : "语言 · Language";

/**
 * The language of the dashboard, to choose. It is the server's to keep, not the browser's: what the
 * service writes for the reader is written in it too. The page is loaded again in the language chosen,
 * since every module has already said its words in the old one.
 */
export function LanguageSwitch({ compact = false }) {
  const meta = useMeta();
  const choose = api.chooseLanguage || ((chosen) => chosen !== language && api.put("/settings", { reader: { language: chosen } })
    .then(() => location.reload(), (failure) => toast({ title: failure.message, icon: "alert", tone: "serious" })));
  return html`<${Segmented} options=${compact ? [["zh", meta.languages.zh], ["en", "EN"]] : Object.entries(meta.languages)} value=${language} onChange=${choose} name=${LANGUAGE} />`;
}

/**
 * Several of a list picked from a dropdown: `options` are { id, note? }, `value` the ids picked, in
 * the order they were picked. Nothing picked shows `placeholder`: what happens when the choice is
 * left open. A picked id the list no longer has stays in it, so that it can be seen and taken out.
 */
export function MultiSelect({ options, value, onChange, placeholder, label }) {
  const [open, setOpen] = useState(false);
  const box = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const away = (event) => box.current?.contains(event.target) || setOpen(false);
    const escape = (event) => event.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);
  const listed = new Set(options.map((option) => option.id));
  const rows = [...options, ...value.filter((id) => !listed.has(id)).map((id) => ({ id, note: t("不在清单里") }))];
  const toggle = (id) => onChange(value.includes(id) ? value.filter((picked) => picked !== id) : [...value, id]);
  return html`<div class="multi" ref=${box}>
    <button type="button" class=${`select multi-field ${open ? "open" : ""}`} aria-haspopup="listbox" aria-expanded=${open} aria-label=${label}
      onClick=${() => setOpen(!open)}>
      <span class="multi-picked">${value.length ? value.map((id) => html`<span class="chip" key=${id}>${id}</span>`)
        : html`<span class="muted">${placeholder}</span>`}</span>
      <${Icon} name="chevron" size=${14} rotate=${open ? -90 : 90} /></button>
    ${open && html`<div class="menu" role="listbox" aria-multiselectable="true">
      ${rows.map((option) => html`<label key=${option.id} class="menu-item" role="option" aria-selected=${value.includes(option.id)}>
        <input type="checkbox" checked=${value.includes(option.id)} onChange=${() => toggle(option.id)} />
        <span class="grow">${option.id}</span>${option.note && html`<span class="small muted">${option.note}</span>`}</label>`)}
      ${!rows.length && html`<div class="menu-item muted">清单是空的</div>`}
      ${value.length > 0 && html`<button type="button" class="menu-item multi-clear" onClick=${() => onChange([])}>全部取消（${placeholder}）</button>`}
    </div>`}
  </div>`;
}

export function Switch({ checked, onChange, label, disabled = false }) {
  return html`<label class="switch" title=${label}>
    <input type="checkbox" aria-label=${label} checked=${checked} disabled=${disabled} onChange=${(event) => onChange(event.target.checked)} />
    <span></span>
  </label>`;
}

/**
 * A number field for a form that keeps a number. What is typed stays as typed for as long as it means
 * the number the form has: written back at every key, "134." turns into "134" with the caret at its
 * start and the next digit lands in front, so that 134.79 came out as 79134. Any other number the form
 * comes to have (a slider, a line dragged on the chart, the latest quote) is shown at once.
 * `asTyped`: the form makes another number of the text (whole shares out of an amount), so the text is
 * left alone until the reader leaves the field.
 */
export function NumberInput({ value, asTyped = false, onInput, ...props }) {
  const field = useRef(null);
  const [typing, setTyping] = useState(false);
  const text = field.current?.value;
  const kept = asTyped ? typing : text && Number(text) === value;
  return html`<input type="number" ref=${field} ...${props} value=${kept ? text : value ?? ""}
    onInput=${(event) => { setTyping(true); onInput(event); }} onBlur=${() => setTyping(false)} />`;
}

export function Drawer({ title, onClose, wide = false, children }) {
  const dialog = useDialog(onClose);
  return html`<div class="scrim" onClick=${onClose}></div>
    <aside ref=${dialog} tabindex="-1" aria-modal="true" class=${`drawer${wide ? " wide" : ""}`} role="dialog" aria-label=${typeof title === "string" ? title : t("详情")}>
      <div class="drawer-head">
        <div class="card-title">${title}</div>
        <button class="btn ghost icon" onClick=${onClose} aria-label="关闭"><${Icon} name="x" /></button>
      </div>
      <div class="drawer-body">${children}</div>
    </aside>`;
}

/** Nested review dialogs own their keystrokes. Closing one restores its opener. */
export function useDialog(onClose) {
  const dialog = useRef(null);
  useLayoutEffect(() => {
    const trigger = document.activeElement;
    const box = dialog.current;
    (box.querySelector("[autofocus]") || box).focus({ preventScroll: true });
    return () => { if (trigger?.isConnected) trigger.focus({ preventScroll: true }); };
  }, []);
  // Install the latest close handler before paint, including after an async file read.
  useLayoutEffect(() => {
    const onKey = (event) => {
      if (event.defaultPrevented || event.isComposing || !["Escape", "Tab"].includes(event.key)) return;
      const box = dialog.current;
      if (!box || box.querySelector('[role="dialog"]')) return;
      if (event.key === "Escape") {
        event.preventDefault();  // consume before the parent can see a now-removed child
        return onClose();
      }
      const targets = [...box.querySelectorAll("button, input, textarea, select, summary, a[href], [tabindex]")]
        .filter(node => node.tabIndex >= 0 && !node.disabled && node.getClientRects().length);
      const edge = event.shiftKey ? targets[0] : targets.at(-1);
      if (!targets.includes(document.activeElement) || document.activeElement === edge) {
        event.preventDefault();
        (event.shiftKey ? targets.at(-1) : targets[0])?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return dialog;
}

// Carry the status of the page that opened a confirmation into the dialog itself.
export const Snapshot = createContext(null);

export function SyncNotice() {
  const snapshot = useContext(Snapshot);
  const [, redraw] = useState(0);
  useLayoutEffect(() => {
    const changed = () => redraw((n) => n + 1);
    window.addEventListener("qp:disconnected", changed);
    window.addEventListener("qp:reconnected", changed);
    return () => {
      window.removeEventListener("qp:disconnected", changed);
      window.removeEventListener("qp:reconnected", changed);
    };
  }, []);
  const reason = api.connection?.offline ? t("实时更新已中断")
    : snapshot?.error ? t("刷新失败")
    : snapshot?.at && snapshot.epoch !== api.connection?.epoch ? t("已重连，正在核对数据") : "";
  if (!reason) return null;
  return html`<div class="banner sync-notice" role="alert">
    <div class="grow"><b>${reason}</b><div>数据可能已过时，请核对后再确认。</div>
      ${snapshot?.error && html`<div class="small">${snapshot.error.message}</div>`}
      ${snapshot?.at && html`<div>${t`上次同步 ${syncTime(snapshot.at)}`}</div>`}</div>
    ${snapshot?.error && html`<button type="button" class="btn small" onClick=${snapshot.reload} disabled=${snapshot.loading}>重试</button>`}
  </div>`;
}

export function syncTime(value) {
  const at = new Date(value);
  return value && Number.isFinite(at.getTime()) ? `${dateTime(value)}:${String(at.getSeconds()).padStart(2, "0")}` : "—";
}

/** A dialog over the page. `wide`: for what lays two things side by side; it narrows to the screen. */
export function Modal({ title, onClose, wide = false, children }) {
  const dialog = useDialog(onClose);
  return html`<div class="scrim" onClick=${onClose}></div>
    <div ref=${dialog} tabindex="-1" class=${`modal stack${wide ? " wide" : ""}`} role="dialog" aria-modal="true" aria-label=${title}>
      <div class="row between"><div class="card-title">${title}</div>
        <button class="btn ghost icon" onClick=${onClose} aria-label="关闭"><${Icon} name="x" /></button></div>
      <${SyncNotice} />
      ${children}
    </div>`;
}

// ---------- toasts ----------

let pushToast = () => {};
/** Show a message. `persistent` keeps it until clicked; `href` and `onClick` say what a click does. */
export const toast = (message) => pushToast(typeof message === "string" ? { title: message } : message);

export function Toasts() {
  const [items, setItems] = useState([]);
  useEffect(() => {
    pushToast = (item) => {
      const id = Math.random().toString(36).slice(2);
      setItems((current) => {
        if (item.persistent) return [...current, { ...item, id }];
        const recent = current.filter((entry) => !entry.persistent).slice(-3);
        const keep = current.filter((entry) => entry.persistent || recent.includes(entry));
        return [...keep, { ...item, id }];
      });
      if (!item.persistent) {
        setTimeout(() => setItems((current) => current.filter((entry) => entry.id !== id)), item.sticky ? 15000 : 5000);
      }
    };
  }, []);
  const dismiss = (item) => {
    setItems((current) => current.filter((entry) => entry.id !== item.id));
    if (item.href) location.hash = item.href;
    item.onClick?.();
  };
  return html`<div class="toasts" aria-live="polite">
    ${items.map((item) => html`<div class="toast" key=${item.id} role="button" tabindex="0" onClick=${() => dismiss(item)}
      onKeyDown=${(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); dismiss(item); } }}>
      <span class=${`sev-icon sev-${item.tone || "accent"}`}><${Icon} name=${item.icon || "info"} /></span>
      <div class="grow"><div class="toast-title">${item.title}</div>
        ${item.body && html`<div class="toast-body pre clamp-2">${item.body}</div>`}
        ${item.action && html`<span class="ticket-link">${item.action}<${Icon} name="chevron" size=${12} /></span>`}</div>
    </div>`)}
  </div>`;
}

// ---------- hooks ----------

/** Load data, keep showing the previous result while reloading (no flash), expose `reload`. */
export function useAsync(load, deps) {
  const [state, setState] = useState({ data: null, error: null, loading: true, at: 0 });  // at: when the data arrived
  const ticket = useRef(0);
  const reload = useCallback(() => {
    const current = ++ticket.current;
    // A late response to a request started before reconnect cannot verify the new session.
    const epoch = api.connection?.epoch;
    setState((previous) => ({ ...previous, loading: true }));
    load().then(
      (data) => current === ticket.current && setState({ data, error: null, loading: false, at: Date.now(), epoch }),
      (error) => current === ticket.current && setState((previous) => ({ ...previous, error, loading: false })),
    );
  }, deps);
  useEffect(reload, [reload]);
  return { ...state, reload };
}

/** Redraw every so often, so "3 分钟前" stays true while nothing else on the page changes. */
export function useClock(milliseconds = 30000) {
  const [, tick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => tick((count) => count + 1), milliseconds);
    return () => clearInterval(timer);
  }, [milliseconds]);
}

/** A figure that shows for a moment which way it just moved; the figure itself still says the direction. */
export function Moving({ value, children }) {
  const last = useRef(value);
  const [way, setWay] = useState("");
  useEffect(() => {
    const before = last.current;
    last.current = value;
    if (value == null || before == null || value === before) return undefined;
    setWay(value > before ? "rose" : "fell");
    const timer = setTimeout(() => setWay(""), 900);
    return () => clearTimeout(timer);
  }, [value]);
  return html`<span class=${`moving ${way}`}>${children}</span>`;
}

/** Run `handler` when any of the named live events arrives, at most once per `wait` ms. */
export function useLive(kinds, handler, wait = 1500, accepts = null) {
  const latest = useRef(null);
  latest.current = { handler, accepts };
  useEffect(() => {
    let timer = null;
    const onEvent = (event) => {
      // An unrelated symbol must never claim this window. Unscoped events apply to all.
      if (latest.current.accepts && !latest.current.accepts(event.detail, event.type)) return;
      if (timer) return;
      timer = setTimeout(() => { timer = null; latest.current.handler(event.detail, event.type); }, wait);
    };
    kinds.forEach((kind) => window.addEventListener(`qp:${kind}`, onEvent));
    return () => {
      clearTimeout(timer);
      kinds.forEach((kind) => window.removeEventListener(`qp:${kind}`, onEvent));
    };
  }, [kinds.join(","), wait]);
}

/** Hash router: `#/stock/NVDA?tab=news` -> { path: ["stock", "NVDA"], params: {tab: "news"} }. */
export function useRoute() {
  const parse = () => {
    const [path, search = ""] = location.hash.replace(/^#\/?/, "").split("?");
    return { path: path.split("/").filter(Boolean).map(decodeURIComponent), params: Object.fromEntries(new URLSearchParams(search)) };
  };
  const [route, setRoute] = useState(parse);
  useEffect(() => {
    const onChange = () => { setRoute(parse()); window.scrollTo(0, 0); };
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

/** Follow the pointer with a small tooltip; returns props to spread plus the element to render. */
export function useTip() {
  const [tip, setTip] = useState(null);
  const show = (content) => (event) => setTip({ content, x: event.clientX, y: event.clientY });
  const hide = () => setTip(null);
  const element = tip && html`<div class="tip" style=${`left:${Math.min(tip.x + 14, innerWidth - 300)}px; top:${tip.y + 14}px`}>${tip.content}</div>`;
  return { show, hide, element };
}

/** An unloaded page has no timers, subscriptions or side effects. Import failures
 * stay on the requested page, without reviving a previous page's data or actions. */
export function onDemand(load, name) {
  let component, pending;
  const ready = () => pending ||= load().then((module) => {
    if (typeof module[name] !== "function") throw new Error(name);
    component = module[name];
  }).catch((error) => { pending = null; throw error; });
  function Page(props) {
    const [state, setState] = useState(null);
    useLayoutEffect(() => {
      if (component) return;
      let current = true;
      ready().then(() => current && setState("ready"), () => current && setState("failed"));
      return () => { current = false; };
    }, []);
    if (component) return html`<${component} ...${props} />`;
    const status = html`<div class="empty" role="status">${state === "failed"
      ? html`<button class="btn" onClick=${() => location.reload()}>加载失败，重新载入页面</button>`
      : html`<span class="spinner"></span>`}</div>`;
    return props.onClose ? html`<${Modal} title=${props.symbol} onClose=${props.onClose}>${status}<//>` : status;
  }
  Page.warm = () => ready().catch(() => {});
  return Page;
}

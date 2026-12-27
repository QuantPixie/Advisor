// Run only in guide.html and on the website's copy of it. The app, links, forms and dialogs own
// their actions. The spotlight observes the result instead of advancing a slideshow or dispatching
// clicks for the reader.
import { api } from "./api.js";
import { html, t } from "./i18n.js";
import { render } from "./lib.js";
import { Icon, toast } from "./ui.js";
import { closeExpired, kept, lessons, recheck } from "./guide-lessons.js";
import "./app.js";

const shell = document.getElementById("app");
const layer = document.getElementById("walkthrough");
// The page says where leaving leads: the dashboard, or the website's demo with its download page.
const { home, download } = layer.dataset;
const lesson = api.history.lesson;
const ids = Object.keys(lessons);
const nextId = ids[ids.indexOf(lesson) + 1];
const { steps, result } = lessons[lesson];
let index = 0, pending = false, target = null, ring, tip, frame, running = true, retry = false;
let directory = false, lastResult = "", described;

function lessonLink(key) {
  const url = new URL(location.href);
  url.hash = "";
  url.searchParams.set("lesson", key);
  return url.href;
}

function choose(key) {
  if (key === lesson) return location.reload();
  location.assign(lessonLink(key));
}

function Menu() {
  return html`<button type="button" class="tour-options" onClick=${() => showMenu(true)}
      aria-haspopup="dialog" aria-expanded=${directory}>
    <${Icon} name="target" size=${15} />常用操作<${Icon} name="chevron" rotate=${90} size=${12} />
  </button>`;
}
function Directory() {
  return html`<div class="tour-back" onClick=${(e) => { if (e.target === e.currentTarget) showMenu(false); }}>
    <section class="tour-menu" role="dialog" aria-modal="true" aria-labelledby="tour-index">
      <div class="tour-top"><h2 id="tour-index">常用操作</h2>
        <button type="button" class="btn ghost icon" onClick=${() => showMenu(false)} aria-label="关闭目录">
          <${Icon} name="x" size=${16} /></button></div>
      <p>想练哪个点哪个，每次都从头开始。行情是英伟达的真实历史数据，不连账户、券商和模型。</p>
      ${ids.map((key, i) => html`<button type="button" data-lesson=${key} aria-current=${key === lesson ? "step" : null}
          onClick=${() => choose(key)}>
        <span class="tour-no">${String(i + 1).padStart(2, "0")}</span><b>${lessons[key].name}</b>
        ${key === lesson ? html`<span class="tour-again">重练</span>` : html`<${Icon} name="chevron" size=${15} />`}
      </button>`)}
    </section>
  </div>`;
}

function Summary() {
  return html`<section class="tour-ended" role="status" data-complete=${lastResult ? lesson : null}>
    <div class="tour-summary">
      <b><${Icon} name=${lastResult ? "check" : "info"} size=${16} />${lastResult ? lessons[lesson].name : t("教程已退出，刚才的操作不会保留。")}</b>
      ${lastResult && html`<p>${lastResult}</p>`}
    </div>
    <div class="tour-actions">
      ${lastResult && nextId && html`<button type="button" class="btn primary small" data-next=${nextId}
        onClick=${() => choose(nextId)}>${t`下一项 · ${lessons[nextId].name}`}<${Icon} name="chevron" size=${14} /></button>`}
      <${Menu} />
      <button type="button" class="ticket-link" data-restart onClick=${() => choose(lesson)}>再练一遍</button>
      ${home && html`<a href=${home}>${download ? t("返回演示") : t("返回看板")}</a>`}
      ${download && html`<a href=${download}>免费下载</a>`}
    </div>
  </section>`;
}

function showMenu(on) {
  directory = on;
  if (on) {
    release();
    render(html`<${Directory} />`, layer);
    layer.querySelector(".tour-menu .btn").focus({ preventScroll: true });
  } else if (running) follow();
  else showSummary();
}

function showSummary() {
  render(html`<${Summary} />`, layer);
  layer.querySelector("button").focus({ preventScroll: true });
}
function exit(message = "") {
  if (!message && home) { location.assign(home); return; }
  running = false;
  release();
  changes.disconnect();
  sizes.disconnect();
  document.body.classList.remove("guiding");
  lastResult = message;
  showSummary();
}

function Marker({ step, number }) {
  return html`<div class="tour-ring" aria-hidden="true"></div>
    <aside class="tour-tip" aria-labelledby="tour-title">
      <div class="tour-top">
        <${Menu} />
        <span class="tour-count">${number} / ${steps.length}</span>
        <div class="tour-progress" aria-hidden="true">
          ${steps.map((_, i) => html`<i class=${i < number ? "reached" : ""}></i>`)}
        </div>
        <button type="button" class="btn ghost icon" aria-label="退出教程" title="退出教程" onClick=${() => exit()}>
          <${Icon} name="x" size=${15} />
        </button>
      </div>
      <div id="tour-info" aria-live="polite" aria-atomic="true">
        <h2 id="tour-title">${step.title}</h2><p>${step.hint}</p>
      </div>
    </aside>`;
}

const clamp = (value, low, high) => Math.max(low, Math.min(value, high));

// Spotlight the actual control in its own stacking context. Keep the decision and the ticket
// readable, including on phones where the sheet itself can scroll under the pointer.
function place(reveal = false) {
  if (!running || directory || !target?.isConnected) return;
  const width = document.documentElement.clientWidth, height = window.innerHeight;
  const gap = 21, margin = 12, pad = 5;
  const dialog = target.closest('[role="dialog"]');
  const room = dialog && (width - dialog.offsetWidth) / 2 - gap - margin;
  const beside = room >= 245;
  tip.style.maxWidth = beside ? Math.floor(room) + "px" : "";
  const w = tip.offsetWidth, h = tip.offsetHeight;
  // A narrow screen has no side gutter. Leave room under the scrolling dialog instead
  // of covering the alternative decision or the validity selector with the prompt.
  const ticket = dialog?.matches(".modal");
  if (ticket) dialog.style.setProperty("--tour-space", (beside ? 0 : h + gap + margin) + "px");
  const box = target.getBoundingClientRect();
  const bar = dialog ? 0 : Math.max(0, shell.querySelector(".mobile-bar")?.getBoundingClientRect().bottom || 0);
  if (reveal && (dialog || box.top < bar + 15 || box.bottom > height - 30 || (index === 1 && lesson === 'approve'))) {
    target.scrollIntoView({ block: ticket ? "nearest" : "center", inline: "nearest", behavior: "instant" });
    if (ticket && dialog.scrollTop > 0 && target.getBoundingClientRect().bottom > dialog.getBoundingClientRect().bottom - 12) dialog.scrollTop += 12;
    if (dialog && !ticket && !beside) {
      const bottom = (target.closest(".review-action") || target).getBoundingClientRect().bottom;
      dialog.scrollTop += Math.max(0, bottom + h + gap + margin - height);
    }
  }
  if (!dialog && reveal) {
    const { top, bottom } = target.getBoundingClientRect();
    const needed = h + margin + gap;
    if (top < needed && height - bottom < needed) {
      window.scrollBy({ top: Math.min(top - bar - pad, bottom + needed - height), behavior: "instant" });
    }
  }
  const rect = target.getBoundingClientRect();
  const x = Math.max(pad, rect.left - pad), end = Math.min(width - pad, rect.right + pad);
  const button = target.querySelector(".btn")?.getBoundingClientRect();
  const center = button ? button.left + button.width / 2 : (x + end) / 2;
  const mid = (rect.top + rect.bottom) / 2;
  const fixed = dialog?.getBoundingClientRect();
  const offscreen = fixed && (rect.top < fixed.top || rect.bottom > fixed.bottom);
  ring.hidden = !!offscreen;
  Object.assign(ring.style, { left: x + "px", top: rect.top - pad + "px", width: end - x + "px", height: rect.height + 2 * pad + "px" });
  const keep = target.closest(".review-action")?.querySelector('[data-review="keep"]')?.getBoundingClientRect();
  const bottom = Math.max(rect.bottom, keep?.bottom || 0);
  const right = Math.max(rect.right, keep?.right || 0);
  const fitsBelow = height - bottom >= h + gap + margin - 1;
  const byButton = !beside && !fitsBelow && !ticket && !!dialog && width - right >= w + gap + margin;
  tip.classList.toggle("aside", beside || byButton);
  tip.classList.toggle("detached", !!offscreen);
  if (beside || byButton) {
    const y = clamp(mid - h / 2, margin, height - h - margin);
    Object.assign(tip.style, { left: (beside ? fixed.right : right) + gap + "px", top: y + "px" });
    tip.style.setProperty("--point", clamp(mid - y, 18, h - 18) + "px");
    return;
  }
  const below = ticket || fitsBelow || height - bottom > rect.top;
  const edge = dialog ? margin : Math.min(width - w - margin, Math.max(margin, shell.querySelector(".sheet")?.getBoundingClientRect().left || 0));
  const left = clamp(center - w / 2, edge, width - w - margin);
  const y = below ? (ticket || offscreen ? fixed.bottom : bottom) + gap : rect.top - gap - h;
  tip.classList.toggle("above", !below);
  tip.style.setProperty("--point", clamp(center - left, 18, w - 18) + "px");
  Object.assign(tip.style, { left: left + "px", top: clamp(y, margin, height - h - margin) + "px" });
}

function release() {
  if (!target) return;
  target.closest('[role="dialog"]')?.style.removeProperty("--tour-space");
  sizes.unobserve(target);
  sizes.unobserve(tip);
  if (described == null) target.removeAttribute("aria-describedby");
  else target.setAttribute("aria-describedby", described);
  target.removeAttribute("data-guided");
  shell.querySelector("[data-tour-scope]")?.removeAttribute("data-tour-scope");
  target = null;
}

function find(step) {
  return [...shell.querySelectorAll(step.target)].find((el) => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && box.right > 0 && box.left < window.innerWidth && !el.disabled;
  });
}

function follow() {
  if (!running || directory) return;
  if (pending && api.history.decision === "keep" && shell.querySelector(".long-done")) return exit(kept);
  if (retry === closeExpired && !shell.querySelector(".modal") && find(steps[index - 1])) {
    index--;
    pending = false;
  }
  const current = steps[index];
  if (pending && !current.signal && (!current.done || current.done())) {
    if (!steps[index + 1]) return exit(result);
    if (find(steps[index + 1])) {
      index++;
      pending = false;
    }
  }
  const step = steps[index];
  let next = find(step);
  retry = step.batch && find(closeExpired) ? closeExpired : !next && step.expires && find(recheck) ? recheck : null;
  if (retry) next = find(retry);
  if (!next || next === target) {
    if (next) {
      const box = next.getBoundingClientRect();
      place(!next.closest('[role="dialog"]') && (box.top < 0 || box.bottom > innerHeight));
    }
    return;
  }
  release();
  target = next;
  render(html`<${Marker} step=${retry || step} number=${index + 1} />`, layer);
  tip = layer.querySelector(".tour-tip");
  ring = layer.querySelector(".tour-ring");
  described = target.getAttribute("aria-describedby");
  target.setAttribute("aria-describedby", "tour-info");
  target.dataset.guided = String(index + 1);
  if (step.scope) target.closest(step.scope).dataset.tourScope = "";
  sizes.observe(target);
  sizes.observe(tip);
  if (!target.matches("input,select") && !target.closest("form")?.contains(document.activeElement)) target.focus({ preventScroll: true });
  place(true);
}

function schedule() {
  if (frame || !running || directory) return;
  frame = requestAnimationFrame(() => { frame = 0; follow(); });
}
const sizes = new ResizeObserver(() => place(true));
const changes = new MutationObserver(schedule);
changes.observe(shell, { childList: true, subtree: true, attributes: true,
  attributeFilter: ["open", "disabled", "aria-pressed", "aria-expanded", "data-batch-done"] });
document.body.classList.add("guiding");
window.addEventListener("resize", () => { schedule(); place(true); });
window.addEventListener("scroll", schedule, true);
shell.addEventListener("animationend", schedule, true);
for (const name of ["qp:guide-checked", "qp:guide-analysis"]) {
  window.addEventListener(name, () => {
    if (running && pending && steps[index].signal === name) exit(result);
  });
}

// Only the archived market data and recorded exercise results are accessible once a lesson ends.
const browse = [
  ".watchlist-row", ".back-link", ".chart-card .tv-history", ".tv-stage", ".stock-tabs [role=tab]:first-child",
  ".stock-tabs [role=tab]:nth-child(3)", ".stock-page .feed-item", ".stock-page .card-sub a:not([href])",
  ".drawer-head", ".scrim", ".drawer a", ".closes", '.sidebar a[href="#/"]', ".mobile-menu-btn",
  ".mobile-backdrop", ".long-head .btn", ".long-foot .btn", ".review-panel .ticket-basis", ".long-ready > summary",
  "[data-open-plan]", ".pg-line", ".pg-node", ".long-item-head", ".assistant-head .btn",
].join(",");
function stop(event) {
  event.preventDefault();
  event.stopImmediatePropagation();
}
function scope() {
  return steps[index].scope ? target?.closest(steps[index].scope) : target;
}
function interact(event) {
  if (layer.contains(event.target)) return;
  if (directory) return stop(event);
  if (!running) {
    if (event.target.closest(browse) && !event.target.closest('a[href^="#/settings"]')) return;
    stop(event);
    if (event.type === "click") toast({ title: t("练习已经结束。想接着练，点「常用操作」选一个。") });
    return;
  }
  const step = steps[index];
  if (!scope()?.contains(event.target)) return stop(event);
  if (event.type === "auxclick" || event.target.closest("a") && (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)) return stop(event);
  if (step.input) {
    if (event.type === "input" || event.type === "change") {
      pending = true;
      schedule();
    }
    if (event.target.closest("button") && !target.contains(event.target)) return stop(event);
    return;
  }
  if (event.type === "click" && (target.contains(event.target) || step.alternate && event.target.closest(step.alternate))
      || event.type === "submit" && event.target.contains(target)) {
    if (target.disabled || target.matches(".ask-row button") && !scope().querySelector("input").value.trim()) return stop(event);
    pending = !retry;
    schedule();
  }
}
for (const type of ["click", "auxclick", "pointerdown", "submit", "input", "change"]) window.addEventListener(type, interact, true);
window.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") return stop(event);
  if (event.isComposing) return;
  if (event.key === "Escape" && (directory || running)) {
    stop(event);
    if (directory) showMenu(false);
    else exit();
    return;
  }
  if (!running && !directory) {
    if (layer.contains(event.target)) event.stopImmediatePropagation();
    return;
  }
  if (!directory && !target) return;
  if (lesson === "assistant" && index === 1 && event.key === "Enter" && (event.ctrlKey || event.metaKey)
      && event.target.matches(".ask-row input")) {
    if (!event.target.value.trim()) return stop(event);
    pending = true;
  }
  if (event.key === "Tab") {
    stop(event);
    const area = scope();
    const focusable = directory ? [] : area === target ? [target] : [...area.querySelectorAll("button,input,select,summary")]
      .filter((node) => !node.disabled && node.getClientRects().length);
    focusable.push(...layer.querySelectorAll("button"));
    const at = focusable.indexOf(document.activeElement);
    focusable[(at + (event.shiftKey ? -1 : 1) + focusable.length) % focusable.length].focus({ preventScroll: true });
  }
}, true);
follow();

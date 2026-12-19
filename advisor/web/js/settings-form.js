import { html } from "./i18n.js";
import { Icon, Switch } from "./ui.js";

export function Field({ label, hint, wide, children }) {
  const Tag = ["input", "select", "textarea"].includes(children?.type) ? "label" : "div";
  return html`<${Tag} class=${`field ${wide ? "wide" : ""}`}><span class="label">${label}</span>${children}
    ${hint && html`<span class="hint">${hint}</span>`}<//>`;
}

export function Text({ form, name, label, hint, type = "text", placeholder, wide }) {
  return html`<${Field} label=${label} hint=${hint} wide=${wide}>
    <input class="input" type=${type} value=${form.draft[name] ?? ""} placeholder=${placeholder} onInput=${form.set(name)}
      autocomplete="off" spellcheck=${false} /><//>`;
}

export function Toggle({ form, name, label, hint }) {
  return html`<label class="row" style="gap: 12px"><${Switch} checked=${form.draft[name]} onChange=${form.set(name)} label=${label} />
    <span><span style="font-weight:550">${label}</span>${hint && html`<span class="hint small muted"> · ${hint}</span>`}</span></label>`;
}

export function Outcome({ result }) {
  if (!result) return null;
  return html`<span class=${`row small ${result.ok ? "up" : "down"}`} style="gap:6px">
    <${Icon} name=${result.ok ? "check" : "alert"} size=${14} />${result.text}</span>`;
}

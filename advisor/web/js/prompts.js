// Prompts: what each kind of model work is told before it is shown any material, and the drawer in
// which the reader reads one and rewords it. The server decides which wording is in force
// (prompts.py); this shows it, and how it differs from the wording that ships.

import { api } from "./api.js";
import { html, language, t } from "./i18n.js";
import { useCallback, useEffect, useRef, useState } from "./lib.js";
import { Drawer, Icon, toast } from "./ui.js";

/** What a prompt's state is called on the button that opens it. */
export const PROMPT_STATE = { builtin: t("查看"), added: t("已补充"), rewritten: t("已改写"), outdated: t("有更新") };

const STANDING = {
  builtin: t("现在用的是内置版本。"),
  added: t("现在用的是内置版本加上你的补充；内置版本以后更新，你的补充会接着用在新版上。"),
  rewritten: t("现在用的是你改写的版本。"),
  outdated: t("现在用的是你改写的版本；内置版本在那之后更新过。"),
};
const CONTEXT = 36;  // characters of unchanged text kept on each side of a change

/** A text as the pieces a reader would call one statement: sentences with the marks that end them, and line breaks.
 *  The marks of an English sentence end it only before a space: “item 5.02” is one piece. */
const pieces = (text) => (text.match(/\n|[^\n]*?(?:[。；！？]+|[.;!?]+["”’)\]]*[^\S\n]+|(?=\n)|$)/g) || []).filter(Boolean);

/** What turns `before` into `after`, statement by statement: `[kind, text]`, kind "same", "gone" or "new". */
export function changes(before, after) {
  if (before === after) return [["same", before]];
  const old = pieces(before), now = pieces(after);
  // A shared prompt may contain thousands of one-character lines. Bound comparison memory
  // and show both full texts when a statement-level alignment would exceed that budget.
  if (old.length * now.length > 2000000) return [["gone", before], ["new", after]];
  // The original walk always keeps equal leading statements before considering an edit.
  let shared = 0;
  while (shared < old.length && shared < now.length && old[shared] === now[shared]) shared++;
  const runs = shared ? [["same", old.splice(0, shared).join("")]] : [];
  if (shared) now.splice(0, shared);
  // kept[i][j]: how many statements old[i:] and now[j:] can keep in common, in order.
  const kept = Array.from({ length: old.length + 1 }, () => new Uint16Array(now.length + 1));
  for (let i = old.length - 1; i >= 0; i--) {
    for (let j = now.length - 1; j >= 0; j--) {
      kept[i][j] = old[i] === now[j] ? kept[i + 1][j + 1] + 1 : Math.max(kept[i + 1][j], kept[i][j + 1]);
    }
  }
  const add = (kind, text) => (runs.at(-1)?.[0] === kind ? (runs.at(-1)[1] += text) : runs.push([kind, text]));
  let i = 0, j = 0;
  while (i < old.length || j < now.length) {
    if (i < old.length && j < now.length && old[i] === now[j]) { add("same", old[i]); i++; j++; }
    else if (i < old.length && (j === now.length || kept[i + 1][j] >= kept[i][j + 1])) add("gone", old[i++]);
    else add("new", now[j++]);
  }
  return runs;
}

/** Unchanged text between two changes, cut down to what is needed to find one's place. */
function between(text, first, last) {
  if (text.length <= CONTEXT * 2 + 12) return text;
  return `${first ? "" : text.slice(0, CONTEXT)} …… ${last ? "" : text.slice(-CONTEXT)}`;
}

/** What changed from one wording to another: removals struck through, additions marked. */
export function Changes({ before, after }) {
  const runs = changes(before, after);
  if (runs.every(([kind]) => kind === "same")) return html`<div class="small muted">两者完全一样。</div>`;
  return html`<div class="diff" lang="en">${runs.map(([kind, text], index) => (kind === "same"
    ? between(text, index === 0, index === runs.length - 1)
    : kind === "gone" ? html`<del key=${index}>${text}</del>` : html`<ins key=${index}>${text}</ins>`))}</div>`;
}

/** Read one prompt and reword it. `onSaved` is told once the server has taken the new wording. */
export function PromptDrawer({ prompt, limit, onClose, onSaved }) {
  const [draft, setDraft] = useState(prompt.text);
  const [saving, setSaving] = useState(false);
  useEffect(() => setDraft(prompt.text), [prompt.name]);  // not on every reload: an edit in progress stays
  const mine = draft.replace(/\r\n/g, "\n").trim();
  const dirty = mine !== prompt.text;
  const unsaved = useRef(dirty);
  unsaved.current = dirty;  // read when the drawer is asked to close, however long ago that was wired up
  const close = useCallback(() => (!unsaved.current || confirm(t("改动还没有保存，确定关闭吗？"))) && onClose(), [onClose]);
  const save = async () => {
    setSaving(true);
    try {
      const saved = await api.put(`/prompts/${prompt.name}`, { text: mine });
      setDraft(saved.text);
      toast({ title: saved.state === "builtin" ? t("已恢复内置版本") : t("已保存，从下一次调用起生效"), icon: "check", tone: "good" });
      onSaved();
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      setSaving(false);
    }
  };
  return html`<${Drawer} title=${t`提示词：${prompt.title}`} onClose=${close} wide>
    <div class="stack tight">
      <div style="line-height: 1.7">${prompt.about}。</div>
      <div class="small muted">${prompt.tasks.length ? t`发给：${prompt.tasks.join(t("、"))}。` : prompt.role_tasks?.length ? t`拼在这些任务的提示词前面：${prompt.role_tasks.join(t("、"))}。` : t("发给研判时被请教的顾问模型。")}${prompt.before_title ? t`前面还会先加上“${prompt.before_title}”。` : ""}模型每次开工前先读到它，然后才看到材料。${STANDING[prompt.state]}</div>
      ${language === "zh" && !api.readOnly && html`<div class="small muted">${t("提示词是用英文写的，模型读到的就是这段原文。你加的内容可以用中文写。")}</div>`}
    </div>
    ${prompt.state === "outdated" && html`<div class="banner info" style="margin: 0; align-items: flex-start"><${Icon} name="info" /><div class="grow stack tight">
      <div>内置版本在你改写之后更新过，下面是它改了什么。要不要并进你的版本由你决定；保存一次，这条提醒就会消失。</div>
      <${Changes} before=${prompt.was} after=${prompt.built_in} />
    </div></div>`}
    ${prompt.caution && html`<div class="note"><${Icon} name="alert" /><div>${prompt.caution}</div></div>`}
    <div class="stack tight">
      <textarea class="input prompt-text" lang="en" spellcheck=${false} aria-label=${t`${prompt.title}的提示词`} value=${draft}
        onInput=${(event) => setDraft(event.target.value)}></textarea>
      <div class="row between wrap small muted">
        <span class=${mine.length > limit ? "down" : ""}>${mine.length.toLocaleString("en-US")} / ${limit.toLocaleString("en-US")} 个字符</span>
        <span>改动从下一次调用起生效，已经写好的研判不受影响</span>
      </div>
    </div>
    <div class="small muted" style="line-height: 1.7">直接在上面改。只在内置原文的前面或后面加内容，它会一直跟着内置版本走：内置版本以后更新，
      你加的内容接着用在新版上。改动了原文本身，就按你写的原样使用，内置版本更新时这里会提醒你。</div>
    <div class="row wrap">
      <button class="btn" disabled=${saving || mine === prompt.built_in} onClick=${() => setDraft(prompt.built_in)}>换回内置原文</button>
      <span class="grow"></span>
      <button class="btn" disabled=${saving || !dirty} onClick=${() => setDraft(prompt.text)}>撤销改动</button>
      <button class="btn primary" disabled=${saving || !dirty || mine.length > limit} onClick=${save}>
        ${saving && html`<span class="spinner"></span>`}保存</button>
    </div>
    ${mine !== prompt.built_in && html`<details class="ticket-basis"><summary>和内置版本的差别（划掉的是内置原文，底色标出的是你的写法）</summary>
      <div style="margin-top: 10px"><${Changes} before=${prompt.built_in} after=${mine} /></div></details>`}
    ${prompt.appendix && html`<details class="ticket-basis"><summary>除了上面这段，系统还会接上固定的说明：怎么咨询顾问、答案分几步写、用什么语言写</summary>
      <div class="pre" lang="en" style="margin-top: 10px; line-height: 1.7">${prompt.appendix}</div></details>`}
  <//>`;
}

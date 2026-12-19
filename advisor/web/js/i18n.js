// The reader's language. The pages are written in Chinese and stay so: this module puts their words
// into the language the reader chose on the way to the screen, by looking each text up, by the Chinese
// itself, in that language's table (`/static/i18n/<language>.json`). While Chinese is chosen nothing is
// looked up and a template reaches htm exactly as it was written. A text the table does not have is
// shown in Chinese, never left out.
//
// Text gets here in two ways:
// - a module takes its `html` from here and not from lib.js: what its templates say between their
//   tags and in their quoted attributes is then found here, so its markup is written as before and
//   needs nothing done to it;
// - a string made in script wears `t`: t("概览"), or as a tag where values go into it: t`${count} 件`.
//
// So the pages are put into the reader's language a module at a time. One that still takes `html`
// from lib.js is shown as it is written, apart from what it hands to `t` itself: a page nobody has
// gone through does not come out half translated, by the words it happens to share with one
// somebody has.
//
// A text with values in it is one entry of the table, each value a numbered slot in the order the
// Chinese has them: "已连续失败 {0} 次" -> "{0} {0|failure|failures} in a row". Another language may put
// its slots in another order, and `{0|one|many}` writes a word by the number in slot 0: the first
// when it is 1, the second otherwise. Blanks at either end of a text are not part of its entry, and
// a run of them inside it counts as one space.
//
// One Chinese word may be two words elsewhere ("持仓": the positions of an account, the position in
// one stock). Where the table needs to tell them apart the script says which is meant,
// t("持仓", "one stock"), and that one is the entry "持仓 «one stock»".
//
// `tests/pagetext.py` reads the pages the same way, so that a test can say which texts a page has
// and hold the table to them: change how a text is found or keyed here, and change it there.

import { html as markup } from "../vendor/preact-htm.module.js";

const SOURCE = "zh";  // the language the pages are written in: it has no table
const HOLE = "\ufffc";  // stands for a value while the static text of a template is read
// Chinese as a reader meets it: the characters, and the punctuation only Chinese text is set with.
const CHINESE = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/;

/** Read the reader's language and the page build before rendering anything. */
async function readSession() {
  try {
    return await (await fetch("/api/session", { credentials: "same-origin" })).json();
  } catch {
    return null;  // nobody answered: the page as it is written
  }
}

async function wordsOf(name) {
  try {
    const response = await fetch(`/static/i18n/${name}.json`);
    // Its own words and nothing else: a plain object would also answer to "constructor".
    return response.ok ? Object.assign(Object.create(null), await response.json()) : null;
  } catch {
    return null;
  }
}

// Every module that has words imports this one, so all of them wait here, once, for the table.
export const initialSession = await readSession();
export const initialBuild = initialSession?.build;
const asked = initialSession?.language || SOURCE;
const table = asked === SOURCE ? null : await wordsOf(asked);

/** The language the page is in: the one chosen, or Chinese where its table could not be had. */
export const language = table ? asked : SOURCE;
document.documentElement.lang = language === SOURCE ? "zh-CN" : language;

/**
 * A text as the table has it (blanks trimmed and run together, each value a numbered slot, then which
 * of its meanings where one was named), and its words there.
 */
function entry(text, meaning) {
  const [, lead, body, trail] = /^([ \t\r\n]*)([^]*?)([ \t\r\n]*)$/.exec(text);
  let slot = 0;
  const key = body.replace(/[ \t\r\n]+/g, " ").replace(/\ufffc/g, () => `{${slot++}}`);
  return { lead, trail, words: table[meaning ? `${key} «${meaning}»` : key] };
}

/** The table's words in pieces, a value wherever a slot was. */
function filled(words, values) {
  // The text before the first slot; then, slot by slot: its number, the two words of a count, the text after it.
  const pieces = words.split(/\{(\d+)(?:\|([^{}|]*)\|([^{}|]*))?\}/);
  const parts = [pieces[0]];
  for (let index = 1; index < pieces.length; index += 4) {
    const value = values[Number(pieces[index])];
    const counted = pieces[index + 1] !== undefined;
    parts.push(counted ? pieces[index + (Number(value) === 1 ? 1 : 2)] : value, pieces[index + 3]);
  }
  return parts;
}

/**
 * A string in the reader's language: `t("概览")`, with which meaning where the word has two
 * (`t("持仓", "one stock")`), or as a tag where values go into it, t`${count} 件`. For a text that
 * holds an element, write markup: `html` finds its words itself.
 */
export function t(source, ...values) {
  const said = typeof source === "string";
  const parts = said ? [source] : source;
  if (table) {
    const { lead, trail, words } = entry(parts.join(HOLE), said ? values[0] : "");
    if (words !== undefined) return lead + filled(words, values).join("") + trail;
  }
  return said ? source : parts.reduce((text, part, index) => `${text}${values[index - 1]}${part}`);
}

/**
 * Where a template's own text is, read the way htm reads it: every run of text between tags and
 * every quoted attribute value, as [start, end, quoted] in `whole` (the static parts, a HOLE for each value).
 */
function texts(whole) {
  const found = [];
  let start = 0, tag = false, quote = "";
  for (let index = 0; index <= whole.length; index += 1) {
    const char = whole[index];
    if (!tag) {
      if (char === "<" || index === whole.length) {
        found.push([start, index, false]);
        tag = true;
      }
    } else if (quote) {
      if (char === quote) {
        found.push([start, index, true]);
        quote = "";
      }
    } else if (char === '"' || char === "'") {
      quote = char;
      start = index + 1;
    } else if (char === ">") {
      tag = false;
      start = index + 1;
    }
  }
  return found;
}

/**
 * A template with its text in the reader's language: static parts in which each text the table has
 * is a value, and where each value comes from (the number of one of the template's own, or a text
 * to fill in). None when the table has nothing of it.
 */
function reworded(statics) {
  const whole = statics.join(HOLE);
  const sources = [];
  let rebuilt = "", done = 0, passed = 0;  // passed: how many of the template's own values have gone by
  const copy = (text) => {
    for (const char of text) if (char === HOLE) sources.push(passed++);
    rebuilt += text;
  };
  for (const [start, end, quoted] of texts(whole)) {
    const text = whole.slice(start, end);
    if (!CHINESE.test(text)) continue;
    const { lead, trail, words } = entry(text);
    if (words === undefined) continue;
    copy(whole.slice(done, start));
    const count = text.split(HOLE).length - 1;
    sources.push({ words, first: passed, count, quoted });
    passed += count;
    rebuilt += `${lead}${HOLE}${trail}`;
    done = end;
  }
  if (!done) return null;
  copy(whole.slice(done));
  return { statics: rebuilt.split(HOLE), sources };
}

/** One text of a template, filled in: a string, or its parts in a row where one of them is an element. */
function shown({ words, first, count, quoted }, values) {
  const parts = filled(words, values.slice(first, first + count)).filter((part) => part !== "");
  if (!quoted && parts.some((part) => typeof part === "object" && part !== null)) return parts;
  return parts.map((part) => (part == null || typeof part === "boolean" ? "" : part)).join("");  // as a child would show
}

const templates = new WeakMap();  // a template's static parts -> how it reads in the reader's language

/** htm's `html`, the template's text put into the reader's language first. */
export function html(statics, ...values) {
  if (!table) return markup(statics, ...values);
  let made = templates.get(statics);
  if (made === undefined) templates.set(statics, (made = reworded(statics)));
  if (!made) return markup(statics, ...values);
  return markup(made.statics, ...made.sources.map((source) => (typeof source === "number" ? values[source] : shown(source, values))));
}

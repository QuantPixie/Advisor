// Small pieces shared by the pages.
export const repo = "https://github.com/QuantPixie/Advisor";
// Links to a rule or a file in the source name this tag, so a later edit cannot move the line.
export const release = "desktop-v1.1.0";
export const version = release.replace("desktop-v", "");
export const published = () => process.env.DESKTOP_PREVIEW === release;

export const escapeText = (text) =>
  text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
// Chinese may break between any two characters. "|" marks where a heading or a table cell may.
export const phrases = (text) =>
  text.includes("|") ? text.split("|").map((part) => `<span class="keep">${part}</span>`).join("") : text;
export const guide = (t, name) => `${repo}/blob/main/docs/${t("", "zh/")}${name}.md`;
export const outside = (icon, href, text) =>
  `<a class="more" href="${href}" target="_blank" rel="noopener noreferrer">${text}${icon("arrow-up-right")}</a>`;
export const head = (title, text, id = "") =>
  `<header class="head"${id && ` id="${id}"`}><h2>${phrases(title)}</h2><p>${text}</p></header>`;

// Shared by every page. The scripts of single pages load after this one and use the names below.
const $ = (selector) => document.querySelector(selector);
const all = (selector) => [...document.querySelectorAll(selector)];
const root = document.documentElement;
const body = document.body;
const reduced = matchMedia("(prefers-reduced-motion: reduce)");

const theme = $(".theme");
const reflectTheme = () => {
  const light = root.dataset.theme === "light";
  theme.setAttribute("aria-pressed", String(light));
  $('meta[name="theme-color"]').content = light ? "#ffffff" : "#000000";
};
theme.onclick = () => {
  root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
  reflectTheme();
  try {
    localStorage.setItem("qp.site.theme", root.dataset.theme);
  } catch {
    /* optional */
  }
};
reflectTheme();

const menu = $(".menu");
function showMenu(open) {
  menu.setAttribute("aria-expanded", String(open));
  body.classList.toggle("expanded", open);
  $("main").inert = $("body > footer").inert = open;
  if (open) $("#nav a").focus();
}
menu.onclick = () => showMenu(menu.getAttribute("aria-expanded") !== "true");
$(".mast").addEventListener("click", (event) => {
  if (event.target.closest("a")) showMenu(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && body.classList.contains("expanded")) {
    showMenu(false);
    menu.focus();
  }
});
matchMedia("(max-width: 1060px)").addEventListener("change", () => showMenu(false));

// The language link keeps the reader's place, and a link to a folded answer opens it.
const language = $(".language");
function followHash() {
  language.hash = location.hash;
  const target = location.hash.length > 1 && document.getElementById(location.hash.slice(1));
  if (target?.tagName !== "DETAILS") return;
  target.open = true;
  target.scrollIntoView();
}
addEventListener("hashchange", followHash);
followHash();

const reflectScroll = () => body.classList.toggle("scrolled", scrollY > 24);
addEventListener("scroll", reflectScroll, { passive: true });
reflectScroll();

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
  $("main").inert = $("footer").inert = open;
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
matchMedia("(max-width:940px)").addEventListener("change", () => showMenu(false));
const language = $(".language");
const mirrorHash = () => (language.hash = location.hash);
addEventListener("hashchange", mirrorHash);
mirrorHash();

// One scheduled read per scroll serves the header and the word reveal.
const words = all(".statement h2 span");
let frame;
function scrollState() {
  frame = null;
  body.classList.toggle("scrolled", scrollY > 36);
  if (!words.length) return;
  const top = words[0].parentNode.getBoundingClientRect().top;
  const count = reduced.matches ? words.length : (1.9 - (top / innerHeight) * 2.6) * words.length;
  words.forEach((word, i) => (word.style.opacity = i < count ? 1 : 0.32));
}
scrollState();
addEventListener("scroll", () => (frame ??= requestAnimationFrame(scrollState)), { passive: true });
reduced.addEventListener("change", scrollState);
if (!reduced.matches) {
  const observer = new IntersectionObserver(
    (entries) => {
      for (const { isIntersecting, target } of entries)
        if (isIntersecting) {
          target.classList.remove("staged");
          observer.unobserve(target);
        }
    },
    { rootMargin: "0px 0px 40px" },
  );
  for (const element of all(".reveal")) {
    if (element.getBoundingClientRect().top < innerHeight) continue;
    element.classList.add("staged");
    observer.observe(element);
  }
}

// Buttons choose a panel. Left and right arrows move along the same row.
function switcher(tabs, items) {
  const select = (n) =>
    tabs.forEach((tab, i) => {
      tab.setAttribute("aria-pressed", String(i === n));
      items[i].hidden = i !== n;
    });
  tabs.forEach((tab, i) => {
    tab.onclick = () => select(i);
    tab.onkeydown = ({ key }) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[key];
      if (!step) return;
      const n = (i + step + tabs.length) % tabs.length;
      select(n);
      tabs[n].focus();
    };
  });
  return select;
}
const selectStock = switcher(all("[data-case]"), all(".case"));
// Each example ends with two outcomes of its next check. They need this script, so it reveals them.
for (const branch of all(".branch")) {
  switcher([...branch.querySelectorAll("button")], [...branch.querySelectorAll("[data-result]")]);
  branch.hidden = false;
}
all("[data-stock]").forEach((pin) => (pin.onclick = () => selectStock(Number(pin.dataset.stock))));
switcher(all("[data-view]"), all(".gallery figure"));

const dialog = $("dialog");
if (dialog) {
  all("[data-zoom]").forEach(
    (shot) =>
      (shot.onclick = () => {
        // Each view has a drawing for either theme. Enlarge the one on show.
        const source = [...shot.querySelectorAll("img")].find((img) => img.offsetParent);
        const image = source.cloneNode();
        image.src = source.currentSrc || source.src;
        dialog.querySelector("div").replaceChildren(image);
        dialog.showModal();
        image.parentNode.scrollTo(0, 0);
      }),
  );
  dialog.querySelector("button").onclick = () => dialog.close();
  // An onclick handler returning false cancels links inside the dialog.
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}

// The hero moves only while the reader allows it. The stylesheet animates under .moving.
const motion = $(".motion");
if (motion) {
  let paused = reduced.matches;
  let visible = false;
  const update = () => {
    body.classList.toggle("moving", !paused && visible && !document.hidden);
    motion.toggleAttribute("data-paused", paused);
    motion.setAttribute("aria-label", paused ? motion.dataset.on : motion.dataset.off);
  };
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    update();
  }).observe($(".scene"));
  document.addEventListener("visibilitychange", update);
  motion.onclick = () => {
    paused = !paused;
    update();
  };
  reduced.addEventListener("change", () => {
    paused = reduced.matches;
    update();
  });
  update();
}

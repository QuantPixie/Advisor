// Browser-local values shared by the sidebar, Settings and the chart.

import { useEffect, useState } from "./lib.js";

const root = document.documentElement;
const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
const appearance = () => ({
  theme: root.dataset.theme || "",
  palette: root.dataset.palette || "",
  system: systemTheme.matches ? "dark" : "light",
});

function announce() {
  window.dispatchEvent(new Event("qp:theme"));
}

function apply(key, value) {
  if (value) root.dataset[key] = value;
  else delete root.dataset[key];
}

systemTheme.addEventListener("change", () => {
  root.dataset.systemTheme = appearance().system;
  announce();
});

window.addEventListener("storage", (event) => {
  if (event.storageArea !== window.localStorage) return;
  for (const key of ["theme", "palette"]) {
    if (event.key === null || event.key === `qp.${key}`) apply(key, event.newValue);
  }
  if (event.key === null || event.key === "qp.theme" || event.key === "qp.palette") announce();
});

export function useAppearance() {
  const [current, setCurrent] = useState(appearance);
  useEffect(() => {
    const update = () => setCurrent(appearance());
    window.addEventListener("qp:theme", update);
    return () => window.removeEventListener("qp:theme", update);
  }, []);
  const choose = (key, value) => {
    try {
      // Empty means System. Only a missing theme may inherit the public site's preference.
      if (value || key === "theme") localStorage.setItem(`qp.${key}`, value);
      else localStorage.removeItem(`qp.${key}`);
    } catch { /* private mode: apply in this tab */ }
    apply(key, value);
    announce();
  };
  return [current, choose];
}

// Runs before the first paint. The stylesheet collapses the interactive parts only under .js, so a
// reader without scripts gets every step and every outcome in full.
const viewer = document.currentScript.hasAttribute("data-viewer");
if (!viewer) document.documentElement.classList.add("js");
try {
  // The viewer inherits the site theme until the reader picks a theme, including System ("").
  const choice = viewer ? localStorage.getItem("qp.theme") : null;
  const theme = choice ?? localStorage.getItem("qp.site.theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  /* Continue with the default palette when storage is disabled. */
}

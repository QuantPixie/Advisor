try {
  // The viewer inherits the site theme until the reader picks a theme, including System ("").
  const choice = document.currentScript.hasAttribute("data-viewer") ? localStorage.getItem("qp.theme") : null;
  const theme = choice ?? localStorage.getItem("qp.site.theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  /* Continue with the default palette when storage is disabled. */
}

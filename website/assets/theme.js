try {
  // The public viewer loads its own explicit choice after this site preference.
  const theme = localStorage.getItem("qp.site.theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  /* Continue with the default palette when storage is disabled. */
}

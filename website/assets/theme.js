try {
  if (localStorage.getItem("qp.site.theme") === "light") document.documentElement.dataset.theme = "light";
} catch {
  /* Continue with the default palette when storage is disabled. */
}

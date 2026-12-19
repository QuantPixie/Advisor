// Static tables stay complete without JavaScript. Filters affect only the visible rows and columns.
const compareFeatures = new URL(location.href);
const comparisonLanguage = document.querySelector(".language");
for (const block of document.querySelectorAll(".coverage")) {
  const picker = block.querySelector("select");
  const table = block.querySelector("table");
  const view = block.querySelector(".coverage-view");
  const out = block.querySelector("output");
  const zh = document.documentElement.lang.startsWith("zh");
  const accounts = block.id === "accounts";
  const tip = block.querySelector(".coverage-tip");

  function update() {
    const column = picker.selectedIndex;
    tip.textContent = picker.selectedOptions[0].dataset.tip;
    tip.hidden = !tip.textContent;
    let count = 0;
    for (const row of table.rows) {
      const header = row.parentElement === table.tHead;
      row.hidden = column !== 0 && row.cells[column].hasAttribute("data-absent");
      for (const cell of row.cells) {
        cell.hidden = column !== 0 && cell.cellIndex !== 0 && cell.cellIndex !== column;
      }
      if (!header && !row.hidden) count++;
    }
    table.classList.toggle("filtered", column !== 0);
    view.scrollTo(0, 0);
    const name = zh ? (accounts ? " 家券商" : " 个来源") : accounts ? " broker" : " source";
    out.textContent = count + name + (!zh && count !== 1 ? "s" : "");
  }

  const chosen = compareFeatures.searchParams.get(block.id);
  picker.value = [...picker.options].some((option) => option.value === chosen) ? chosen : picker.dataset.initial;
  function setFilter(url) {
    if (picker.value === picker.dataset.initial) url.searchParams.delete(block.id);
    else url.searchParams.set(block.id, picker.value);
    return url.href;
  }
  picker.addEventListener("change", () => {
    update();
    comparisonLanguage.href = setFilter(new URL(comparisonLanguage.href));
    history.replaceState(history.state, "", setFilter(new URL(location.href)));
  });
  comparisonLanguage.href = setFilter(new URL(comparisonLanguage.href));
  update();
  block.querySelector(".coverage-tools").hidden = false;
}

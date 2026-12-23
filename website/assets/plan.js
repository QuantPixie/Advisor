// The example plan, after site.js. On a wide screen one outcome's details stand beside the list.
// On a phone each outcome folds. The order preview stops before anything could be sent.
const cases = all(".case"), sideBySide = matchMedia("(min-width: 861px)");
function reflectCases() {
  for (const item of cases)
    item.querySelector(".pick").setAttribute("aria-expanded", String(item.hasAttribute(sideBySide.matches ? "data-on" : "data-open")));
}
for (const item of cases) {
  item.querySelector(".pick").onclick = () => {
    if (sideBySide.matches) cases.forEach((other) => other.toggleAttribute("data-on", other === item));
    else item.toggleAttribute("data-open");
    reflectCases();
  };
}
sideBySide.addEventListener("change", reflectCases);
reflectCases();

for (const ticket of all(".ticket")) {
  const steps = [...ticket.querySelectorAll(".acts")];
  const show = (n) => {
    ticket.dataset.step = n;
    steps.forEach((step, i) => (step.hidden = i !== n));
  };
  steps.forEach((step, i) => {
    step.querySelector("[data-next]")?.addEventListener("click", () => {
      show(i + 1);
      steps[i + 1].querySelector("button").focus({ preventScroll: true });
    });
    step.querySelector("[data-again]")?.addEventListener("click", () => {
      show(0);
      steps[0].querySelector("button").focus({ preventScroll: true });
    });
  });
}

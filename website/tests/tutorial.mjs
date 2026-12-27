import assert from "node:assert/strict";

const lessons = ["approve", "edit", "batch", "size", "decide", "alerts", "direct", "assistant", "research", "event"];
// What an exercise asks to be typed or chosen, in order. Every other step is a click on what it highlights.
const answers = { edit: ["134.79"], batch: ["4"], size: ["134.81"], event: [{ index: 1 }, "agreed", "extended", "134.81"] };

/** Every exercise, from the demo's own link, as somebody without an installation goes through them. */
export async function checkTutorial({ page, base, home, lang, fit, snap, label }) {
  const at = (selector) => page.locator(selector), url = base + home + "demo/guide/", sent = [];
  await page.goto(base + home + "demo/");
  await at(".public-tutorial").waitFor();
  const kept = () => page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }]));
  const stored = await kept();
  // From the first request for the page on. The demo it is left from may still be reading its feeds.
  const record = (request) => {
    const to = new URL(request.url());
    if (!request.frame().url().startsWith(url) && !to.href.startsWith(url)) return;
    if (request.method() !== "GET" || to.origin !== base || to.pathname.startsWith("/api/")) sent.push(request.method() + " " + to.href);
  };
  page.on("request", record);
  await at(".public-tutorial").click();
  await page.waitForURL(url);
  for (const [i, id] of lessons.entries()) {
    if (i) {
      await at(`[data-next="${id}"]`).click();
      await page.waitForURL(url + "?lesson=" + id);
    }
    const waiting = [...(answers[id] || [])], done = at(`[data-complete="${id}"]`);
    for (let step = 1; ; step++) {
      const target = at(`[data-guided="${step}"]`);
      await target.or(done).waitFor();
      if (await done.count()) break;
      await fit();
      if (lang === "en") assert.doesNotMatch(await at(".tour-tip").innerText(), /[\u4e00-\u9fff]/, label + " " + id);
      if (step === 4) await snap("tutorial-" + id);
      // Playwright refuses a control that the prompt or another part of the page covers.
      const kind = await target.evaluate((node) => node.tagName);
      if (kind === "SELECT") await target.selectOption(waiting.shift());
      else await target.click();
      if (kind !== "INPUT") continue;
      // Key by key, as a visitor types: setting the value in one go passes over a field that spoils what is typed.
      await target.press("ControlOrMeta+a");
      await target.pressSequentially(waiting.shift());
    }
    assert.deepEqual(waiting, [], label + " " + id);
    await fit();
    // What stays open to use after an exercise is not remembered either.
    const width = at(".dock .hide-narrow");
    if (id === "assistant" && await width.isVisible()) {
      await width.click();
      await at(".dock.wide").waitFor();
    }
    assert.equal(await kept(), stored, label + " " + id + " stores nothing");
  }
  await snap("tutorial-done");
  assert.deepEqual(await at(".tour-actions a").evaluateAll((links) => links.map((link) => link.getAttribute("href"))),
    [home + "demo/", home + "download/"]);
  assert.deepEqual(sent, [], label);
  page.off("request", record);
  // Leaving halfway leads back to the demo.
  await page.goto(url + "?lesson=edit");
  await at('[data-guided="1"]').waitFor();
  await page.keyboard.press("Escape");
  await page.waitForURL(base + home + "demo/");
}

(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const zh = document.documentElement.lang.startsWith("zh");
  const t = (en, cn) => zh ? cn : en;
  const pct = (n, sign = false) => (sign && n > 0 ? "+" : "") + (n / 100).toFixed(2) + "%";
  const date = new Intl.DateTimeFormat(zh ? "zh-CN" : "en-US", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "America/New_York",
  });
  const et = n => date.format(n * 1000);
  const state = {
    closed: t("Market closed", "休市中"),
    open: t("Regular session", "常规交易时段"),
    pending: t("Awaiting order receipt", "等待订单回报"),
    paused: t("Trading paused", "已暂停下单"),
    late: t("Delayed · last verified reading", "更新延迟 · 上次有效快照"),
    offline: t("No verified update", "暂时无法获取快照"),
  };
  const actions = { buy: t("Buy", "买入"), sell: t("Sell", "卖出"), hold: t("Hold", "观望") };
  const reasons = {
    trend: t("Relative strength", "相对强势"),
    balance: t("Rebalance", "调整仓位"),
    risk: t("Reduce risk", "降低风险"),
    wait: t("Wait for a signal", "等待信号"),
    rotate: t("New shortlist", "选股变化"),
  };
  for (const button of document.querySelectorAll("[data-try]")) {
    button.addEventListener("click", () => document.querySelector(".demo dialog").showModal());
  }
  function rows(id, values, empty) {
    const body = byId(id);
    const table = body.closest("table");
    table.hidden = values.length === 0;
    table.nextElementSibling.hidden = !table.hidden;
    table.nextElementSibling.textContent = empty;
    body.replaceChildren(...values.map(cols => {
      const row = document.createElement("tr");
      for (const text of cols) {
        const cell = row.insertCell();
        cell.textContent = text;
        if (/^[A-Z]{1,5}(\.[A-Z])?$/.test(String(text))) cell.className = "ticker";
      }
      return row;
    }));
  }
  function draw(curve) {
    const [first] = curve[0];
    const [end] = curve.at(-1);
    const gains = curve.map(row => row[1]);
    const hi = Math.max(...gains, 1);
    const lo = Math.min(...gains, -1);
    const y = n => 95 - 90 * (n - lo) / (hi - lo);
    document.querySelector(".chart .zero").setAttribute("d", "M0," + y(0) + "H600");
    byId("curve").setAttribute("points", curve.map(([x, n]) =>
      (x-first)*600/Math.max(1, end-first) + "," + y(n)).join(" "));
    byId("chart-label").textContent = gains.every(n => n === 0) ? t("At launch value", "与启用时净值持平") : "";
  }
  let last = null;
  function reflect(failed = false) {
    const mode = !last ? "offline" : failed || Date.now()/1000 - last.asof > 360 ? "late" : last.state;
    byId("status").dataset.state = mode;
    byId("status").textContent = state[mode];
  }
  function display(data) {
    if (data?.v !== 1 || !state[data.state] || (last && data.asof < last.asof)) return reflect(true);
    byId("gain").textContent = pct(data.gain, true);
    byId("cash").textContent = pct(data.cash);
    byId("count").textContent = data.holdings.length;
    const verified = data.state === "paused" ? data.curve.at(-1)[0] : data.asof;
    byId("asof").textContent = "Alpaca Paper · " + t("Last verified ", "最近核对 ") + et(verified) + " ET";
    byId("start").textContent = t("Since ", "启用于 ") +
      new Date(data.start * 1000).toLocaleDateString(zh ? "zh-CN" : "en-US", { timeZone: "America/New_York" }) + " ET";
    draw(data.curve);
    rows("picks", data.picks.map(([s, w], i) => [String(i + 1).padStart(2, "0"), s, pct(w)]),
      t("No targets at this time.", "当前没有目标股票。"));
    rows("holdings", data.holdings.map(([s, n, w, r]) => [s, n, pct(w), pct(r, true)]),
      t("All cash. No positions held.", "当前空仓，资金为现金。"));
    rows("fills", data.fills.map(([time, s, side, n]) => [et(time), s, actions[side], n]),
      t("No paper fills since launch.", "启用以来还没有模拟成交。"));
    rows("decisions", data.decisions.map(([time, act, s, w, reason]) =>
      [et(time), actions[act] + (s ? " " + s : ""), s ? pct(w) : "—", reasons[reason]]),
      t("No trading decisions since launch.", "启用以来还没有交易决策。"));
    last = data;
    reflect();
  }
  let pending = false;
  async function refresh() {
    if (pending || document.hidden) return;
    pending = true;
    try {
      const response = await fetch("/api/demo", {
        credentials: "omit", cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000),
      });
      if (!response.ok) throw new Error();
      display(await response.json());
    } catch { reflect(true); }
    finally { pending = false; }
  }
  document.addEventListener("visibilitychange", refresh);
  setInterval(refresh, 60000);
  refresh();
})();

// One fictional company carries the homepage, the example plan and the screenshots. Share counts
// and losses are worked out here from a few inputs, so two pages can never disagree.
export const company = { symbol: "XMPL", equity: 20000, shares: 24, price: 124, stop: 112 };
// The factory limits in Settings: one stock may hold 20% of the account and lose 5% of it at its stop.
export const limits = { ceiling: 0.2, risk: 0.05 };
// Next-quarter revenue guidance, in billions of dollars. The new range is the one the filing prints.
export const guidance = { before: [4.5, 4.7], after: [4.1, 4.3], kept: [4.5, 4.7] };
const raise = { odds: 30, limit: 130 }, keep = { odds: 45 }, cut = { odds: 25, limit: 118.4, part: 3 };

const { equity, shares, price, stop } = company;
const most = Math.floor((equity * limits.ceiling) / raise.limit);
const sold = shares / cut.part;
export const figures = {
  odds: { raise: raise.odds, keep: keep.odds, cut: cut.odds },
  now: { loss: (price - stop) * shares },
  raise: { limit: raise.limit, most, add: most - shares, cost: (most - shares) * raise.limit, after: most, value: most * raise.limit, loss: (raise.limit - stop) * most },
  cut: { limit: cut.limit, sold, left: shares - sold, proceeds: sold * cut.limit },
};
// The rule example: the block line is read from the code by the website tests.
export const manipulation = { model: 60, rule: 88, block: 70 };
manipulation.blended = Math.round((manipulation.model + manipulation.rule) / 2);
// A whole account of several stocks on the day every stop is hit.
export const worst = { stops: 690, gap: 160, slip: 70 };
worst.total = worst.stops + worst.gap + worst.slip;

export const usd = (n, digits = 2) =>
  "$" + n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const share = (n, digits = 1) => ((n / equity) * 100).toFixed(digits) + "%";

export function outcomes(t) {
  const { odds, raise, cut } = figures;
  const waiting = t("Waiting for you", "待你确认");
  return {
    raise: {
      odds: odds.raise, name: t("Guidance raised", "指引上调"), asks: waiting,
      act: t(`Buy ${raise.add} more shares`, `加买 ${raise.add} 股`), limit: t(`Limit ${usd(raise.limit)}`, `限价 ${usd(raise.limit)}`),
      note: t(
        `${raise.after} shares in all. A fall from ${usd(raise.limit, 0)} to the ${usd(stop, 0)} stop would cost about ${usd(raise.loss, 0)}, or ${share(raise.loss)} of the account.`,
        `买入后共 ${raise.after} 股。若从 ${usd(raise.limit, 0)} 跌到止损价 ${usd(stop, 0)}，约亏 ${usd(raise.loss, 0)}，占账户 ${share(raise.loss)}。`,
      ),
    },
    keep: {
      odds: odds.keep, name: t("Guidance unchanged", "指引持平"), asks: "",
      act: t("Keep holding", "继续持有"), limit: t("Nothing to do", "无须操作"),
      note: t("The plan stands. The next check is the full quarterly report, two weeks later.", "计划照旧，两周后再对照季报全文。"),
    },
    cut: {
      odds: odds.cut, name: t("Guidance cut", "指引下调"), asks: waiting,
      act: t(`Sell ${cut.sold} shares`, `卖出 ${cut.sold} 股`), limit: t(`Limit ${usd(cut.limit)}`, `限价 ${usd(cut.limit)}`),
      note: t(
        `Sell ${cut.sold} of ${shares}, keep ${cut.left}. The stop stays at ${usd(stop, 0)}.`,
        `原有 ${shares} 股，卖 ${cut.sold} 留 ${cut.left}，止损价仍是 ${usd(stop, 0)}。`,
      ),
    },
  };
}
// The labels are the dashboard's own, in both languages (web/i18n/en.json).
export const buttons = (t) => ({
  check: t("Check and send", "核对并提交"),
  adjust: t("Adjust it as a draft order first", "先到拟单区里调整"),
  skip: t("Skip this step", "跳过这一步"),
  confirm: t("Confirm and send", "确认提交"),
});

// Only complete clauses with explicit units can change a draft. No server calls here.
export function combinationCount(text) {
  const words = text.normalize("NFKC");
  const match = words.match(/([一二两三四五六七八九]|\d{1,2})\s*套(?:策略)?(?:的|一起|做|做个|做一次)?(?:并行)?组合/)
    || words.match(/\b(\d{1,2})[- ](?:strategy (?:portfolio|combination)|strategies together)\b/i);
  const count = { 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 };
  return match && (count[match[1]] || Number(match[1]));
}

const limits = {
  ticket_usd: [1, 1e7], daily_loss: [1, 1e7], reserve_usd: [0, 1e9],
  max_shares: [1, 1e6], // Zero removes the cap. Leave that to manual entry.
};
const fields = [
  ["daily_loss", /^(?:(?:每天|每日|当日|日内)(?:最多)?亏(?:损)?(?:预算|上限|限额)?|日损(?:上限)?|daily\s+loss(?:\s+(?:limit|budget|cap))?)/],
  ["reserve_usd", /^(?:(?:实盘|账户|主策略)?(?:保留购买力|预留购买力|预留|留存)|reserve(?:\s+buying\s+power)?)/],
  ["max_shares", /^(?:(?:每笔)?股数(?:上限)?|max(?:imum)?\s+shares?)/],
  ["ticket_usd", /^(?:(?:实盘)?(?:每笔|单笔)(?:金额)?(?:上限|限额|最多|不超过)?|per[- ]trade(?:\s+(?:limit|cap))?)/],
];
const setting = /^(?:\s*(?:改成|改为|改到|调为|调到|调整为|设置为|设为|为|to\b|[:=]))?\s*/;
const header = /^(?:(?:盯盘|实盘)(?:交易)?(?:资金|额度|预算)|(?:live|watch)\s+(?:funds|funding|limits|budget))/;
const dollars = /^(\$|usd)?\s*((?:\d{1,3}(?:,\d{3})+|\d+))(?:\.(\d{1,2}))?\s*(万|千)?\s*(美元|美金|usd|dollars?)?$/;
const shares = /^(\d+)\s*(?:股|shares?)$/;

function amount(text) {
  const match = text.match(dollars);
  if (!match || !(match[1] || match[5])) return NaN;
  const units = { 万: 10000, 千: 1000 };
  const cents = Number(match[2].replaceAll(",", "")) * 100 + Number((match[3] || "").padEnd(2, "0"));
  return cents * (units[match[4]] || 1) / 100;
}

export function watchChanges(text, fieldsOnly = false) {
  const source = text.normalize("NFKC").trim().toLowerCase().replace(/[。.!！?？]+$/, "")
    .replace(/^(?:请帮我|帮我|请|please\s+)?\s*(?:把|调整|修改|更改|改|设置|change\s+|set\s+|adjust\s+)?\s*/, "");
  if (!fieldsOnly && !header.test(source)) return /[\d$万千]/.test(source) ? { changes: {}, partial: true } : null;
  const rest = source.replace(header, "").replace(setting, "").replace(/^[:,，、]\s*/, "");
  if (!rest) return null;
  const changes = {}, seen = new Set();
  let partial = false, total = false;
  for (const part of rest.split(/[,](?!\d)|[、;\n。]|\s+and\s+|以及/)) {
    const clause = part.trim();
    if (!clause) continue;
    const field = fields.find(([, pattern]) => pattern.test(clause));
    if (!field) {
      if (/^(?:总额|总资金|总上限|total\b|\$|usd|\d)/.test(clause)) total = true;
      partial = true;
      continue;
    }
    const value = clause.replace(field[1], "").replace(setting, "");
    const count = value.match(shares);
    const key = field[0] === "ticket_usd" && count ? "max_shares" : field[0];
    const number = key === "max_shares" ? Number(count?.[1]) : amount(value);
    const [min, max] = limits[key];
    if (seen.has(key) || !Number.isFinite(number) || number < min || number > max) {
      delete changes[key];
      partial = true;
    } else changes[key] = number;
    seen.add(key);
  }
  return { changes, partial, total };
}

// A full list or one unambiguous move to first place. Preserve the order of other rows.
export function priorityChanges(text, rows) {
  const source = text.normalize("NFKC").trim().toLowerCase().replace(/[。.!！?？]+$/, "");
  const list = source.match(/^(?:请|请帮我|帮我)?(?:把|设置|调整|修改)?(?:同股)?优先级\s*(?:改成|改为|调整为|设为|设置为|为|[:=])\s*(.+)$/)
    || source.match(/^(?:set\s+)?priority\s*(?:to\b|[:=])\s*(.+)$/);
  const first = source.match(/^(?:请)?把\s*(.+?)\s*(?:的)?优先级(?:调到第一|设为最高|排在第一)$/)
    || source.match(/^(?:请)?把\s*(.+?)\s*(?:设为|放在)(?:最高|第一)优先级$/)
    || source.match(/^(?:give|set)\s+(.+?)\s+(?:the\s+)?(?:highest|top)\s+priority$/);
  if (!list && !first) return null;
  const names = list ? list[1].split(/[,、>→]/) : [first[1]];
  const keys = [];
  for (const name of names) {
    const matches = rows.filter((r) => [r.key, r.name].some((s) =>
      s.normalize("NFKC").trim().toLowerCase() === name.trim()));
    if (matches.length !== 1 || keys.includes(matches[0].key)) return [];
    keys.push(matches[0].key);
  }
  if (first) return keys.concat(rows.map((r) => r.key).filter((k) => !keys.includes(k)));
  return keys.length === rows.length ? keys : [];
}

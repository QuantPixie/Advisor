// Number and time formatting, in the reader's language. Everything returns "—" for missing values.

import { language, t } from "./i18n.js";

const DASH = "—";

export function price(value) {
  if (value == null) return DASH;
  return value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export function pct(value, digits = 2) {
  if (value == null) return DASH;
  return `${value > 0 ? "+" : ""}${value.toFixed(digits)}%`;
}

export function plain(value, digits = 1, suffix = "") {
  return value == null ? DASH : `${Number(value).toFixed(digits)}${suffix}`;
}

export function integer(value) {
  return value == null ? DASH : Math.round(value).toLocaleString("en-US");
}

/** Dollar amounts the way the reader counts them: in 万 / 亿 / 万亿 in Chinese, in millions and up elsewhere. */
export function usd(value) {
  if (value == null) return DASH;
  const size = Math.abs(value);
  const sign = value < 0 ? "-" : "";
  if (language !== "zh") {
    for (const [unit, scale] of [["T", 1e12], ["B", 1e9], ["M", 1e6]]) {
      if (size >= scale) return `${sign}$${Number((size / scale).toPrecision(4))}${unit}`;
    }
    return `${sign}$${Math.round(size).toLocaleString("en-US")}`;
  }
  for (const [unit, scale] of [["万亿", 1e12], ["亿", 1e8], ["万", 1e4]]) {
    if (size >= scale) return `${sign}${Number((size / scale).toPrecision(4))} ${unit}美元`;
  }
  return `${sign}${Math.round(size)} 美元`;
}

const pad = (number) => String(number).padStart(2, "0");

export function dateTime(iso) {
  if (!iso) return DASH;
  const date = new Date(iso);
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function day(iso) {
  if (!iso) return DASH;
  const date = new Date(iso.length === 10 ? `${iso}T12:00:00` : iso);
  if (language !== "zh") return date.toLocaleDateString(language, { month: "short", day: "numeric" });
  return `${date.getMonth() + 1}月${date.getDate()}日`;
}

export function ago(iso) {
  if (!iso) return DASH;
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return t("刚刚");
  if (minutes < 60) return t`${minutes} 分钟前`;
  if (minutes < 60 * 24) return t`${Math.round(minutes / 60)} 小时前`;
  if (minutes < 60 * 24 * 7) return t`${Math.round(minutes / 1440)} 天前`;
  return dateTime(iso);
}

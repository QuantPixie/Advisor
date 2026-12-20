// Alert history: what the system decided was worth interrupting you for, and where it was sent.

import { api } from "../api.js";
import { ago, dateTime } from "../format.js";
import { html, t } from "../i18n.js";
import { cardLink, LEVEL_TONE, LEVEL_ICON } from "../long-actions.js";
import { useEffect, useState } from "../lib.js";
import { Card, Chip, Empty, Icon, ReadError, toast, useAsync, useLive, useMeta } from "../ui.js";


function Deliveries({ deliveries, channels }) {
  const entries = Object.entries(deliveries || {});
  if (!entries.length) return html`<${Chip} outline>仅看板内提醒<//>`;
  return entries.map(([key, result]) => {
    if (key === "held") return html`<${Chip} outline title="这条提醒没有推送到手机或邮箱">未推送：${result}<//>`;
    const label = channels[key] || key;
    return result === "ok" ? html`<${Chip} icon="check">${label}<//>` : html`<${Chip} icon="alert" title=${result}>${label} ${result}<//>`;
  });
}

export function AlertsPage({ onRead }) {
  const meta = useMeta();
  const { data, error, reload } = useAsync(() => api.get("/alerts?limit=100"), []);
  useLive(["alert", "delivered"], reload, 500);
  const channels = Object.fromEntries(meta.channels.map((channel) => [channel.key, channel.label]));

  const [fresh, setFresh] = useState(() => new Set());  // unread when they came on screen: dotted for this visit
  const markAll = () => api.post("/alerts/read", {}).then(() => { reload(); onRead(); },
    (failure) => toast({ title: failure.message, icon: "alert", tone: "serious" }));
  // An alert is read the moment it is listed in front of the reader. It used to take four seconds
  // on this page, so anyone who clicked through sooner left everything unread behind them.
  useEffect(() => {
    if (api.readOnly) return;
    const unseen = (data?.items || []).filter((alert) => !alert.read_at).map((alert) => alert.id);
    if (!unseen.length) return;
    setFresh((current) => new Set([...current, ...unseen]));
    api.post("/alerts/read", { ids: unseen }).then(() => { reload(); onRead(); }, () => {});
  }, [data]);

  return html`<div>
    <div class="page-head">
      <h1 class="page-title">提醒</h1>
      <a class="btn" href="#/settings?group=channels"><${Icon} name="settings" size=${15} />提醒渠道</a>
      ${data?.unread > 0 && html`<button class="btn" onClick=${markAll}><${Icon} name="check" />全部标为已读</button>`}
    </div>
    <${Card} flush>
      <${ReadError} error=${error} retry=${reload} />
      ${!data ? !error && html`<div class="empty"><span class="spinner"></span></div>`
        : !data.items.length ? html`<${Empty} icon="bell" title="还没有提醒">研判、异动与定时简报会显示在这里。<//>`
        : html`<div class="feed">${data.items.map((alert) => html`
          <a class="feed-item" key=${alert.id} href=${alert.symbol ? `#/stock/${alert.symbol}?act=1&alert=${alert.id}` : "#/alerts"}
            onClick=${alert.symbol ? cardLink({ symbol: alert.symbol, alert }) : null}>
            <div class="row top">
              <span class=${`sev-icon sev-${LEVEL_TONE[alert.level]}`} style="margin-top:3px"><${Icon} name=${LEVEL_ICON[alert.level]} size=${17} /></span>
              <div class="grow stack tight">
                <div class="row wrap" style="gap:8px">
                  <span class="headline">${alert.title}</span>
                  <${Chip}>${meta.levels[alert.level]}<//>
                  ${(fresh.has(alert.id) || !alert.read_at) && html`<span class="dot" style="background: var(--down)" title="这次打开页面时还没读过"></span>`}
                </div>
                <div class="pre" style="color: var(--ink-2); line-height: 1.65">${alert.body}</div>
                <div class="meta"><span title=${dateTime(alert.created_at)}>${ago(alert.created_at)}</span>
                  <${Deliveries} deliveries=${alert.deliveries} channels=${channels} />
                  ${alert.symbol && html`<span class="grow"></span><span class="btn small long-open">${alert.level === "urgent" || alert.level === "plan" ? t("去处理") : t("看操作")}<${Icon} name="chevron" size=${13} /></span>`}</div>
              </div>
            </div>
          </a>`)}</div>`}
    <//>
  </div>`;
}

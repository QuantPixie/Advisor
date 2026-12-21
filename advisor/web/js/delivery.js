// Delivery receipts are separate from read marks. Only the named channel can be retried.
import { api } from "./api.js";
import { html, t } from "./i18n.js";
import { useState } from "./lib.js";
import { Icon, toast } from "./ui.js";

export function DeliveryProblems({ data, channels, reload }) {
  const [busy, setBusy] = useState(false);
  if (!data?.delivery_problems?.length) return null;

  async function act(row, action) {
    if (action === "retry" && !confirm(t`向当前渠道 ${channels[row.channel] || row.channel} 再发一次提醒 #${row.alert_id}？若上次已送达，会收到重复提醒。请先核对收件人和收件记录。`)) return;
    setBusy(true);
    try {
      await api.post("/alerts/delivery", {
        alert_id: row.alert_id, channel: row.channel, attempts: row.attempts, action,
      });
    } catch (error) {
      toast({ title: error.message, icon: "alert", tone: "serious" });
    } finally {
      reload();
      setBusy(false);
    }
  }

  return html`<div class="note serious" role="alert">
    <${Icon} name="alert" />
    <div class="grow stack tight">
      <strong>有提醒未能确认推送成功</strong>
      ${data.delivery_problems.map((row) => html`<div class="row wrap" key=${row.alert_id + row.channel}>
        <div class="grow" style="flex-basis:20rem;overflow-wrap:anywhere">
          ${row.level === "urgent" && html`<strong>紧急</strong>`} #${row.alert_id} ${row.title}
          <div>${channels[row.channel] || row.channel} · ${row.reason}</div>
        </div>
        ${!api.readOnly && row.status !== "retry" && html`
          <button class="btn small" disabled=${busy} onClick=${() => act(row, "retry")}>再发一次</button>
          <button class="btn small" disabled=${busy} onClick=${() => act(row, "dismiss")}>不再提示</button>
        `}
      </div>`)}
    </div>
  </div>`;
}

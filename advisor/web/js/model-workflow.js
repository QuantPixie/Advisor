// The shared workflow shows modes and takes the reader to each use's calibration status.
import { html, t } from "./i18n.js";
import { Card, Icon } from "./ui.js";

export const CALIBRATION_URL = "#/models/calibration";
export const REPLAY_USES = new Set(["screen", "same_story", "expedite", "research"]);
export const calibrationUse = (use) => `${CALIBRATION_URL}?use=${encodeURIComponent(use)}`;

export const DECISION_MODE = { on: t("运行中"), shadow: t("试运行（不生效）"), off: t("关闭", "decision mode") };
export const DECISION_KIND = { speed: t("提速"), guard: t("把关"), trader: t("公告判读") };

export const STANDARD_TASK = {
  triage: t("标准模型初筛"),
  gate: t("对照计划"),
  research: t("联网查证"),
  reading: t("读网页"),
  analysis: t("深度研判"),
  event_review: t("公告独立复核"),
  intraday: t("日内交易台"),
};

function DecisionPill({ row }) {
  if (!row) return null;
  const icon = row.kind === "speed" ? "bolt" : row.kind === "guard" ? "shield" : "doc";
  return html`<a class=${`flow-pill kind-${row.kind} mode-${row.mode}`} title=${row.does} href=${row.use === "intraday" ? "#/models?use=intraday" : calibrationUse(row.use)}>
    <span><${Icon} name=${icon} size=${13} />${row.name}</span>
    <span>${DECISION_MODE[row.mode]} · ${t`${row.total} 次`}</span>
  </a>`;
}

function DecisionRoute({ uses, names, label }) {
  const boxes = names.map((use) => uses[use]).filter(Boolean);
  if (!boxes.length) return null;
  return html`<div class="flow-route">
    ${boxes.map((row) => html`<${DecisionPill} key=${row.use} row=${row} />`)}
    ${label && html`<span class="flow-bypass">${label}</span>`}
  </div>`;
}

function FlowNode({ icon, title, note, standard = false }) {
  return html`<div class=${`flow-node${standard ? " flow-standard" : ""}`}>
    <span class="flow-icon"><${Icon} name=${icon} size=${15} /></span>
    <div><b>${title}</b>${note && html`<span>${note}</span>`}</div>
  </div>`;
}

export function ModelWorkflow({ decisions, roles = [] }) {
  if (!decisions) return null;
  const uses = Object.fromEntries(decisions.uses.map((row) => [row.use, row]));
  const role = Object.fromEntries(roles.map(({ key, name }) => [key, name]));
  return html`<${Card} class="model-workflow" title=${t("决策模型与标准模型分工")} icon="layers"
    actions=${html`<a class="btn small flow-calibration" href=${CALIBRATION_URL}><${Icon} name="clock" size=${14} />新闻回放与校准</a>`}
    sub=${t`${decisions.model} 最近 ${decisions.days} 天的判断次数。只有需要进一步分析的消息才会进入查证和研判。`}>
    <div class="flow-legend">
      <span><span class="flow-legend-icon fast"><${Icon} name="bolt" size=${13} /></span>
        ${t("决策模型只做选择题，不替你做交易决定。")}</span>
      <span><span class="flow-legend-icon standard"><${Icon} name="doc" size=${13} /></span>
        ${t("标准模型通过 OpenCodex 查证、推理和写作。")}</span>
    </div>
    <div class="flow-field">
      <ol class="flow-track">
        <li><${FlowNode} icon="news" title=${t("收到消息")} note=${t("新闻与公告")} /></li>
        <li>
          <${DecisionRoute} uses=${uses} names=${["screen"]} label=${t("明显是噪音就跳过标准初筛")} />
          <${FlowNode} icon="doc" title=${STANDARD_TASK.triage} note=${role.researcher} standard />
        </li>
        <li>
          <${DecisionRoute} uses=${uses} names=${["same_story", "expedite"]} label=${t("复述不再重看，明确的新披露直送研判")} />
          <${FlowNode} icon="scale" title=${STANDARD_TASK.gate} note=${role.planner} standard />
        </li>
        <li>
          <${DecisionRoute} uses=${uses} names=${["research"]} label=${t("已有证据够用就跳过重新查证")} />
          <${FlowNode} icon="search" title=${STANDARD_TASK.research} note=${role.researcher} standard />
          <${DecisionRoute} uses=${uses} names=${["sentinel"]} />
        </li>
        <li>
          <${FlowNode} icon="chart" title=${STANDARD_TASK.analysis} note=${role.planner} standard />
          <${DecisionRoute} uses=${uses} names=${["consistency", "plan_basis"]} />
        </li>
        <li><${FlowNode} icon="bell" title=${t("计划与提醒")} note=${t("由你确认如何执行")} /></li>
      </ol>
      <div class="flow-execution">
        <${FlowNode} icon="check" title=${t("你确认订单")} note=${t("当场确认或提前授权")} />
        <div class="flow-reading">
          <${DecisionRoute} uses=${uses} names=${["event_source"]} />
          <div>${t("用于已确认的公告狙击授权。标准模型同时独立复核。")}</div>
        </div>
        <${FlowNode} icon="shield" title=${t("下单台")} note=${t("核对账户，只提交你确认的单")} />
      </div>
      ${uses.intraday && html`<div class="flow-execution">
        <${DecisionRoute} uses=${uses} names=${["intraday"]} />
        <div class="small muted">可在日内交易台编排规则、决策模型和 Astra。使用模型的策略仍须逐笔确认。</div>
        <a class="btn small" href="#/intraday">日内交易台</a>
      </div>`}
    </div>
  <//>`;
}

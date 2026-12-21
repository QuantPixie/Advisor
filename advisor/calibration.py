"""On-demand replay of historical news, with explicit, model-specific local releases.

A preview freezes the exact examples. Its one-use ticket only authorizes evaluation.
Labels and operating points cannot be submitted by the browser as a verdict. Replay
never enters a live queue, standard model task, plan, event watch or order path.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import uuid4

from . import calibration_policy as policy
from . import calibration_review as review
from . import calibration_samples as samples
from . import decision_cutoffs, prompts, wording
from .calibration_judges import Judges
from .decision_wire import PROVIDERS
from .jev import Jev
from .roles import allowed, may_search, may_use_jev
from .settings import Settings
from .store import Store
from .util import iso, utcnow

log = logging.getLogger("advisor")
TICKET_SECONDS = 600
FINAL = review.FINISHED
PROMPTS = {
    "screen": ("triage",),
    "same_story": ("gate",),
    "expedite": ("gate",),
    "research": ("analyst", "research"),
    "plan_basis": ("analyst",),
}
REASONS = {
    "no_plan": "没有可用的上一份计划",
    "custom_prompt": "任务使用了自定义提示词",
    "stale_news": "消息并非全部在计划之后发布",
    "no_memo": "没有可用的查证备忘",
    "expired_memo": "备忘已过期或超过复用限制",
    "too_many": "超过本次处理上限",
    "missing_evidence": "缺少完整证据",
    "no_repair": "首稿无需单独补写退出触发方式",
    "waiting_event": "计划仍在等事件，仅作观察",
    "protected": "受保护的新闻或不符合初筛条件",
    "no_candidates": "没有可对比的旧报道",
}


class CalibrationError(ValueError):
    def __init__(self, message: str, status: int = 409):
        self.status = status
        super().__init__(message)


@dataclass
class Preview:
    model: str
    use: str
    days: int
    version: str
    cases: list[samples.Case] = field(repr=False)
    config: dict = field(repr=False)
    until: float
    mode: str
    carried: list[dict] = field(repr=False)


@dataclass
class ReviewTicket:
    run_id: str
    mode: str
    use: str
    model: str
    version: str
    models: list[str]
    stamp: str
    config: tuple = field(repr=False)
    pending: list[tuple[dict, int]] = field(repr=False)
    cached: dict = field(repr=False)
    until: float


class Calibration:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        jev: Jev,
        uses: dict,
        publish: Callable,
        coverage: Callable[[], tuple[int, int]],
        judges: Judges | None = None,
    ) -> None:
        self.store, self.settings, self.jev = store, settings, jev
        self.uses, self.publish, self.coverage = uses, publish, coverage
        self.judges = judges
        self._review_tickets: dict[str, ReviewTicket] = {}
        self._reviewing = False
        self._tickets: dict[str, Preview] = {}
        self._job = ""
        self._task: asyncio.Task | None = None
        self._previewing = False
        self.store.interrupt_calibrations()
        self.store.interrupt_reviews()

    @property
    def busy(self) -> bool:
        return bool(self._task and not self._task.done())

    def _access(self, model: str, use: str) -> str:
        if not self.jev.enabled:
            return wording.say("请先启用决策模型并配置密钥。")
        if not self.jev.has_key(model.partition("/")[0]):
            return wording.say("所选供应商尚未配置密钥。")
        if not may_use_jev(self.settings["team"], use):
            return wording.say("所属角色的决策模型权限已关闭。")
        return ""

    def _blocked(self, use: str) -> str:
        if use == "expedite" and not self.settings["analysis"]["weigh_news"]:
            return wording.say("对照计划已关闭，新披露不会进入直送判断。")
        if use in ("research", "sentinel") and (
            not self.settings["analysis"]["web_research"] or not may_search(self.settings["team"], "research")
        ):
            return wording.say("联网查证或所属角色的联网权限已关闭。")
        return ""

    def _reason(self, use: str) -> str:
        if reason := self._access(self.jev.model_id, use):
            return reason
        if self.jev.chosen(use) == "off":
            return wording.say("此用途已关闭。")
        if any(prompts.state(p, self.settings["prompts"]) != "builtin" for p in PROMPTS.get(use, ())):
            return wording.say("当前任务有自定义提示词，实时流程只用标准模型。")
        if blocked := self._blocked(use):
            return blocked
        if use == "expedite":
            plans, waiting = self.coverage()
            return wording.say(
                "当前有 {plans} 份计划，其中 {waiting} 份仍在等事件。只判断计划之后发布的新闻。"
                "等待事件时仍对照计划，直送判断只作观察。",
                plans=plans,
                waiting=waiting,
            )
        if use == "research":
            return wording.say("仅在新闻或异动引发研判且允许联网时，核对同一股票近期完整的查证备忘。")
        if use == "event_match":
            return wording.say("只在事件监测启用、已选快筛且付费额度足够时核对新报道。")
        if use == "event_source":
            count = self.store.decision_watch_count(self.jev.model_id)
            return wording.say(
                "当前型号有 {n} 份生效中的事件狙击授权。只有收到匹配原文才计数，历史演练不计入。", n=count
            )
        if use == "intraday":
            return wording.say("回测和实盘使用同一套筛选规则，历史调用不进入近期实盘统计。")
        if use == "plan_basis":
            return wording.say("正常成稿不会调用。观察只用于核对修补结果。")
        if use == "same_story":
            return wording.say(
                "比较 72 小时内已处理的旧报道。SEC 原文、受保护的新闻和重要度达到 85 分的报道不跳过。"
            )
        if use == "screen":
            return wording.say("仅处理有明确公司名称的候选消息。SEC 原文和受保护的消息留给标准流程。")
        if use == "sentinel":
            return wording.say("联网查证实际读到网页内容时才检查。")
        return wording.say("深度研判完成后，核对摘要及对持仓和未持仓读者的表述。")

    def status(self) -> dict:
        model = self.jev.model_id
        since = iso(utcnow() - timedelta(days=7))
        skipped = self.store.decision_reasons(model, since)
        uses = []
        for use, spec in self.uses.items():
            version = policy.version(use, model, self.settings) if use in decision_cutoffs.GATED else ""
            uses.append(
                {
                    "use": use,
                    "name": wording.say(spec["name"]),
                    "mode": self.jev.mode(use),
                    "calibrated": self.jev.calibrated(use) and use != "plan_basis",
                    "active_id": self.jev.released(use, model) if self.jev.mode(use) == "on" else None,
                    "rule": policy.rule(use, version),
                    "reason": self._reason(use),
                    "skips": [
                        {"label": wording.say(REASONS[r["reason"]]), "count": r["n"]}
                        for r in skipped
                        if r["use"] == use and r["reason"] in REASONS
                    ],
                }
            )
        return {
            "model": model,
            "uses": uses,
            "review_modes": True,
            "busy": self.busy,
            "runs": [self.report(i) for i in self.store.calibration_history()],
        }

    def _build(self, use: str, days: int, limit: int, model: str, version: str) -> tuple:
        with self.store.calibration_snapshot() as snapshot:
            pool = samples.pool(snapshot, model, use, version)
            return samples.build(snapshot, use, days, utcnow(), limit, pool=pool), pool

    async def preview(self, model: str, use: str, days: int, limit: int, mode: str = "mixed") -> dict:
        provider, _, name = model.partition("/")
        if (
            provider not in PROVIDERS
            or name not in PROVIDERS[provider].models
            or mode not in review.MODES
            or use not in decision_cutoffs.GATED
        ):
            raise CalibrationError(wording.say("不支持这个型号或用途。"), 400)
        if self._previewing or self.busy:
            raise CalibrationError(wording.say("已有回放或预览正在执行。"))
        config = self.settings["jev"]
        version = policy.version(use, model, self.settings)
        self._previewing = True
        try:
            cases, pool = await asyncio.to_thread(self._build, use, days, limit, model, version)
        finally:
            self._previewing = False
        if version != policy.version(use, model, self.settings) or self.settings["jev"] is not config:
            raise CalibrationError(wording.say("配置已变化，请重新预览。"))
        tokens = sum(c.tokens for c in cases)
        calls = sum(c.calls for c in cases)
        observed = sum(c.observation for c in cases)
        protected = sum(c.reference is False for c in cases)
        price = PROVIDERS[provider].prices.get(name)
        until = utcnow() + timedelta(seconds=TICKET_SECONDS)
        latest = self.store.calibration_latest(model, use, version) if pool.rows and not cases else None
        consolidate = bool(latest and not self.store.calibration_covers(latest, pool.rows))
        reason = (
            self._access(model, use)
            if cases or consolidate
            else wording.say("所选范围没有合适的历史样本。请扩大时间范围或等待新证据。")
        )
        token = ""
        # Bound memory and never send a later selection in place of the one the reader saw.
        self._tickets = {k: v for k, v in self._tickets.items() if v.until > time.monotonic()}
        if not reason:
            if len(self._tickets) >= 3:
                self._tickets.pop(next(iter(self._tickets)))
            token = uuid4().hex
            self._tickets[token] = Preview(
                model, use, days, version, cases, config, time.monotonic() + TICKET_SECONDS, mode, pool.rows
            )
            asyncio.get_running_loop().call_later(TICKET_SECONDS, self._tickets.pop, token, None)
        note = ""
        inherited_actions = sum(r["actual"] == 1 and not r["observed"] for r in pool.rows)
        eligible = len(cases) - observed + inherited_actions
        if use in ("research", "same_story") and any(
            not r["observed"] and r["actual"] and r["expected"] == 0 for r in pool.rows
        ):
            note = wording.say("已有人工作答确认误跳过。补样不能消除这项错误，继续回放只用于诊断。")
        elif observed and observed == len(cases):
            note = wording.say(
                "这批新闻发布时，无法确认所有待决事件均已结清。整批仅供观察，付费回放也不能用于启用。"
            )
        elif not reason and (
            eligible < policy.MIN_VALID[use] or (use == "screen" and protected < policy.MIN_PROTECTED)
        ):
            note = wording.say(
                "本批最多可验收 {count} 条，现有样本无法达标。仍可用于诊断，启动会产生调用。",
                count=eligible,
            )
        return {
            "token": token,
            "count": len(cases),
            "mode": mode if use != "screen" else "standard",
            "target": policy.MIN_ACTIONS[use],
            "inherited": len(pool.rows),
            "inherited_labels": sum(r["expected"] is not None and r["needs_label"] for r in pool.rows),
            "inherited_actions": inherited_actions,
            "sources": pool.sources,
            "calls": calls,
            "tokens": tokens,
            "observations": observed,
            "usd": tokens * price / 1_000_000 if price is not None else None,
            "unlabeled": sum(c.reference is None and not c.observation for c in cases),
            "protected": protected,
            "can_start": not reason,
            "reason": reason,
            "note": note,
            "rule": policy.rule(use, version),
            "expires_at": iso(until),
        }

    def _current(self, ticket: Preview) -> bool:
        return (
            self.settings["jev"] is ticket.config
            and not self._access(ticket.model, ticket.use)
            and policy.version(ticket.use, ticket.model, self.settings) == ticket.version
        )

    def start(self, token: str) -> dict:
        if self.busy or self._previewing:
            raise CalibrationError(wording.say("已有回放或预览正在执行。"))
        ticket = self._tickets.pop(token, None)
        if ticket is None or ticket.until <= time.monotonic() or not self._current(ticket):
            raise CalibrationError(wording.say("预览已失效或配置已变化，请重新预览。"))
        self._invalidate()
        self._reviewing = False
        job_id = uuid4().hex
        try:
            self.store.calibration_start(
                dict(
                    id=job_id,
                    model=ticket.model,
                    use=ticket.use,
                    days=ticket.days,
                    started_at=iso(utcnow()),
                    version=ticket.version,
                    total=len(ticket.cases),
                    observations=sum(c.observation for c in ticket.cases),
                ),
                ticket.carried,
            )
        except ValueError as error:
            raise CalibrationError(wording.say("配置已变化，请重新预览。")) from error
        if ticket.use != "screen":
            self.store.review_mode(
                job_id,
                ticket.mode,
                inherited_labels=sum(r["needs_label"] and r["expected"] is not None for r in ticket.carried),
            )
        self._job = job_id
        self._task = asyncio.create_task(self._run(job_id, ticket))
        return self.report(job_id)

    async def _run(self, job_id: str, ticket: Preview) -> None:
        calls = tokens = consecutive_failures = 0
        controls = sum(r["actual"] == 0 and r["needs_label"] for r in ticket.carried)
        cut = decision_cutoffs.cutoffs(ticket.use, ticket.model)
        try:
            for case in ticket.cases:
                # One background question at a time leaves the other model lanes free.
                start_calls = calls

                async def ask(state: dict, questions: dict, *, ceiling: int = start_calls + case.calls):
                    nonlocal calls, tokens
                    if not self._current(ticket):
                        raise CalibrationError("")
                    if calls >= ceiling:
                        raise ValueError("previewed request count exceeded")
                    calls += 1
                    # Capture an attempt before yielding, even if a multi-step comparison is
                    # cancelled, times out or loses its configuration between two requests.
                    self.store.calibration_usage(job_id, calls, tokens)
                    answer = await self.jev.replay(ticket.use, ticket.model, state, questions)
                    if answer is not None:
                        if answer.model != ticket.model:
                            raise CalibrationError("")
                        tokens += answer.tokens or 0
                    return answer

                prediction = await samples.predict(case, ask, cut)
                if not self._current(ticket):
                    raise CalibrationError("")
                action = prediction.action
                consecutive_failures = consecutive_failures + 1 if action is None else 0
                # Blind review: include every proposed shortcut and some ordinary controls,
                # shuffle by evidence hash and withhold the model's answer until all are labeled.
                control = (
                    action is False
                    and controls < 20
                    and (ticket.use != "same_story" or bool(prediction.detail))
                )
                needs_label = not case.observation and case.reference is None and (action is True or control)
                if needs_label and control:
                    controls += 1
                detail = case.detail
                if prediction.detail:
                    detail += "\n\n" + wording.say("选中的早前报道") + "\n" + prediction.detail
                if ticket.use == "screen" and case.reference is not None:
                    detail += "\n\n" + (
                        wording.say("标准初筛判为重要新闻。")
                        if not case.reference
                        else wording.say("标准初筛未达到重要分数。")
                    )
                self.store.calibration_result(
                    job_id,
                    dict(
                        key=case.key,
                        story=case.story,
                        at=case.at,
                        title=case.title,
                        detail=detail if needs_label or action else "",
                        observed=case.observation,
                        actual=action,
                        expected=case.reference,
                        needs_label=needs_label,
                    ),
                    calls,
                    tokens,
                )
                if ticket.use == "screen" and action and case.reference is False:
                    self._grade(job_id)
                    return
                if consecutive_failures >= 5:
                    self.store.calibration_state(job_id, "failed")
                    return
                await asyncio.sleep(0)
            self._grade(job_id)
        except asyncio.CancelledError:
            self.store.calibration_state(job_id, "interrupted")
            raise
        except CalibrationError:
            self.store.calibration_state(job_id, "interrupted")
        except Exception as error:
            log.warning("Historical replay stopped: %s", type(error).__name__)
            self.store.calibration_state(job_id, "failed")
        finally:
            self.store.calibration_usage(job_id, calls, tokens)

    async def cancel(self, job_id: str) -> dict:
        if job_id != self._job or not self.busy or self._task is None:
            raise CalibrationError(wording.say("这次回放已不在运行。"))
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        if self._reviewing:
            self.store.review_end(job_id, "cancelled")
        else:
            self.store.calibration_state(job_id, "cancelled")
        return self.report(job_id)

    def _invalidate(self) -> None:
        self._tickets.clear()
        self._review_tickets.clear()

    async def close(self) -> None:
        self._invalidate()
        if self._task and self.busy:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self.store.interrupt_calibrations()
        self.store.interrupt_reviews()

    def _row(self, job_id: str) -> dict:
        r = self.store.calibration_report(job_id)
        if not r:
            raise CalibrationError(wording.say("找不到这次回放。"), 404)
        return r

    def _assess(self, job_id: str, *, detail: bool = False) -> tuple[dict, review.Assessment]:
        row = self._row(job_id)
        plan = self.store.review_plan(job_id)
        cases = self.store.review_cases(job_id, detail=detail) if row["use"] != "screen" else []
        return row, review.assess(row, plan, cases)

    def _grade(self, job_id: str) -> None:
        row, result = self._assess(job_id)
        state, _ = review.outcome(row, result)
        self.store.calibration_state(job_id, state)

    def _judge_problem(self, model: str, use: str) -> str:
        if reason := self._access(model, use):
            return reason
        if not allowed(self.settings["team"], "researcher", "jev"):
            return wording.say("所属角色的决策模型权限已关闭。")
        if any(
            prompts.state(p, self.settings["prompts"]) != "builtin"
            for p in (*PROMPTS[use], "calibration_judge", "role_researcher", "role_planner")
        ):
            return wording.say("请先恢复该任务的内置提示词。")
        return ""

    def report(self, job_id: str, *, detail: bool = False) -> dict:
        row, result = self._assess(job_id, detail=detail)
        use, model, state = row["use"], row["model"], row["state"]
        same = model == self.jev.model_id
        released = bool(row.pop("released"))
        version = row.pop("version")
        current = policy.version(use, model, self.settings) == version
        active = released and same and current and self.jev.mode(use) == "on"
        can_activate = False
        pooled = use in self.store.CALIBRATION_SHARED
        newer = pooled and state in FINAL and self.store.calibration_latest(model, use, version) != job_id
        ai = row["ai"]
        if state not in FINAL:
            message = policy.state_text(state)
        elif not current:
            message = wording.say("规则或设置已改变，此历史报告不能用于新的启用。")
        elif newer:
            message = wording.say("已有更新的合并报告。请到最新一批继续评审或启用。")
        else:
            verified, message = review.outcome(row, result)
            row["state"] = verified
            # Older dashboards filed completed automatic reviews as diagnostics.
            # Recheck their votes and all release conditions before offering activation.
            legacy_auto = state == "diagnostic" and row["mode"] == "auto" and ai["state"] == "done"
            if verified == "passed" and (state == "passed" or legacy_auto):
                if active:
                    message = wording.say("已按本报告启用。可单独退回试运行。")
                elif pooled and not self.store.calibration_covers(
                    job_id, self.store.calibration_pool(model, use, version)
                ):
                    message = wording.say(
                        "此报告未包含全部旧批次的判断。请先预览补样，合并同规则下的历史记录。"
                    )
                    row["state"] = "insufficient"
                elif not same:
                    message = wording.say("已达标。启用前须先在模型页选用这个型号。")
                elif problem := self._access(model, use) or self._blocked(use):
                    message = problem
                elif any(prompts.state(p, self.settings["prompts"]) != "builtin" for p in PROMPTS[use]):
                    message = wording.say("请先恢复该任务的内置提示词。")
                elif ai["reviewed"] and (problem := self._judge_problem(model, use)):
                    message = problem
                else:
                    can_activate = not self.busy and not self._previewing
        stopped = result.early and not row["diagnose"]
        editable = (
            pooled and state in FINAL and current and not newer and not released and ai["state"] != "running"
        )
        can_review = editable and row["required"] > row["human"]
        can_label = can_review and not stopped and row["human_pending"] > 0
        can_extend = (
            editable
            and (row["shortfall"] > 0 or row["state"] in ("insufficient", "rejected"))
            and not (result.early and use != "expedite")
        )
        if (
            can_extend
            and row["mode"] == "auto"
            and row["state"] == "rejected"
            and use in ("same_story", "research")
            and not row["pending_count"]
            and row["wrong"]
        ):
            can_extend = False
            message = wording.say(
                "有 {count} 次拟提速未获两位评审一致同意。此用途要求零错误，补样无法抵消已有错误。",
                count=row["wrong"],
            )
        row.update(
            name=wording.say(self.uses[use]["name"]),
            message=message,
            rule=policy.rule(use, version),
            active=active,
            can_activate=can_activate,
            can_rollback=active,
            can_review=can_review,
            can_label=can_label,
            can_extend=can_extend,
            remaining=row["required"] - row["human"],
        )
        if stopped:
            row.update(pending_count=0, human_pending=0)
        if row["pending_count"]:
            row["actions"] = row["wrong"] = row["protected"] = None
        if detail:
            if row["inherited"]:
                row["sources"] = self.store.calibration_sources(job_id)

            def blinded(c: dict) -> dict:
                return {k: c[k] for k in ("key", "title", "at", "detail")}

            row["pending"] = [blinded(c) for c in result.pending[:20]] if can_label else []
            examples = []
            if state in FINAL and not row["pending_count"]:
                if use == "screen":
                    examples = self.store.calibration_examples(job_id, pending=False)
                else:
                    # Never reveal individual AI verdicts or a candidate's answer for
                    # material that a later switch to mixed/manual could ask a reader.
                    examples = [blinded(c) for c in result.mistakes if c["expected"] == 0][:50]
            row["errors"] = [r | dict(expected=False, actual=True) for r in examples]
            row["more_errors"] = max(0, (row["wrong"] or 0) - len(examples))
        return row

    def _idle(self) -> None:
        if self.busy or self._previewing:
            raise CalibrationError(wording.say("已有回放或预览正在执行。"))

    def label(self, job_id: str, key: str, allow: bool | None) -> dict:
        self._idle()
        with self.store.transaction():
            row = self.report(job_id, detail=True)
            if (
                not row["can_label"]
                or not any(c["key"] == key for c in row["pending"])
                or not self.store.calibration_label(job_id, key, allow is True)
            ):
                raise CalibrationError(wording.say("该样本无法复核或已经作答，请刷新。"))
            self._grade(job_id)
        self._invalidate()
        return self.report(job_id, detail=True)

    def change_mode(self, job_id: str, mode: str, diagnose: bool = False) -> dict:
        self._idle()
        row = self.report(job_id)
        if not row["can_review"] or mode not in review.MODES:
            raise CalibrationError(wording.say("该报告当前不能执行这项操作，请刷新并核对验收条件。"))
        with self.store.transaction():
            self.store.review_mode(job_id, mode, diagnose and row["early_stop"])
            self._grade(job_id)
        self._invalidate()
        return self.report(job_id, detail=True)

    def _judge_config(self) -> tuple:
        return tuple(self.settings[k] for k in ("jev", "llm", "team", "prompts"))

    def _review_current(self, ticket: ReviewTicket) -> bool:
        return (
            all(a is b for a, b in zip(ticket.config, self._judge_config(), strict=True))
            and not self._judge_problem(ticket.model, ticket.use)
            and policy.version(ticket.use, ticket.model, self.settings) == ticket.version
        )

    async def preview_review(self, job_id: str) -> dict:
        self._idle()
        row = self.report(job_id)
        mode, use, model = row["mode"], row["use"], row["model"]
        if (
            not row["can_review"]
            or mode == "manual"
            or self.judges is None
            or (row["early_stop"] and not row["diagnose"])
            or row["ai"]["state"] == "done"
        ):
            raise CalibrationError(wording.say("该报告当前不能执行这项操作，请刷新并核对验收条件。"))
        if problem := self._judge_problem(model, use):
            raise CalibrationError(problem)
        config = self._judge_config()
        version = policy.version(use, model, self.settings)
        cases = self.store.review_cases(job_id, detail=True)
        unseen = [c for c in cases if c["expected"] is None]
        self._previewing = True
        try:
            estimate = await self.judges.preview(
                use, [{"title": c["title"], "detail": c["detail"]} for c in unseen]
            )
        finally:
            self._previewing = False
        stamp = estimate.pop("stamp")
        models = estimate["models"]
        reason = token = note = ""
        pending = []
        if len(set(models)) != 2 or len(models) != 2 or not stamp:
            reason = wording.say("找不到两条符合要求的独立评审线路。请检查 OpenCodex，或改用人工评审。")
        else:
            cached = self.store.review_cached(job_id, stamp, review.PROTOCOL)
            cached = {k: v for k, v in cached.items() if v["model"] == models[k[1]]}
            pending = [(c, i) for c in unseen for i in (0, 1) if (c["key"], i) not in cached]
            ticket = ReviewTicket(
                job_id,
                mode,
                use,
                model,
                version,
                models,
                stamp,
                config,
                pending,
                cached,
                time.monotonic() + TICKET_SECONDS,
            )
            if not self._review_current(ticket):
                raise CalibrationError(wording.say("配置已变化，请重新预览。"))
            self._review_tickets.clear()
            token = uuid4().hex
            self._review_tickets[token] = ticket
            asyncio.get_running_loop().call_later(TICKET_SECONDS, self._review_tickets.pop, token, None)
            if len(pending) < estimate["calls"]:
                # Quote a conservative budget where some individual votes are already on file.
                estimate["calls"] = len(pending)
                if not pending:
                    estimate.update(tokens=0, usd=0.0)
                note = wording.say("已扣除可复用的评审调用。部分复用时费用仍按整批估算。")
        if row["state"] in ("insufficient", "rejected"):
            note += wording.say("本次评审仅供诊断，不能直接用于启用。")
        return estimate | dict(
            token=token,
            can_start=not reason,
            reason=reason,
            note=note,
            count=len({c["key"] for c, _ in pending}) if not reason else len(unseen),
            expires_at=iso(utcnow() + timedelta(seconds=TICKET_SECONDS)),
        )

    def start_review(self, job_id: str, token: str) -> dict:
        self._idle()
        ticket = self._review_tickets.pop(token, None)
        if (
            not ticket
            or ticket.run_id != job_id
            or ticket.until <= time.monotonic()
            or not self._review_current(ticket)
            or not self.report(job_id)["can_review"]
            or self.store.review_plan(job_id)["mode"] != ticket.mode
        ):
            raise CalibrationError(wording.say("预览已失效或配置已变化，请重新预览。"))
        self._invalidate()
        self.store.review_start(
            job_id,
            ticket.mode,
            ticket.models,
            ticket.stamp,
            review.PROTOCOL,
            len(ticket.pending),
            ticket.cached,
        )
        self._reviewing = True
        self._job = job_id
        self._task = asyncio.create_task(self._run_review(ticket))
        return self.report(job_id, detail=True)

    async def _run_review(self, ticket: ReviewTicket) -> None:
        job_id = ticket.run_id
        failures = 0
        try:
            assert self.judges
            for c, slot in ticket.pending:
                if not self._review_current(ticket):
                    raise CalibrationError("")
                model = ticket.models[slot]
                self.store.review_attempt(job_id)
                vote = await self.judges.ask(model, ticket.use, c["title"], c["detail"], stamp=ticket.stamp)
                if (
                    not self._review_current(ticket)
                    or vote["model"] != model
                    or vote["error"] in ("changed", "model")
                ):
                    raise CalibrationError("")
                self.store.review_vote(job_id, c["key"], slot, vote)
                failures = failures + 1 if vote["error"] else 0
                if failures >= 3:
                    self.store.review_end(job_id, "failed")
                    return
                await asyncio.sleep(0)
            with self.store.transaction():
                self.store.review_end(job_id, "done")
                self._grade(job_id)
        except asyncio.CancelledError:
            self.store.review_end(job_id, "interrupted")
            raise
        except CalibrationError:
            self.store.review_end(job_id, "interrupted")
        except Exception as error:
            log.warning("Calibration review stopped: %s", type(error).__name__)
            self.store.review_end(job_id, "failed")

    def set_active(self, job_id: str, activate: bool) -> dict:
        # No Engine.apply_settings: only the one named shortcut and its signed-off
        # report change. Never rewire a provider, touch watches or wake any trade loop.
        row = self.report(job_id)
        if not row["can_activate" if activate else "can_rollback"]:
            raise CalibrationError(wording.say("该报告当前不能执行这项操作，请刷新并核对验收条件。"))
        self.settings.set_calibration(row, activate)
        self.publish("settings", {"sections": ["jev"]})
        return self.report(job_id)

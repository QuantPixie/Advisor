"""Model access behind one call: ``LLM.answer(schema, user, task)``.

Every call names the *task* it serves (``TASKS``): the task decides which model answers, what it
is told beforehand (``prompts.SYSTEM``, in the reader's wording where they changed it), how hard it
thinks, whether it may search the web, and which lane of parallel calls it runs in, so a long
analysis never holds up the triage of incoming news.

Five interchangeable backends. ``opencodex`` drives any model the opencodex proxy serves through
an agent harness - Codex's, through its Python SDK (``codexrun.py``), or Claude Code's, kept to fall
back on - with its agent loop and web search, a model per task and no key kept here. The Claude API,
any OpenAI-compatible endpoint, and the ``claude`` / ``codex``
command-line tools remain for setups without opencodex; they know two models, a quick one and a
thorough one. ``auto`` tries whatever is configured, and a backend that has never produced an
answer is skipped in favour of the next one, so an expired login does not stall the pipeline.
The demo puts fixed samples in their place (``sample_answers.py``) and none of this is reached.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import textwrap
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

import anthropic
import httpx
from pydantic import BaseModel, ValidationError

from . import codexrun, consult, evidence, metering, model_options, prompts, sample_answers, tuning, wording
from .draft_edits import DraftEdits, apply_edits, changed_paths
from .event_repair import BoundaryEdits, with_boundaries
from .jev import Jev, note_skip
from .narration import Prose, listening, tell, unheard
from .opencodex import HARNESSES, PROXY_TOKEN, Opencodex, OpencodexError
from .plan_repair import BasisRepair, observe_basis
from .prompts import (
    CONSULT_DEFAULT,
    CONSULT_WHEN,
    DRAFT_EDITS,
    PART_FIRST,
    PART_HEARD,
    PART_NAMES,
    PART_NEXT,
    SYSTEM,
    advisor_note,
    consult_note,
    described,
    in_force,
    language_note,
)
from .roles import OWNER, ROLE_PROMPT, ROLE_TASKS, may_consult, may_search
from .schemas import (
    PARTS,
    Analysis,
    DraftReview,
    Memo,
    Plan,
    TriageBatch,
    as_asked,
    mended,
    parts,
    strict_schema,
)
from .timing import call_ids, failed_state, stage
from .util import iso, utcnow

log = logging.getLogger("advisor")
Tier = Literal["fast", "deep"]


class Task(NamedTuple):
    label: str
    purpose: str  # shown in Settings, so the reader knows what they are choosing a model for
    tier: Tier  # which of the two models a backend without per-task models uses
    research: bool  # whether the model may search the web first
    lane: str  # tasks in one lane share its limit on parallel calls; empty: never called on its own
    effort: str  # how hard the model thinks unless Settings says otherwise; empty: not ours to set
    advised: bool = False  # whether a hard case may be put to the advisors before answering


TASKS: dict[str, Task] = {
    "comparison": Task(
        "查找同行与行业 ETF",
        "为自选股查找有公开出处的同行、行业 ETF 和主题 ETF",
        "fast",
        True,
        "comparison",
        "medium",
    ),
    "triage": Task(
        "新闻初筛", "逐条判断新闻是否相关、有多重要、偏利好还是利空", "fast", False, "triage", "medium"
    ),
    "analysis": Task(
        "深度研判",
        "重要新闻、行情异动、首次分析和手动发起时的完整分析",
        "deep",
        True,
        "analysis",
        "high",
        True,
    ),
    "review": Task(
        "定期复评", "没有新消息时，按周期重新审视一只股票", "deep", True, "analysis", "high", True
    ),
    # The two below serve the tasks that research the web, where research is a step of its own.
    # Research and judgment are separate steps so that looking things up is bounded in time and can
    # be given to a quicker model, while the judgment is one unhurried answer from the strongest.
    "research": Task(
        "联网查证", "研判之前上网查原始出处、核对说法，写成带来源的查证备忘", "deep", False, "", "medium"
    ),
    # A page the researcher wants read is fetched by ``pagereader.py`` and put to this model together
    # with what the researcher asked about it.
    "reading": Task(
        "网页阅读", "联网查证时读网页，回答查证模型就这个页面提出的问题", "fast", False, "reading", "low"
    ),
    "compaction": Task(
        "背景档案压缩",
        "把越积越长的背景要点合并精简，只留仍会影响判断的",
        "deep",
        False,
        "compaction",
        "low",
    ),
    "discussion": Task(
        "与你讨论", "解释你划出的段落、回答你的问题、掂量你的不同看法", "deep", False, "talk", "medium"
    ),
    "checkpoint": Task(
        "节点判断",
        "判断已预授权的节点，或对快速判断没有解决的问题做深入核对",
        "deep",
        False,
        "checkpoint",
        "medium",
    ),
    "checkpoint_fast": Task(
        "节点快速判断",
        "依据刚取得的原文和读数，优先判断没有预授权的节点。不会触发订单",
        "fast",
        False,
        "checkpoint_fast",
        "low",
    ),
    "checkpoint_source": Task(
        "查找主场电话会原文",
        "完整业绩稿已到但缺主场问答时，在发行人官网查找原文，只返回出处",
        "fast",
        True,
        "checkpoint_source",
        "low",
    ),
    # Asked before a full analysis of fresh news: a quick reading of what it means for the plan in force,
    # so that a retold story does not cost the strongest model a quarter of an hour.
    "event_search": Task(
        "事件联网查证",
        "核对与监测事件有关的公开线索，只使用订阅直连",
        "fast",
        True,
        "event_search",
        "low",
    ),
    "event_corroboration": Task(
        "独立报道核实",
        "核实两份报道是否各自直接证实了同一件事",
        "deep",
        False,
        "event_review",
        "high",
    ),
    "event_criteria": Task(
        "生成公告核对清单",
        "按事件判据生成核对清单，用历史文件演练",
        "deep",
        False,
        "event_criteria",
        "high",
    ),
    "event_review": Task(
        "公告独立复核",
        "按已确认的判据独立复核公告及事件走向",
        "deep",
        False,
        "event_review",
        "high",
    ),
    # The quick reading of a watched first-hand text, where the reader signed it over to a general
    # model instead of Jev (``event_watch.SOURCE_JUDGES``): narrow yes-or-no checks, each backed by a quote.
    "event_judge": Task(
        "公告初判",
        "用所选标准模型逐项核对公告正文，每项结论附逐字引文",
        "fast",
        False,
        "event_judge",
        "low",
    ),
    "intraday": Task(
        "日内计划和复盘",
        "只读当时的行情和事件，选择限定方案或建议放弃，按需复盘",
        "fast",
        False,
        "intraday",
        "low",
    ),
    "calibration_judge": Task(
        "历史回放独立盲评",
        "两位标准模型各自审核同一份历史证据，具体型号和费用在评审前确认",
        "deep",
        False,
        "calibration_judge",
        "medium",
    ),
    "draft_check": Task(
        "研判发布前核对",
        "核对建议能否执行，并找出同一结果下相反的行动",
        "fast",
        False,
        "draft_check",
        "medium",
    ),
    "gate": Task(
        "消息对照计划",
        "重要新闻到来时先对照现有计划：不影响、说明了计划里某件事的结果，还是需要重新研判",
        "fast",
        False,
        "gate",
        "medium",
    ),
    # What the reader reads when they carry out their plan themselves (``brief.py``): a few lines.
    "brief": Task(
        "快速提炼要点",
        "你亲自执行时，用小模型几秒内说清一只股票有什么新情况、关系到计划哪一步、现在该做什么",
        "fast",
        False,
        "brief",
        "medium",
    ),
    "allocation": Task(
        "选股与仓位建议",
        "比较自选股和异动榜，结合当前计划、持仓与止损风险建议目标股数",
        "fast",
        False,
        "allocation",
        "medium",
    ),
    # The one task that works with tools of the dashboard's own (``assistant.py``), in a single run:
    # it looks things up as the conversation needs them, on the web and here, and then answers.
    "assistant": Task(
        "全局助理",
        "在看板里和你对话：调研选股、查账户、解释系统在做什么，把要改的地方拟好等你确认",
        "deep",
        True,
        "assistant",
        "high",
        True,
    ),
}
# A separate opt-in is needed for steps that can settle a plan event or judge an
# order condition. The tasks asked directly (``DIRECT_TASKS``) never have a backup.
AUTO_BACKUP = "@auto"  # outside the model id alphabet, so this can never be sent as a model
AUTO_BACKUP_TASKS = frozenset(
    {
        "comparison",
        "triage",
        "analysis",
        "review",
        "research",
        "reading",
        "event_search",
        "compaction",
        "discussion",
        "draft_check",
        "brief",
        "allocation",
        "assistant",
    }
)

# What each task is told before it sees any material; a prompt may serve several tasks.
PROMPT_OF = {task: name for name, prompt in SYSTEM.items() for task in prompt.tasks}
BASIS_OBSERVERS = 4  # ``plan_basis`` observations in flight at once; one more is counted, not asked
RESEARCH_STEPS = ("research", "reading")  # only done where research is a step of its own (opencodex)
PAGES = "pages"  # the page reader (``pagereader.py``), as the MCP server a research run is given
READ_PAGE = f"mcp__{PAGES}__read_page"  # its one tool, as Claude Code names it
DASHBOARD = "dashboard"  # the assistant's tools (``assistant.py``), as the MCP server its run is given
ANSWER_TOOL = "StructuredOutput"  # the tool Claude Code gives a run that must answer to a schema
# Claude Code checks a structured answer against its schema and, when the check fails, has the model
# write the whole answer again in the same conversation: for a full analysis several minutes, spent on
# what is usually a slip of the pen. A run that only has to answer is therefore allowed one attempt. An
# answer that fails the check ends the run and is read here as it stands (``_claude_reply``), put right
# where that guesses nothing (``schemas.mended``), and only then, if need be, asked for again. A run
# that looked things up keeps Claude Code's own retries: starting it again would repeat the lookups.
ONE_ATTEMPT = {"MAX_STRUCTURED_OUTPUT_RETRIES": "1"}
ATTEMPTS = 3  # times an answer is asked for before a task gives up on its structure
REVIEWS = 3  # reviews of one draft at most; each after the first must find fewer problems than the last
SPENT = ("input", "output", "cache_read_input", "cache_creation_input")  # the tokens a message reports
EFFORTS = model_options.EFFORTS
TRIAGE_PARALLEL = 3  # batches of news judged at once
READ_PARALLEL = 3  # pages read at once
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,119}")


def choice_problem(model: str, effort: str = "", harness: str = "codex") -> str | None:
    """Why a model or effort typed into Settings cannot be used; both end up on a command line."""
    if model and not MODEL_ID.fullmatch(model):
        return wording.say("模型名称只能由字母、数字和 . _ - / : [ ] 组成，并以字母或数字开头")
    allowed = model_options.efforts(model, harness)
    if effort and effort not in allowed:
        return wording.say("推理强度只能是 {choices}", choices=" / ".join(allowed))
    return None


TIMEOUT_SECONDS: dict[str, float] = {"fast": 180.0, "deep": 600.0}
RESEARCH_TIMEOUT_SECONDS = 900.0  # a backend that searches and concludes in one go needs minutes
ASSIST_PARALLEL = 2  # conversations with the assistant answered at once
RESEARCH_SECONDS = 360.0  # how long the researcher may look things up before the analyst must conclude
COMPARISON_SECONDS = 180.0
CONSULT_SECONDS = 420.0  # extra time a run gets when advisors are there to be asked
MAX_SEARCHES = 10
MAX_CONTINUATIONS = 4  # times a paused server-side search turn is resumed
RESEARCH_MEMO_REQUEST = (
    "\n\nDraw no conclusion in this step. Search the web as your instructions describe, settle the main "
    "issue, and then output only a research memo: write down one by one the facts you found, each with the "
    "name of its source and the link, and state also what could not be verified."
)
CLAUDE_DEFAULT_MODEL = "claude-opus-5-6"
# Models whose safety classifiers may decline a request and that support a server-side retry.
REFUSAL_FALLBACK_PREFIXES = ("claude-fable-5", "claude-opus-5", "claude-sonnet-5-5")


class LLMError(RuntimeError):
    """A model call failed."""


class LLMTimeout(LLMError, TimeoutError):
    """The local deadline elapsed while waiting for the model."""


class ModelBusy(LLMError):
    """The provider reported overload or throttling."""


class RequestRefused(LLMError):
    """An invalid or policy-refused request must not be rerouted."""


class DraftRejected(LLMError):
    """A reviewed draft cannot be published. This is not a model-channel outage."""


class ReviewConflict(DraftRejected):
    """An independent review found a draft unsafe to publish even after its corrections.

    ``draft`` is the last draft reviewed and ``issues`` what was still found in it, for the reader to
    look at: neither is a plan, and nothing is ever acted on from them."""

    def __init__(
        self, message: str, *, draft: dict[str, Any] | None = None, issues: Iterable[tuple[str, str]] = ()
    ) -> None:
        super().__init__(message)
        self.draft, self.issues = draft, list(issues)


class InvalidStructure(LLMError):
    """The model responded, but its output did not validate."""


class LLMUnavailable(LLMError):
    """The backend cannot work as configured (missing key, expired login, absent binary)."""


def _failure_reason(error: LLMError) -> str:
    if isinstance(error, (RequestRefused, DraftRejected, InvalidStructure)):
        return ""
    if isinstance(error, ModelBusy):
        return "primary_busy"
    return "primary_timeout" if isinstance(error, LLMTimeout) else "primary_failed"


RefreshMaterial = Callable[[], Awaitable[str | None]]


class Job(NamedTuple):
    """One call as a backend sees it."""

    task: str
    model: str  # empty: the backend's own default
    effort: str
    research: bool
    tools: Any = None  # the dashboard's own tools this run may use: a door to them (``assistant.py``)
    counsel: bool = True  # whether this call may put a hard case to the advisors, where its task may at all
    refresh_material: RefreshMaterial | None = None  # fresh evidence before the judgment prompt is sent

    fallback: str = ""
    research_material: str | None = None
    research_system: str = ""
    pinned: bool = False
    fail_fast: bool = False
    seconds: float | None = None

    def label(self, backend: str) -> str:
        return f"{backend}:{self.model or 'default'}" + (f" · {self.effort}" if self.effort else "")

    @property
    def timeout(self) -> float:
        return RESEARCH_TIMEOUT_SECONDS if self.research else TIMEOUT_SECONDS[TASKS[self.task].tier]


# A raw provider response can contain a receipt even if its answer fails validation.
_call_usage: ContextVar[dict[str, Any] | None] = ContextVar("model_call_usage", default=None)
# Where each call is written down when it ends (``Store.add_model_call``); ``LLM._complete`` sets it.
_ledger: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar("model_ledger", default=None)
SPLIT = metering.SPLIT
_batch_timer: ContextVar[asyncio.Timeout | None] = ContextVar("triage_timer", default=None)


@contextlib.asynccontextmanager
async def _batch_budget(seconds: float) -> AsyncIterator[None]:
    """One wall clock for a batch, including any structure correction or switch."""
    timer = asyncio.timeout(seconds)
    token = _batch_timer.set(timer)
    try:
        async with timer:
            yield
    except TimeoutError as error:
        if not timer.expired():
            raise
        raise LLMTimeout(wording.say("新闻初筛已达到本批时间上限")) from error
    finally:
        _batch_timer.reset(token)


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _usage_total(usage: dict[str, Any]) -> int | None:
    if (total := _count(usage.get("tokens"))) is not None:
        return total
    parts = [_count(usage.get(name)) for name in SPLIT]
    known = [part for part in parts if part is not None]
    return sum(known) if known else _count(usage.get("partial_tokens"))


def _written(
    job: Job,
    backend: str,
    fields: dict[str, Any],
    state: str,
    error: str,
    seconds: float,
    ids: dict[str, str],
) -> None:
    """Put one call on the record, and each advisor it consulted as a call of that advisor's model."""
    write = _ledger.get()
    if write is None:
        return
    split = {key: _count(fields.get(key)) for key in SPLIT}
    rows = []
    for said in fields.get("advisors") or ():
        usage = said.get("usage") if isinstance(said.get("usage"), dict) else {}
        own = {key: _count(usage.get(key)) for key in SPLIT}
        rows.append(
            {
                "task": job.task,
                "backend": backend,
                "model": str(said.get("model") or ""),
                "kind": "advisor",
                "state": "failed" if said.get("error") else "ok",
                "error": str(said.get("error") or "")[:300],
                "tokens": _usage_total(usage),
                "conversation": said.get("conversation", ""),
                "effort": said.get("effort", ""),
                "seconds": said.get("seconds"),
                **metering.metadata(usage | said | {"backend": backend}),
                **own,
            }
        )
    rows.insert(
        0,
        {
            "task": job.task,
            "backend": backend,
            "model": job.model or "default",
            "effort": job.effort or "",
            "state": state,
            "error": error[:300],
            "seconds": round(seconds, 3),
            "tokens": _usage_total(fields),
            "model_requests": fields.get("model_requests"),
            "conversation": str(fields.get("conversation") or ""),  # not kept: only to find what served it
            **metering.metadata(fields | {"backend": backend, "fallback": job.fallback}),
            **split,
        },
    )
    for row in rows:
        if row["model"]:
            try:
                write(row | ids)
            except Exception as failure:  # the record must never cost the call its answer
                log.warning("Could not record a model call: %s", type(failure).__name__)


def _request_details(
    fields: dict[str, Any],
    system: str,
    schema: dict | None,
    tools: list,
    *,
    search: bool = False,
    attachments: bool = False,
    verbosity: str = "",
) -> None:
    fields.update(
        prompt_hash=metering.fingerprint(system),
        schema_hash=metering.fingerprint(schema),
        tools_hash=metering.fingerprint([search, *tools]),
        search=search,
        attachments=attachments,
        verbosity=verbosity,
    )


@contextlib.contextmanager
def _model_call(job: Job, backend: str) -> Iterator[dict[str, Any]]:
    ids = call_ids()
    judgment = job.task in ("analysis", "review") and job.counsel
    # Some CLI backends research and judge within one opaque process.
    phase = stage("judgment", combined_research=job.research) if judgment else contextlib.nullcontext()
    with (
        phase,
        stage(
            "model_call", backend=backend, task=job.task, model=job.model, effort=job.effort, tokens=None
        ) as fields,
    ):
        if job.task == "reading":
            fields["page_hash"] = metering.page_hash.get()
        token = _call_usage.set(fields)
        started, state, error = time.monotonic(), "ok", ""
        try:
            yield fields
        except BaseException as failure:
            state = "timeout" if isinstance(failure, TimeoutError) else failed_state(failure)
            error = str(failure) or type(failure).__name__
            timer = _batch_timer.get()
            if isinstance(failure, asyncio.CancelledError) and timer and timer.expired():
                state, error = "timeout", wording.say("新闻初筛已达到本批时间上限")
            raise
        finally:
            _call_usage.reset(token)
            if state == "ok" and fields.get("state") in ("failed", "timeout"):
                state = fields["state"]  # a step that failed and handed back what it had
            _written(job, backend, fields, state, error, time.monotonic() - started, ids)


class Reply(NamedTuple):
    text: str
    searches: tuple[str, ...] = ()  # web queries the model ran, when the backend can tell
    tokens: int = 0  # everything the call read and wrote, when the backend reports it
    memo: str = ""  # research handed to the answering model, kept so a retry need not redo it
    researcher: str = ""  # the model that did that research, when it was not the one answering
    advice: tuple[dict[str, str], ...] = ()  # advisors consulted: who, the question put, the opinion given
    memo_at: str = ""  # when a completed investigation handed back its memo
    pages_read: tuple[str, ...] = ()
    research_state: str = ""
    assignment: str = ""  # actual fallback writer, also used for same-model corrections
    retry_reason: str = ""  # a failed research run can still leave partial evidence
    page_checks: tuple[dict[str, str], ...] = ()  # the memo's quotations held against their pages


class Receipt(NamedTuple):
    """How an answer was produced; stored next to it so a reader can see what a judgment cost."""

    model: str
    searches: tuple[str, ...]
    seconds: float
    tokens: int
    researcher: str = ""
    advice: tuple[dict[str, str], ...] = ()
    memo: str = ""  # the research the answering model was handed, when another run did the reading
    memo_at: str = ""
    pages_read: tuple[str, ...] = ()
    draft_verified: bool = False
    research_state: str = ""
    page_checks: tuple[dict[str, str], ...] = ()


# Account-specific rules return measured facts and any definite refusals for this draft.
DraftCheck = Callable[[Analysis], Awaitable[tuple[dict[str, Any], list[str]]]]


def _review_issues(
    review: DraftReview,
    refusals: list[str],
    *,
    codes: list[str] | None = None,
    counts: dict[str, int] | None = None,
) -> list[tuple[str, str]]:
    """Count a step and its precise refusal once. Keep quotations, other steps and other conflicts."""
    seen: set[tuple[str, str, str]] = set()
    issues: list[tuple[str, str]] = []

    def include(part: str, problem: str, code: str, event: str = "") -> None:
        # The account check prefixes each constraint with its step. Preserve numbers and step ids.
        normalized = re.sub(r"\s*[:：]\s*", ":", problem.strip())
        key = part, event.strip(), re.sub(r"\s+", " ", normalized).rstrip("。.；;")
        if key not in seen:
            seen.add(key)
            issues.append((part, problem))
            if counts is not None:
                counts[code] = counts.get(code, 0) + 1

    for index, refusal in enumerate(refusals):
        code = codes[index] if codes and index < len(codes) else "rule"
        part = code.removeprefix("quote_") if code in {"quote_judgment", "quote_horizon"} else "plan"
        include("horizon" if code == "event_shock" else part, refusal, code)
    for issue in review.issues:
        code = "boundary" if issue.boundary_event else "review_" + issue.part
        include(issue.part, issue.problem, code, issue.boundary_event or "")
    return issues


class ReusedResearch(NamedTuple):
    memo: str
    hours: float


class Backend(Protocol):
    name: str
    can_research: bool
    can_use_tools: bool = False  # whether a run can be given tools of the dashboard's own

    async def assign(self, task: str) -> tuple[str, str]:
        """The model and effort this backend uses for ``task``."""
        ...

    async def complete(self, system: str, user: str, schema: dict[str, Any], job: Job) -> Reply: ...


class TwoModels:
    """A backend configured with a quick model and a thorough one rather than a model per task."""

    fast_model: str
    deep_model: str

    async def assign(self, task: str) -> tuple[str, str]:
        deep = TASKS[task].tier == "deep"
        return (self.deep_model if deep else self.fast_model), ("high" if deep else "low")


class AnthropicBackend(TwoModels):
    name = "anthropic"
    can_research = True

    def __init__(self, fast_model: str, deep_model: str, api_key: str = "") -> None:
        self.fast_model = fast_model or CLAUDE_DEFAULT_MODEL
        self.deep_model = deep_model or CLAUDE_DEFAULT_MODEL
        self._api_key = api_key
        self._client: anthropic.AsyncAnthropic | None = None

    def _connect(self) -> anthropic.AsyncAnthropic:
        if self._client is None:
            try:
                # With no explicit key the SDK resolves ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / a profile.
                self._client = (
                    anthropic.AsyncAnthropic(api_key=self._api_key)
                    if self._api_key
                    else anthropic.AsyncAnthropic()
                )
            except anthropic.AnthropicError as error:
                raise LLMUnavailable(wording.say("未找到 Claude API 凭证：{error}", error=error)) from error
        return self._client

    async def _send(self, request: dict[str, Any]) -> Any:
        client, model = self._connect(), request["model"]
        fields = _call_usage.get()
        if fields is not None:
            _request_details(
                fields,
                request["system"],
                request["output_config"].get("format"),
                request.get("tools", []),
                search=bool(request.get("tools")),
            )
        try:
            if model.startswith(REFUSAL_FALLBACK_PREFIXES):
                response = await client.beta.messages.create(
                    **request, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
                )
            else:
                response = await client.messages.create(**request)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
            raise LLMUnavailable(
                wording.say("Claude API 凭证无效：{message}", message=error.message)
            ) from error
        except anthropic.NotFoundError as error:
            raise LLMUnavailable(wording.say("Claude API 找不到模型 {model}", model=model)) from error
        except anthropic.RateLimitError as error:
            raise LLMError(wording.say("Claude API 触发限流，稍后会自动重试")) from error
        except anthropic.APIStatusError as error:
            answered = wording.say(
                "Claude API 返回 {status}：{message}", status=error.status_code, message=error.message
            )
            raise LLMError(answered) from error
        except anthropic.APITimeoutError as error:
            raise LLMTimeout(wording.say("无法连接 Claude API")) from error
        except anthropic.APIConnectionError as error:
            raise LLMError(wording.say("无法连接 Claude API")) from error
        fields = _call_usage.get()
        if fields is not None:
            usage = response.usage
            fields["served_model"] = getattr(response, "model", "")
            fields["input_tokens"] = usage.input_tokens
            fields["output_tokens"] = usage.output_tokens
            fields["cache_read_tokens"] = getattr(usage, "cache_read_input_tokens", None)
            fields["cache_write_tokens"] = getattr(usage, "cache_creation_input_tokens", None)
            fields["cache_write_1h_tokens"] = getattr(
                getattr(usage, "cache_creation", None), "ephemeral_1h_input_tokens", None
            )
            fields["tokens"] = sum(
                fields[key] or 0
                for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
            )
        if response.stop_reason == "refusal":
            raise LLMError(wording.say("模型拒绝了这次请求"))
        if response.stop_reason == "max_tokens":
            raise LLMError(wording.say("模型输出被截断"))
        return response

    async def _research(self, system: str, user: str, model: str) -> tuple[str, tuple[str, ...]]:
        """A first pass with the server-side web search tool: the model's notes, and its queries."""
        question = {"role": "user", "content": user + RESEARCH_MEMO_REQUEST}
        request: dict[str, Any] = {
            "model": model,
            "max_tokens": 8000,
            "system": system,
            "cache_control": {"type": "ephemeral"},
            "messages": [question],
            "tools": [{"type": "web_search_20260209", "name": "web_search", "max_uses": MAX_SEARCHES}],
            "output_config": {"effort": "high"},
        }
        notes: list[str] = []
        queries: list[str] = []
        for _ in range(MAX_CONTINUATIONS + 1):
            with _model_call(Job("research", model, "high", True), self.name):
                response = await self._send(request)
            for block in response.content:
                if block.type == "text":
                    notes.append(block.text)
                elif block.type == "server_tool_use" and block.name == "web_search":
                    queries.append(str(block.input.get("query", "")))
            if response.stop_reason != "pause_turn":
                break
            # A paused server-tool turn resumes when its own output is sent back unchanged.
            request["messages"] = [question, {"role": "assistant", "content": response.content}]
        return "".join(notes).strip(), tuple(query for query in queries if query)

    async def complete(self, system: str, user: str, schema: dict[str, Any], job: Job) -> Reply:
        searches: tuple[str, ...] = ()
        memo = ""  # handed back with the answer, so that a retry or a later part of it need not search again
        if job.research:
            with stage("research", model=job.model, effort="high"):
                material = job.research_material if job.research_material is not None else user
                notes, searches = await self._research(job.research_system or system, material, job.model)
            memo = (
                "\n\nWhat follows is the memo of the web research you have just done. "
                f"Complete the analysis with it:\n{notes}"
            )
        with _model_call(job._replace(research=False), self.name):
            response = await self._send(
                {
                    "model": job.model,
                    "max_tokens": 16000,
                    "system": system,
                    "cache_control": {"type": "ephemeral"},  # the system prompt is identical on every call
                    "messages": [{"role": "user", "content": user + memo}],
                    "output_config": {
                        "effort": job.effort,
                        "format": {"type": "json_schema", "schema": schema},
                    },
                }
            )
        usage = response.usage
        return Reply(
            next((block.text for block in response.content if block.type == "text"), ""),
            searches,
            usage.input_tokens + usage.output_tokens,
            memo,
        )


class OpenAICompatibleBackend(TwoModels):
    """Chat Completions in JSON mode: the one dialect DeepSeek, OpenAI, OpenRouter and local servers share."""

    name = "openai"
    can_research = False  # chat completions has no search tool the vendors agree on

    def __init__(self, fast_model: str, deep_model: str, api_key: str, base_url: str) -> None:
        self.fast_model, self.deep_model = fast_model or deep_model, deep_model or fast_model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(300.0, connect=15.0), headers={"Authorization": f"Bearer {api_key}"}
        )

    async def complete(self, system: str, user: str, schema: dict[str, Any], job: Job) -> Reply:
        model = job.model
        if not model:
            raise LLMUnavailable(wording.say("使用 OpenAI 兼容接口时需要在设置中填写模型名称"))
        contract = "Output one JSON object only. Its structure must conform to this JSON Schema:\n"
        contract += json.dumps(schema, ensure_ascii=False)
        payload = {
            "model": model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": f"{system}\n\n{contract}"},
                {"role": "user", "content": user},
            ],
        }
        try:
            response = await self._client.post(self._url, json=payload)
        except httpx.TimeoutException as error:
            raise LLMTimeout(wording.say("无法连接模型接口（{kind}）", kind=type(error).__name__)) from error
        except httpx.HTTPError as error:
            raise LLMError(wording.say("无法连接模型接口（{kind}）", kind=type(error).__name__)) from error
        if response.status_code in (401, 403, 404):
            raise LLMUnavailable(
                wording.say(
                    "模型接口拒绝访问（HTTP {status}），请检查密钥、地址与模型名称",
                    status=response.status_code,
                )
            )
        if response.status_code >= 400:
            raise LLMError(
                wording.say(
                    "模型接口返回 HTTP {status}：{text}",
                    status=response.status_code,
                    text=response.text[:200],
                )
            )
        try:
            result = response.json()
            fields = _call_usage.get()
            usage = result.get("usage")
            if fields is not None and isinstance(usage, dict):
                fields.update(metering.openai_usage(usage, chat=True))
                fields["served_model"] = result.get("model")
            return Reply(result["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, ValueError) as error:
            raise LLMError(wording.say("模型接口返回了无法识别的响应")) from error


class CliBackend(TwoModels):
    """Drive a logged-in ``claude`` or ``codex`` binary; each call is one short-lived process."""

    can_research = True  # both tools carry their own web search

    def __init__(self, program: str, fast_model: str, deep_model: str) -> None:
        self.name = program
        self.fast_model, self.deep_model = fast_model, deep_model  # empty = the CLI's own default
        self._binary = shutil.which(program)

    async def complete(self, system: str, user: str, schema: dict[str, Any], job: Job) -> Reply:
        if not self._binary:
            raise LLMUnavailable(wording.say("未找到 {program} 命令", program=self.name))
        with tempfile.TemporaryDirectory(prefix="advisor-llm-") as workdir:
            if self.name == "codex":
                return await self._codex(Path(workdir), system, user, schema, job)
            return await self._claude(workdir, system, user, schema, job)

    async def _codex(self, workdir: Path, system: str, user: str, schema: dict[str, Any], job: Job) -> Reply:
        (workdir / "schema.json").write_text(json.dumps(schema, ensure_ascii=False))
        command = [
            self._binary,
            "exec",
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "--color",
            "never",
            "-c",
            f'model_reasoning_effort="{job.effort}"',
            "-c",
            f'web_search="{"live" if job.research else "disabled"}"',
            "--json",  # the event stream is how we learn which searches were actually run
            "--output-schema",
            "schema.json",
            "--output-last-message",
            "answer.json",
        ]
        command += ["--model", job.model] if job.model else []
        code, stdout, stderr = await _run(
            [*command, "-"], f"{system}\n\n{_manner(job.research)}\n\n{user}", workdir, job.timeout
        )
        answer = workdir / "answer.json"
        searches = _codex_searches(stdout)
        if code is None:
            raise LLMTimeout(wording.say("codex 调用超时"))
        if code != 0 or not answer.exists():
            raise LLMError(wording.say("codex 调用失败：{detail}", detail=_last_lines(stderr)))
        return Reply(answer.read_text(), searches)

    async def _claude(self, workdir: str, system: str, user: str, schema: dict[str, Any], job: Job) -> Reply:
        live = listening()
        command = [self._binary, *_claude_arguments(system, schema, job, live=live, workdir=workdir)]
        heard = _Narrator().hear if live else None
        setting = None if job.research else os.environ | ONE_ATTEMPT
        code, stdout, stderr = await _run(command, user, workdir, job.timeout, setting, heard)
        return _claude_reply(stdout, stderr, code, job.model or "claude")


class OpencodexBackend:
    """Any model the opencodex proxy serves, driven by an agent harness, with a model chosen per task.

    The harness is Codex (``codexrun.py``, the default) or Claude Code (``harness="claude"``), each
    under a home of its own (``codex_home``; ``CLAUDE_CONFIG_DIR``), pointed at the proxy with the
    placeholder credential opencodex expects on loopback: the reader's own login, settings, hooks and
    plugins play no part, and opencodex's accounts do the authenticating. Under Codex the advisors are
    a tool of ours (``consult.py``); under Claude Code they are its subagents.
    """

    name = "opencodex"
    can_research = True
    can_use_tools = True

    def __init__(
        self,
        instance: Opencodex,
        choices: dict[str, dict[str, str]],
        profile: Path,
        counsel: dict[str, Any] | None = None,
        wording: Callable[[str], str] = lambda name: SYSTEM[name].text,
        pages: Callable[[], Any] = lambda: None,
        policy: Callable = lambda: tuning.DEFAULTS,
        harness: str = "codex",
        codex_home: Path | None = None,
        fallbacks: dict[str, str] | None = None,
        fallback_efforts: dict[str, str] | None = None,
    ) -> None:
        self._instance = instance
        self._heads: dict[str, str] = {}
        self._choices = choices
        self.fallbacks = fallbacks or {}
        self.fallback_efforts = fallback_efforts or {}
        self._profile = profile
        self.harness = harness if harness in HARNESSES else "codex"
        self._codex_home = codex_home or profile.parent / "codex"
        self._counsel = counsel or {"enabled": False, "models": [], "effort": ""}
        self._wording = wording  # the prompt of a given name, as it stands when a call is made
        self._pages = pages
        self._policy = policy  # what reads web pages for a research run (``pagereader.py``), if anything

    async def _on_offer(self) -> tuple[list[str], dict[str, str]]:
        try:
            covered, self._heads = on_offer(await self._instance.models())
            return covered, self._heads
        except OpencodexError as error:
            raise LLMUnavailable(str(error)) from error

    def head(self, model: str) -> str:
        return _head(model, self._heads)

    async def counsel(self) -> dict[str, Any]:
        """The advisors a task may put a hard case to, as chosen in Settings or by us.

        Under Codex an advisor is asked by our own tool (``consult.py``), in a request of its own
        outside the run's session, so it may be a combo - its standard tier or its ``--fast`` one,
        as the reader chose. Under Claude Code an advisor is a subagent of the run and shares its
        session, where opencodex follows one chain: after an advisor's the judge's own could not go
        on (it answers 409, and the advice already paid for is lost). There a chain named as an
        advisor is the model it begins with.
        """
        covered, heads = await self._on_offer()
        suggested = strongest(covered)
        named = [model for model in self._counsel["models"] if model and not choice_problem(model)]
        combos = self.harness != "claude"
        chosen = list(dict.fromkeys(named if combos else (_head(model, heads) for model in named)))
        models = chosen or suggested
        allowed = [
            level
            for level in ("none", *EFFORTS)
            if all(
                level in model_options.efforts(_head(name, heads), self.harness) for name in (models or [""])
            )
        ]
        effort = self._counsel["effort"] if self._counsel["effort"] in allowed else "high"
        return {
            "enabled": bool(self._counsel["enabled"]),
            "models": models,
            "efforts": allowed,
            "suggested": suggested,
            "combos": combos,
            "effort": effort,
            "when": consult_when(self._counsel.get("when")),
        }

    async def recommend(self, task: str) -> tuple[str, str]:
        """What the task gets when Settings leaves the choice to us."""
        covered, _ = await self._on_offer()
        model, _ = _automatic(covered, task)
        return model, model_options.supported_effort(model, self.harness, recommended_effort(task, model))

    async def resolve(self, task: str, *, planning: bool = False) -> tuple[str, str, str]:
        """Resolve the request once, preserving the reason for any automatic fallback."""
        chosen = self._choices.get(task, {})
        model, effort = chosen.get("model") or "", chosen.get("effort") or TASKS[task].effort
        fallback = ""
        if choice_problem(model) or (effort and effort not in ("none", *EFFORTS)):
            model, effort, fallback = "", TASKS[task].effort, "unavailable"
        if model:
            # A manual route still works during a catalogue outage. Use its underlying model
            # for parameter checks when the proxy knows it, including aliases named by the reader.
            if model.startswith("combo/"):
                with contextlib.suppress(LLMUnavailable):
                    await self._on_offer()
            actual = self.head(model)
        else:
            covered, _ = await self._on_offer()
            actual, reason = _automatic(covered, task)
            model, fallback = actual, fallback or reason
        if not chosen.get("effort") or fallback == "unavailable":
            effort = recommended_effort(task, actual)
        # Only the measured plan writer uses a lighter default. Respect an explicit effort
        # across the entire draft, and resolve repairs to the same writer as the first pass.
        if (
            planning
            and task in ("analysis", "review")
            and self.harness == "codex"
            and not chosen.get("effort")
            and model_options.family(actual) == "gpt-6.3-astra"
        ):
            effort = "medium"
        supported = model_options.supported_effort(actual, self.harness, effort)
        return model, supported, fallback or ("effort" if effort != supported else "")

    async def assign(self, task: str) -> tuple[str, str]:
        model, effort, _ = await self.resolve(task)
        return model, effort

    async def standby(self, job: Job) -> Job | None:
        """Resolve against the current catalogue. A changed combo cannot silently lose isolation."""
        chosen = self.fallbacks.get(job.task)
        if not chosen or job.pinned:
            return None
        try:
            rows = await self._instance.models()
        except OpencodexError:
            return None
        if self.fallbacks.get(job.task) != chosen:
            return None
        backup = backup_model(job.task, job.model, chosen, rows)
        if not backup or fallback_problem(job.model, backup, rows):
            return None
        _, heads = on_offer(rows)
        self._heads = heads
        effort = self.backup_effort(job.task, backup, job.effort)
        return job._replace(model=backup, effort=effort, pinned=True, fail_fast=True)

    def backup_effort(self, task: str, backup: str, primary_effort: str) -> str:
        """Explicit backups without their own override retain the original per-step behaviour."""
        default = (
            recommended_effort(task, self.head(backup))
            if self.fallbacks.get(task) == AUTO_BACKUP
            else primary_effort
        )
        requested = self.fallback_efforts.get(task) or default
        return model_options.supported_effort(self.head(backup), self.harness, requested)

    async def _attempt(self, job: Job, ask: Callable[[Job], Awaitable[Reply]]) -> Reply:
        """One logical step, with at most one serial switch. Never restart a completed research step."""
        backup = await self.standby(job)
        primary = job._replace(fail_fast=job.task == "triage" or bool(backup) or job.fail_fast)
        if job.task == "triage":
            seconds = self._policy()["triage_seconds"]
            primary = primary._replace(seconds=seconds * 2 / 3 if backup else seconds)
        partial = None
        try:
            partial = await ask(primary)
        except LLMError as error:
            reason = _failure_reason(error)
            if not backup or not reason or await self.standby(job) != backup:
                raise
        else:
            reason = partial.retry_reason
            if not backup or not reason or await self.standby(job) != backup:
                return partial
        tell("stage", wording.say("主模型执行失败，改用备用模型 {model}", model=backup.model))
        try:
            reply = await ask(backup._replace(fallback=reason))
        except LLMError:
            if partial is not None:
                return partial
            raise
        if partial is not None:
            # A second failure with no evidence must not discard an interrupted first search.
            if reply.research_state == "failed" and partial.research_state == "interrupted":
                return partial._replace(tokens=partial.tokens + reply.tokens)
            reply = reply._replace(tokens=partial.tokens + reply.tokens)
        return reply._replace(assignment=backup.label(self.name))

    async def complete(self, system: str, user: str, schema: dict[str, Any], job: Job) -> Reply:
        codex = self.harness == "codex"
        binary = "" if codex else shutil.which("claude")
        if codex and not codexrun.available():
            raise LLMUnavailable(self._instance.missing("Codex CLI"))
        if not codex and not binary:
            raise LLMUnavailable(
                wording.say("未找到 claude 命令：经 opencodex 调用模型需要先安装 Claude Code 命令行")
            )
        if not job.model:
            raise LLMUnavailable(
                wording.say("opencodex 里还没有可用的模型，请先在它的管理界面接入账号或订阅")
            )
        try:
            base_url = await self._instance.ensure()
        except OpencodexError as error:
            raise LLMUnavailable(str(error)) from error
        (self._codex_home if codex else self._profile).mkdir(parents=True, exist_ok=True)
        page_model = "" if codex else (await self.assign("reading"))[0]
        # A Claude Code session this service was started from must not lend its login or model.
        environment = {
            key: value
            for key, value in codexrun.model_environment().items()
            if not key.startswith(("ANTHROPIC_", "CLAUDE"))
        } | {
            "ANTHROPIC_BASE_URL": base_url,
            "ANTHROPIC_AUTH_TOKEN": PROXY_TOKEN,
            "CLAUDE_CONFIG_DIR": str(self._profile),
            # Claude Code's "small, fast model", for its own housekeeping and its own page tool.
            "ANTHROPIC_SMALL_FAST_MODEL": page_model or job.model,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": page_model or job.model,
            # An advisor answers within the turn that asked, not as a notification some time later.
            "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        }

        async def run(
            prompt: str,
            role: str,
            answer: dict[str, Any],
            step: Job,
            seconds: float,
            agents: Any = None,
            door: Any = None,  # the page reader's door for this run: where it is, and the key that opens it
        ) -> Any:
            with tempfile.TemporaryDirectory(prefix="advisor-llm-") as workdir:
                live = listening()  # somebody is following this work: the model speaks as it writes
                pages, own = door and door.server, step.tools
                prompt, attachment = evidence.attach(prompt, workdir, self._policy())
                fields = _call_usage.get()
                if fields is not None:
                    specs = list(getattr(own, "specs", []))
                    if pages:
                        from .pagereader import SPEC

                        specs.append(SPEC)
                    if agents:
                        panel = {name: spec["model"] for name, spec in agents.items()}
                        specs.append(consult.spec(panel) if codex else agents)
                    if attachment:
                        specs.extend(
                            tool for tool in evidence.TOOLS if tool["name"] in attachment.get("tools", ())
                        )
                    _request_details(
                        fields,
                        role,
                        answer,
                        specs,
                        search=step.research,
                        attachments=bool(attachment),
                        verbosity=model_options.verbosity(step.task, self.head(step.model), self.harness),
                    )
                researching = step.research and not own
                doing = wording.say(TASKS["research"].label) if researching else wording.say("作答")
                tell("call", doing, model=step.model)
                try:
                    if codex:
                        return await self._codex_run(
                            base_url,
                            workdir,
                            prompt,
                            role,
                            answer,
                            step,
                            seconds,
                            agents,
                            door,
                            attachment,
                            live,
                        )
                    command = [
                        binary,
                        *_claude_arguments(
                            role, answer, step, agents, pages, live, attachment=attachment, workdir=workdir
                        ),
                    ]
                    setting = (
                        environment
                        | (door.environment if door else {})
                        | (own.environment if own else {})
                        | ({} if step.research or own else ONE_ATTEMPT)
                    )
                    names = {name: spec["model"] for name, spec in (agents or {}).items()}
                    heard = _Narrator(names).hear if live else None
                    return await _run(command, prompt, workdir, seconds, setting, heard)
                finally:
                    fields = _call_usage.get()
                    if attachment and fields is not None:
                        fields["evidence_reads"] = None  # server startup/receipt not observed
                        with contextlib.suppress(OSError, ValueError):
                            lines = (Path(workdir) / evidence.READ_LOG).read_text(encoding="utf-8")
                            fields["evidence_reads"] = [json.loads(line) for line in lines.splitlines()]

        # A tool-using assistant looks things up and answers in the same run. Research for the
        # analyst remains a separate run so its deadline cannot consume the judgment's time.
        research = Reply("")
        direct_search = job.task in {"comparison", "checkpoint_source"}
        if job.tools is None and job.research and not direct_search:
            with stage("research") as fields:
                material = job.research_material if job.research_material is not None else user
                research = await self._investigate(run, material, fields, job.research_system)
        verdict = job if job.tools is not None or direct_search else job._replace(research=False)

        async def material() -> str:
            # Read-once updates consumed by a failed attempt are still part of the next prompt.
            nonlocal user
            if job.refresh_material is not None and (fresh := await job.refresh_material()) is not None:
                user = fresh
            return user + research.memo

        async def answer(step: Job) -> Reply:
            return await self._answer_once(run, material, system, schema, step, research, direct_search)

        return await self._attempt(verdict, answer)

    async def _answer_once(
        self,
        run: Any,
        material: Callable[[], Awaitable[str]],
        system: str,
        schema: dict[str, Any],
        verdict: Job,
        research: Reply,
        direct_search: bool,
    ) -> Reply:
        # Asking is optional, and a model may never serve as its own advisor.
        counsel, heads = {"enabled": False}, {}
        if TASKS[verdict.task].advised and verdict.counsel and self._counsel["enabled"]:
            try:
                counsel, heads = await self.counsel(), (await self._on_offer())[1]
            except LLMUnavailable:
                tell("stage", wording.say("暂时无法读取顾问名单，继续作答"))

        def itself(name: str) -> str:
            """A priority suffix still names the same model, and so does a chain that begins with it."""
            return model_options.family(_head(name, heads))

        panel = {
            "advisor-" + re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-"): model
            for model in sorted(counsel["models"] if counsel["enabled"] else [])
            if itself(model) != itself(verdict.model)
        }
        # How readily to ask is the reader's choice for a judgment about a stock; any other task
        # that may consult keeps it for hard cases.
        when = consult_when(counsel.get("when"), verdict.task)
        agents = {
            name: {
                "description": (
                    f"A senior advisor ({model}). When to consult is in the system prompt, "
                    "under “About advisors”."
                ),
                "prompt": f"{self._wording('advisor')}\n\n{advisor_note()}",
                "model": model,
                "effort": counsel["effort"],
                "tools": [],
                "disallowedTools": ["mcp__*"],
            }
            for name, model in panel.items()
        }
        roster = ", ".join(f"{name} ({model})" for name, model in panel.items())
        pages = self._pages() if verdict.research else None
        page_session = (
            pages.session(excerpts=True)
            if pages and direct_search
            else (pages.session() if pages else contextlib.nullcontext())
        )
        # The page reader stays available for exactly as long as the answer is in flight.
        prompt = await material()
        policy = self._policy()
        if verdict.task == "triage":
            seconds = verdict.seconds or policy["triage_seconds"]
            timer = _batch_timer.get()
            if timer and (deadline := timer.when()) is not None:
                seconds = min(seconds, max(0.0, deadline - asyncio.get_running_loop().time()))
        elif direct_search and verdict.research:
            seconds = policy["comparison_seconds"]
        else:
            seconds = policy["web_job_seconds" if verdict.research else f"{TASKS[verdict.task].tier}_seconds"]
            if agents:
                seconds += policy["consult_seconds"]
        with _model_call(verdict, self.name):
            async with page_session as door:
                ran = await run(
                    prompt,
                    system + consult_note(roster, when, self.harness) if agents else system,
                    schema,
                    verdict,
                    seconds,
                    agents,
                    door=door,
                )
            reply = _reply_of(ran, verdict.model)
        return reply._replace(
            searches=reply.searches if verdict.tools is not None or direct_search else research.searches,
            tokens=reply.tokens + research.tokens + (door.tokens if door else 0),
            memo=research.memo,
            memo_at=research.memo_at,
            page_checks=research.page_checks,
            research_state=research.research_state,
            researcher=research.researcher,
            pages_read=tuple(sorted(door.pages_read)) if direct_search and door else (),
            advice=tuple(
                {**opinion, "advisor": panel[opinion["advisor"]]}
                for opinion in reply.advice
                if opinion["advisor"] in panel
            ),
        )

    async def _investigate(self, run: Any, user: str, fields: dict[str, Any], system: str) -> Reply:
        """Let the research model look things up for a bounded time, and word what it found as a memo.

        A run cut short by the clock still counts: whatever its searches had brought back is handed
        on as it is, so the time already spent is not thrown away. Pages are read by the dashboard's
        own page reader, whose door stays open for exactly as long as the run lasts.
        """
        model, effort, fallback = await self.resolve("research")
        step = Job("research", model, effort, True, fallback=fallback)

        async def search(attempt: Job) -> Reply:
            return await self._search_once(run, user, system, attempt)

        result = await self._attempt(step, search)
        used, _, level = result.researcher.partition(" · ")
        fields.update(model=used, effort=level)
        if result.research_state != "complete":
            fields["state"] = "timeout" if result.retry_reason == "primary_timeout" else "failed"
        return result

    async def _search_once(self, run: Any, user: str, system: str, step: Job) -> Reply:
        model, effort = step.model, step.effort
        retry_reason = ""
        brief = prompts.research_brief(self._policy()["searches"])
        pages = self._pages()
        with _model_call(step, self.name) as usage:
            async with pages.session() if pages else contextlib.nullcontext() as door:
                ran = await run(
                    f"{user}\n\n{brief}",
                    system or self._wording("research"),
                    strict_schema(Memo),
                    step,
                    self._policy()["research_seconds"],
                    door=door,
                )
            # Page-reading usage is separate from the researcher's own usage.
            reading = door.tokens if door else 0
            lookups = _lookups_of(ran)
            searches = tuple(dict.fromkeys(lookup["what"] for lookup in lookups if not lookup["who"]))
            memo_at = ""
            page_checks: tuple[dict[str, str], ...] = ()
            try:
                reply = _reply_of(ran, model)
                validated = Memo.model_validate_json(_json_text(reply.text))
                found, tokens, state = validated.model_dump_json(), reply.tokens + reading, "complete"
                if searches:
                    memo_at = iso(utcnow())
                if door:
                    from .pagereader import checked

                    page_checks = await asyncio.to_thread(checked, door, validated.findings)
            except LLMUnavailable:
                raise
            except (LLMError, ValidationError) as error:
                if isinstance(error, LLMError):
                    retry_reason = _failure_reason(error)
                usage["state"] = "timeout" if isinstance(error, TimeoutError) else "failed"
                if isinstance(error, ValidationError):
                    problem = "the memo did not have the structure required"
                elif isinstance(error, TimeoutError):
                    problem = "it ran out of time"
                else:
                    problem = "the model call failed"
                found, tokens = _gathered(lookups), reading + (_usage_total(usage) or 0)
                if isinstance(ran, codexrun.Ran) and ran.written.strip():
                    # Codex's searches bring nothing back that we can see: what the researcher had
                    # written down of what it found is the closest thing to it.
                    kept = ran.written.strip()[-6000:]
                    label = "[What the researcher had written before it was cut short]"
                    found = f"{found}\n\n{label}\n{kept}".strip()
                state = "interrupted" if found else "failed"
                memo = prompts.memo_note(state, found, error=problem)
            else:
                memo = prompts.memo_note(state, found)
        return Reply(
            "",
            searches,
            tokens,
            memo,
            f"{model} · {effort}" if effort else model,
            memo_at=memo_at,
            research_state=state,
            retry_reason=retry_reason,
            page_checks=page_checks,
        )

    async def _codex_run(
        self,
        base_url: str,
        workdir: str,
        prompt: str,
        system: str,
        answer: dict[str, Any],
        step: Job,
        seconds: float,
        agents: dict[str, Any] | None,
        door: Any,
        attachment: dict[str, Any] | None,
        live: bool,
    ) -> codexrun.Ran:
        """One run under Codex, with the same tools a Claude Code run of the same step would have."""
        own = step.tools
        servers: dict[str, dict[str, Any]] = {}
        if step.research and door:
            servers[PAGES] = door.server
        if own:
            servers[DASHBOARD] = own.server | {"tools": sorted(own.names)}
        if attachment:
            servers[evidence.SERVER] = attachment
        panel = {name: spec["model"] for name, spec in (agents or {}).items()}
        if agents:
            first = next(iter(agents.values()))
            servers[consult.SERVER] = consult.prepare(
                workdir,
                base_url=base_url,
                token=PROXY_TOKEN,
                panel=panel,
                heads={route: self.head(route) for route in panel.values()},
                prompt=first["prompt"],
                effort=first["effort"],
                seconds=self._policy()["consult_seconds"],
            )

        def with_advice(result: codexrun.Ran) -> codexrun.Ran:
            return result._replace(advice=tuple(consult.opinions(workdir))) if agents else result

        listed = getattr(self._instance, "codex_catalog", None)
        ran = await codexrun.turn(
            base_url=base_url,
            token=PROXY_TOKEN,
            home=self._codex_home,
            catalog_file=codexrun.catalog(listed, self._codex_home / codexrun.CATALOG),
            model=step.model,
            effort=step.effort,
            verbosity=model_options.verbosity(step.task, self.head(step.model), self.harness),
            system=system,
            prompt=prompt,
            schema=answer,
            research=step.research,
            mcp=servers,
            extra_environment=(door.environment if door else {}) | (own.environment if own else {}),
            workdir=workdir,
            seconds=seconds,
            live=live,
            advisors=panel,
            fail_fast=step.fail_fast,
            on_cancel=lambda partial: _codex_usage(with_advice(partial)),
        )
        return with_advice(ran)


async def _run(
    command: list[str],
    stdin_text: str,
    workdir: str | Path,
    seconds: float,
    environment: dict[str, str] | None = None,
    heard: Callable[[str], None] | None = None,
) -> tuple[int | None, str, str]:
    """Run one command; the exit code is ``None`` when it had to be stopped at the time limit.

    Output is collected as it arrives, so what a stopped process had already said is still returned.
    ``heard`` is given each line of it the moment the line is complete.
    """
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(workdir),
            env=environment,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as error:  # the binary is gone, or its arguments (a very long prompt) do not fit
        cannot = wording.say(
            "无法启动 {program}：{error}", program=Path(command[0]).name, error=error.strerror or error
        )
        raise LLMError(cannot) from error
    assert process.stdin and process.stdout and process.stderr

    async def feed() -> None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            process.stdin.write(stdin_text.encode())
            await process.stdin.drain()
        process.stdin.close()

    async def listen() -> bytes:
        output, unfinished = [], b""
        while chunk := await process.stdout.read(65536):  # by the chunk: a line may be of any length
            output.append(chunk)
            if heard is None:
                continue
            *lines, unfinished = (unfinished + chunk).split(b"\n")
            for line in lines:
                try:
                    heard(line.decode(errors="replace"))
                except Exception:  # what a run says on the way is a courtesy, never its failure
                    log.debug("a line of a model run could not be passed on", exc_info=True)
        return b"".join(output)

    said = asyncio.gather(feed(), listen(), process.stderr.read())
    in_time = True
    try:
        await asyncio.wait_for(process.wait(), seconds)
    except TimeoutError:
        in_time = False
    finally:  # also when the service is shutting down: never leave a model call running on its own
        if process.returncode is None:
            process.kill()
            await process.wait()
    _, stdout, stderr = await said
    code = (process.returncode or 0) if in_time else None
    return code, stdout.decode(errors="replace"), stderr.decode(errors="replace")


def _manner(research: bool) -> str:
    return (
        "Before you conclude, search the web to check, and put your effort into the main issue: three to "
        "five searches and a close reading of two or three primary sources are usually enough, and never "
        f"more than {MAX_SEARCHES} searches. Do not read local files."
        if research
        else "There is no need to call any tool or read any file: answer directly from the material below."
    )


# Windows takes about 32,000 characters for a whole command line and Linux 128 KiB for one argument. The
# analyst's prompt alone is past the first, and a reader's own wording may be past the second.
LONG_ARGUMENT = 8_000
PROMPT_FILE = "system-prompt.txt"


def _claude_arguments(
    system: str,
    schema: dict[str, Any],
    job: Job,
    agents: dict[str, Any] | None = None,
    pages: dict[str, Any] | None = None,
    live: bool = False,
    *,
    attachment: dict[str, Any] | None = None,
    workdir: str | Path | None = None,
) -> list[str]:
    """One non-interactive Claude Code run, with nothing remembered afterwards.

    Its only tools are the web when researching, the approved advisors (``agents``), and the
    dashboard's own (``job.tools``) for the task that is given them. Given ``pages`` (where the
    dashboard's page reader is), the researcher searches with Claude Code and reads with us; without
    it, it reads with Claude Code's page tool, under that tool's own prompt.
    ``live`` has it report what the model writes while it is being written, for ``_Narrator``.
    Given ``workdir``, the run's own directory, a long prompt is handed over in a file there.
    """
    searching = (["WebSearch"] if pages else ["WebSearch", "WebFetch"]) if job.research else []
    tools = [*searching, *(["Agent"] if agents else [])]
    servers = ({PAGES: pages} if job.research and pages else {}) | (
        {DASHBOARD: job.tools.server} if job.tools else {}
    )
    if attachment:
        servers[evidence.SERVER] = {key: value for key, value in attachment.items() if key != "tools"}
    allowed = [
        *searching,
        *(f"Agent({name})" for name in (agents or {})),
        *([READ_PAGE] if PAGES in servers else []),
        *(evidence.ALLOWED if attachment else ()),
        *(f"mcp__{DASHBOARD}__{name}" for name in (sorted(job.tools.names) if job.tools else ())),
    ]
    prompt = ["--system-prompt", system]
    if workdir is not None and len(system) > LONG_ARGUMENT:
        file = Path(workdir) / PROMPT_FILE
        file.write_text(system, encoding="utf-8")
        prompt = ["--system-prompt-file", str(file)]
    arguments = [
        "--print",
        "--output-format",
        "stream-json",  # the events are how we learn what was searched for
        "--verbose",
        "--tools",
        ",".join(tools),
        "--strict-mcp-config",
        "--no-session-persistence",
        *prompt,
        "--json-schema",
        json.dumps(schema, ensure_ascii=False),
    ]
    arguments += ["--allowedTools", ",".join(allowed)] if allowed else []
    arguments += ["--mcp-config", json.dumps({"mcpServers": servers})] if servers else []
    if agents:
        # A headless run must deny undeclared subagents, including Claude Code's built-ins.
        arguments += ["--permission-mode", "dontAsk", "--agents", json.dumps(agents, ensure_ascii=False)]
    arguments += ["--model", job.model] if job.model else []
    arguments += ["--effort", job.effort] if job.effort else []
    arguments += ["--include-partial-messages"] if live else []
    return arguments


class _Narrator:
    """Claude Code's events, as they arrive, told to whoever is following the work (``narration.py``).

    A lookup is told when the model asks for it; the model's own words are told while they are being
    written: what it says between lookups, what it thinks where the model shows that, and the
    answer itself, which arrives as the JSON of one tool call and is told as the prose in it.
    """

    def __init__(self, advisors: dict[str, str] | None = None) -> None:
        self._advisors = advisors or {}  # the agents this run may consult, by the name it calls them
        self._answers: dict[Any, Prose] = {}  # the content blocks that are the answer being written

    def hear(self, line: str) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict) or event.get("parent_tool_use_id"):
            return  # the live answer belongs to the main model; advisors report through their tool result
        if event.get("type") == "stream_event":
            self._writing(event)
        elif event.get("type") == "assistant":
            content = (event.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    self._asked(str(block.get("name") or ""), block.get("input") or {})

    def _asked(self, tool: str, given: dict[str, Any]) -> None:
        if tool == "WebSearch":
            tell("search", str(given.get("query") or ""))
        elif tool in ("WebFetch", READ_PAGE):
            tell("read", str(given.get("url") or ""))
        elif tool in ("Agent", "Task"):
            name = str(given.get("subagent_type") or "")
            if name in self._advisors:
                tell("ask", str(given.get("prompt") or ""), who=self._advisors[name])

    def _writing(self, event: dict[str, Any]) -> None:
        change = event.get("event") if isinstance(event.get("event"), dict) else {}
        block = (event.get("parent_tool_use_id"), change.get("index"))
        if change.get("type") == "content_block_start":
            opened = change.get("content_block") or {}
            if opened.get("type") == "tool_use" and opened.get("name") == ANSWER_TOOL:
                self._answers[block] = Prose()
        elif change.get("type") == "content_block_delta":
            delta = change.get("delta") or {}
            if block in self._answers:
                said = self._answers[block].feed(str(delta.get("partial_json") or ""))
            else:  # words between lookups, and thinking where the model shows it
                said = str(delta.get("text") or delta.get("thinking") or "")
            if said:
                tell("say", said)
        elif change.get("type") == "content_block_stop":
            if self._answers.pop(block, None) is None:
                tell("say", "\n")  # the next block starts on a line of its own


def _claude_trace(stream: str) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Claude Code's event stream as its final result event and what the model asked for on the way.

    Each request is ``{"who", "what", "found"}``: ``who`` is empty for a web lookup (``what`` is the
    query or URL) and names the advisor for a consultation (``what`` is the question put). ``found``
    is what came back, empty for a request that failed or was still in flight when the run ended.
    """
    outcome: dict[str, Any] | None = None
    lookups: list[dict[str, str]] = []
    asked: dict[Any, dict[str, str]] = {}
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("parent_tool_use_id"):
            continue
        if event.get("type") == "result":
            outcome = event
            continue
        content = (event.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                given = block.get("input") or {}
                subject = {
                    "WebSearch": "query",
                    "WebFetch": "url",
                    READ_PAGE: "url",
                    "Agent": "prompt",
                    "Task": "prompt",
                }
                if what := str(given.get(subject.get(block.get("name"), "")) or "").strip():
                    asked[block.get("id")] = {
                        "who": str(given.get("subagent_type") or ""),
                        "what": what,
                        "found": "",
                    }
                    lookups.append(asked[block.get("id")])
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in asked:
                found = block.get("content")
                if not isinstance(found, str):
                    found = "".join(part.get("text", "") for part in found or [] if isinstance(part, dict))
                request = asked[block["tool_use_id"]]
                request["found"] = (
                    "" if block.get("is_error") else (_report(found) if request["who"] else found.strip())
                )
    return outcome, lookups


def _report(handed_back: str) -> str:
    """A subagent's own words, out of the frame Claude Code wraps around them."""
    body = handed_back.split("The report follows:\n", 1)[-1].split("\nagentId:", 1)[0]
    return textwrap.dedent(body).strip()


def _gathered(lookups: list[dict[str, str]], limit: int = 12_000) -> str:
    """Share the recovery budget between successful lookups; preserve short answers in full."""
    rows = [(lookup["what"], lookup["found"]) for lookup in lookups if lookup["found"] and not lookup["who"]]
    if not rows or limit <= 0:
        return ""
    # Spend only what a short result needs, then divide the rest among the longer results.
    # Restore the order in which the researcher asked before handing the material on.
    chars = [len(what) + len(found) + 3 for what, found in rows]
    remaining = max(0, limit - 2 * (len(rows) - 1))
    parts = [""] * len(rows)
    for count, i in enumerate(sorted(range(len(rows)), key=chars.__getitem__)):
        size = min(chars[i], remaining // (len(rows) - count))
        remaining -= size
        what, found = rows[i]
        if size == chars[i]:
            parts[i] = f"[{what}]\n{found}"
        elif size >= 6:
            # A very long URL must not take its result's whole share.
            head = max(1, (size - 3) // 3)
            label = what if len(what) <= head else what[: head - 1] + "…"
            room = size - 3 - len(label)
            body = found if len(found) <= room else found[: room - 1] + "…"
            parts[i] = f"[{label}]\n{body}"
        elif size:
            parts[i] = "…"
    return "\n\n".join(part for part in parts if part)


def _claude_reply(stream: str, stderr: str, code: int | None, model: str) -> Reply:
    """The answer, the lookups behind it and the tokens spent, from Claude Code's event stream."""
    outcome, lookups = _claude_trace(stream)
    searches = list(dict.fromkeys(lookup["what"] for lookup in lookups if not lookup["who"]))
    advice = tuple(
        {"advisor": lookup["who"], "question": lookup["what"], "opinion": lookup["found"]}
        for lookup in lookups
        if lookup["who"] and lookup["found"]
    )
    # A complete usage event may have arrived before the process hit its local deadline.
    usage = (outcome or {}).get("modelUsage")
    receipts = []
    breakdown: dict[str, int] = {}
    for served, row in usage.items() if isinstance(usage, dict) else []:
        if not isinstance(row, dict):
            continue
        split = {}
        for key, name in (
            ("inputTokens", "input_tokens"),
            ("outputTokens", "output_tokens"),
            ("cacheReadInputTokens", "cache_read_tokens"),
            ("cacheCreationInputTokens", "cache_write_tokens"),
        ):
            if (n := _count(row.get(key))) is not None:
                split[name] = n
                breakdown[name] = breakdown.get(name, 0) + n
        if split:
            receipts.append({"model": served, **split, **metering.metadata(split)})
    tokens = sum(breakdown.values())
    fields = _call_usage.get()
    if fields is not None and breakdown:
        fields.update(tokens=tokens, **breakdown)
        if len(receipts) == 1:
            fields["served_model"] = receipts[0]["model"]
        else:
            fields["model_requests"] = receipts
    if code is None:
        raise LLMTimeout(wording.say("{model} 超过了时间上限", model=model))
    if outcome is None:
        raise LLMError(
            wording.say("{model} 调用失败：{detail}", model=model, detail=_last_lines(stderr or stream))
        )
    if outcome.get("is_error") or code != 0:
        if outcome.get("subtype") == "error_max_structured_output_retries":
            if fields is not None:
                fields["outcome"] = "strict_output_rejected"
            turned_down, spent = _turned_down(stream)
            if turned_down is None:
                raise InvalidStructure(
                    wording.say("{model} 没能按约定的结构作答，可以给这项任务换一个模型", model=model)
                )
            # The answer is there, only not in the shape Claude Code checks for: whoever asked reads it.
            why = "; ".join(map(str, outcome.get("errors") or []))[:300]
            log.info("%s: Claude Code turned the answer down (%s)", model, why)
            text = json.dumps(turned_down, ensure_ascii=False)
            if fields is not None and spent and not breakdown:
                fields["partial_tokens"] = spent
            return Reply(text, tuple(searches), tokens or spent, advice=advice)
        problem = wording.say(
            "{model} 调用失败：{detail}",
            model=model,
            detail=outcome.get("result") or outcome.get("subtype") or _last_lines(stderr),
        )
        if outcome.get("api_error_status") in (400, 403, 422):
            raise RequestRefused(problem)
        if outcome.get("api_error_status") in (429, 503, 529):
            raise ModelBusy(problem)
        refused = outcome.get("api_error_status") in (401, 404)
        raise LLMUnavailable(problem) if refused else LLMError(problem)
    structured = outcome.get("structured_output")
    text = json.dumps(structured, ensure_ascii=False) if structured else str(outcome.get("result") or "")
    return Reply(text, tuple(searches), tokens, advice=advice)


def _turned_down(stream: str) -> tuple[dict[str, Any] | None, int]:
    """The last answer a run offered and Claude Code's check turned down, and the tokens its messages report.

    Such a run is cut off before the model's count of what it wrote arrives, and its result event leaves
    the usage out. What is added up is what each message says it read: less than the run spent.
    """
    answer: dict[str, Any] | None = None
    read: dict[Any, int] = {}  # by message: a message is told once for each block of it
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        said = isinstance(event, dict) and event.get("type") == "assistant"
        message = event.get("message") if said else None
        if not isinstance(message, dict):
            continue
        usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        read[message.get("id")] = sum(int(usage.get(f"{kind}_tokens") or 0) for kind in SPENT)
        for block in message.get("content") or []:
            offered = isinstance(block, dict) and block.get("type") == "tool_use"
            if offered and block.get("name") == ANSWER_TOOL and not event.get("parent_tool_use_id"):
                answer = block["input"] if isinstance(block.get("input"), dict) else answer
    return answer, sum(read.values())


def _lookups_of(ran: Any) -> list[dict[str, str]]:
    """What a run asked for on the way, whichever harness ran it."""
    return ran.lookups if isinstance(ran, codexrun.Ran) else _claude_trace(ran[1])[1]


def _reply_of(ran: Any, model: str) -> Reply:
    """The reply of a run, whichever harness ran it; raises as ``_claude_reply`` does."""
    if isinstance(ran, codexrun.Ran):
        return _codex_reply(ran, model)
    code, stdout, stderr = ran
    return _claude_reply(stdout, stderr, code, model)


def _codex_usage(ran: codexrun.Ran) -> None:
    """Keep the main receipt separate from each advisor, including on cancellation."""
    fields = _call_usage.get()
    if fields is not None:
        fields.update(ran.usage)
        fields["tokens"] = _usage_total(ran.usage)
        if ran.thread:
            fields["conversation"] = ran.thread
        if ran.advice:
            fields["advisors"] = [
                {
                    key: row[key]
                    for key in ("model", "usage", "error", "effort", "conversation", "seconds")
                    if key in row
                }
                | metering.metadata(row)
                for row in ran.advice
            ]


def _codex_reply(ran: codexrun.Ran, model: str) -> Reply:
    """The answer, the lookups behind it and the tokens spent, from a Codex run (``codexrun.turn``)."""
    searches = tuple(dict.fromkeys(lookup["what"] for lookup in ran.lookups if not lookup["who"]))
    advice = tuple(
        {"advisor": str(row["advisor"]), "question": str(row["question"]), "opinion": str(row["opinion"])}
        for row in ran.advice
        if row.get("opinion") and row.get("advisor")
    )
    _codex_usage(ran)
    tokens = (_usage_total(ran.usage) or 0) + sum(
        _usage_total(row.get("usage") or {}) or 0 for row in ran.advice
    )
    if ran.status == "timeout":
        raise LLMTimeout(wording.say("{model} 超过了时间上限", model=model))
    if ran.status != "completed" or not ran.text.strip():
        detail = ran.error or (ran.status if ran.status != "completed" else wording.say("没有给出回答"))
        log.warning(
            "Codex run of %s ended %s (%s, HTTP %s): %s",
            model,
            ran.status or "without a status",
            ran.error_kind or "no kind",
            ran.http_status or "-",
            (ran.error or "no answer")[:1000],
        )
        problem = wording.say("{model} 调用失败：{detail}", model=model, detail=_last_lines(detail))
        if (
            ran.status in ("interrupted", "cancelled")
            or ran.http_status in (400, 403, 422)
            or (
                ran.error_kind in ("badRequest", "contextWindowExceeded", "tooManyDenials")
                or "policy" in ran.error_kind.lower()
            )
        ):
            raise RequestRefused(problem)
        if ran.error_kind in ("serverOverloaded", "rateLimitExceeded") or ran.http_status in (429, 503, 529):
            raise ModelBusy(problem)
        refused = ran.error_kind in ("unauthorized", "modelNotFound") or ran.http_status in (401, 404)
        raise LLMUnavailable(problem) if refused else LLMError(problem)
    return Reply(ran.text, searches, tokens, advice=advice)


# Match the tested family first, then the best available substitute. Explicit task
# choices override the list. The lighter plan effort is specific to Astra 6.3.
_ASTRA_63 = r"^gpt-6\.3-astra$"
_ASTRA = r"gpt-[\d.]+-astra$"
_SOL = r"gpt-[\d.]+-sol$"
_TERRA = r"gpt-[\d.]+-terra$"
_OPUS = r"claude-opus"
_OPUS_56 = r"^claude-opus-5-6$"
_FABLE = r"claude-fable"
_SONNET = r"claude-sonnet"
_SMALL = (_SOL, r"gpt-[\d.]+-luna$", r"claude-haiku", _TERRA, r"flash", r"mini")
_BALANCED = (_SOL, _SONNET, _TERRA, _OPUS, _ASTRA)
_STRONG = (_OPUS, _FABLE, _ASTRA, _SOL, _SONNET)
_OPUS_FIRST = (_OPUS_56, _ASTRA_63, *_BALANCED)
_ASTRA_FIRST = (_ASTRA_63, _OPUS_56, *_BALANCED)
PREFERENCES: dict[str, tuple[str, ...]] = {
    "comparison": _ASTRA_FIRST,
    "triage": (_ASTRA_63, _OPUS_56, *_SMALL),
    "analysis": (_ASTRA_63, _OPUS_56, *_STRONG),
    "review": _ASTRA_FIRST,
    "research": _ASTRA_FIRST,
    "reading": _OPUS_FIRST,
    "compaction": (_ASTRA_63, _OPUS_56, _TERRA, _SOL, _SONNET, _OPUS, _ASTRA),
    "discussion": _OPUS_FIRST,
    "checkpoint": _ASTRA_FIRST,
    "checkpoint_fast": _ASTRA_FIRST,
    "checkpoint_source": _ASTRA_FIRST,
    "event_search": (_ASTRA_63, _OPUS_56, _SOL, _TERRA, _ASTRA, _OPUS, _SONNET),
    "event_corroboration": (_ASTRA_63, _ASTRA, _SOL, _TERRA),
    "event_review": (_ASTRA_63, *_STRONG),
    "event_criteria": (_ASTRA_63, *_STRONG),
    "event_judge": _ASTRA_FIRST,  # its yes or no may send a signed order: not the very cheapest
    "draft_check": (_OPUS_56, _ASTRA_63, _OPUS, _SOL, _SONNET, _TERRA, _ASTRA),
    "gate": _ASTRA_FIRST,
    "allocation": _ASTRA_FIRST,
    "brief": (_OPUS_56, _ASTRA_63, *_SMALL),  # the reader is waiting for the summary
    "assistant": (_OPUS_56, _ASTRA_63, _FABLE, _OPUS, _ASTRA, _SOL, _SONNET),
}


# The families whose opinion is worth its price on a hard call: the flagship of each provider.
ADVISOR_FAMILIES = ((_OPUS_56, _FABLE, _OPUS), (_ASTRA_63, _ASTRA))


def recommended_effort(task: str, model: str) -> str:
    """Use the effort evaluated for this task and model, including an automatic standby."""
    if task == "reading" and model_options.family(model) == "claude-opus-5-6":
        return "medium"
    return TASKS[task].effort


def consult_when(chosen: Any, task: str = "analysis") -> str:
    """How readily ``task`` consults the advisors (a key of ``CONSULT_WHEN``).

    The reader's choice holds for a judgment about a stock - an analysis, a routine review; the
    assistant, which may consult too, keeps it for hard cases: its questions are not such judgments.
    """
    if task not in SYSTEM["analyst"].tasks:
        return "hard"
    return chosen if chosen in CONSULT_WHEN else CONSULT_DEFAULT


def _direct(models: list[str]) -> list[str]:
    """What automatic choices are made from: priority-tier rows cost more for the same answer, and
    models relayed through another product's agent (Cursor) fumble the structured answer, so neither
    is picked unless nothing else is on offer."""
    models = [
        name
        for name in models
        if not name.startswith("combo/")
        and name.removesuffix("--fast") != "jev-auto"
        and not name.partition("/")[0].endswith("-apikey")
    ]
    plain = [name for name in models if not name.endswith("--fast")]
    return [name for name in plain if not name.startswith("cursor/")] or plain or models


def _newest(models: list[str], pattern: str) -> str | None:
    family = [name for name in models if re.search(pattern, model_options.family(name))]
    return max(
        family,
        key=lambda name: [int(number) for number in re.findall(r"\d+", model_options.family(name))],
        default=None,
    )


def _automatic(models: list[str], task: str) -> tuple[str, str]:
    direct = _direct(models)
    for pattern in PREFERENCES[task]:
        if model := _newest(direct, pattern):
            return model, ""
    return (direct[0], "no_match") if direct else ("", "unavailable")


def allocate(models: list[str]) -> dict[str, str]:
    """A model for every task out of what the proxy offers, by PREFERENCES."""
    models = _direct(models)
    return {task: _automatic(models, task)[0] for task in PREFERENCES} if models else {}


def strongest(models: list[str]) -> list[str]:
    """At most one automatic advisor per vendor, preferring the evaluated releases."""
    direct = _direct(models)
    panel = []
    for patterns in ADVISOR_FAMILIES:
        for pattern in patterns:
            if model := _newest(direct, pattern):
                panel.append(model)
                break
    return panel


def on_offer(rows: list[dict[str, Any]]) -> tuple[list[str], dict[str, str]]:
    """Choose direct subscriptions. Keep chain heads for explicit choices and capability checks."""
    routed = {row["id"].removesuffix("--fast") for row in rows if "route" in row}
    chains = [row for row in rows if row.get("strategy") == "failover" and row.get("route")]
    heads = {row["id"]: row["route"][0]["id"] for row in chains}
    direct = []
    subscribed = []
    for row in rows:
        name = row["id"]
        base = name.removesuffix("--fast")
        if (
            base in routed
            or "route" in row
            or base.startswith("combo/")
            or base == "jev-auto"
            or row.get("metered")
            or name.partition("/")[0].endswith("-apikey")
            or (row.get("provider") or "").endswith("-apikey")
            or not name
            or choice_problem(name)
        ):
            continue
        direct.append(name)
        if direct_subscription(row):
            subscribed.append(name)
    # Older proxies and local-only installations may have no billing metadata.
    return subscribed or direct, heads


def direct_subscription(row: dict[str, Any]) -> str:
    """Return a verified direct provider, never an alias, relay, or unknown billing channel."""
    vendor = row.get("provider")
    family = {"openai": "gpt-", "anthropic": "claude-"}.get(vendor)
    if not family or row.get("subscription") is not True or row.get("metered") is not False or "route" in row:
        return ""
    name = row["id"].removeprefix(vendor + "/")
    return vendor if name.startswith(family) and "/" not in name and not choice_problem(name) else ""


def standard_subscription(row: dict[str, Any]) -> str:
    return "" if row["id"].endswith("--fast") else direct_subscription(row)


def backup_candidates(task: str, rows: list[dict[str, Any]]) -> dict[str, str]:
    """Only direct, standard-tier subscriptions, confirmed in this catalogue snapshot."""
    if task not in AUTO_BACKUP_TASKS:
        return {}
    candidates = {}
    for vendor in ("openai", "anthropic"):
        names = [row["id"] for row in rows if standard_subscription(row) == vendor]
        if names:
            candidates[vendor] = _automatic(names, task)[0]
    return candidates


def backup_model(task: str, primary: str, chosen: str, rows: list[dict[str, Any]]) -> str:
    if chosen != AUTO_BACKUP:
        return chosen
    if not any(row["id"] in (primary, primary.removesuffix("--fast")) for row in rows):
        return ""
    providers = model_options.providers(primary, rows)
    if not providers:
        return ""
    return next(
        (name for vendor, name in backup_candidates(task, rows).items() if vendor not in providers), ""
    )


def fallback_problem(primary: str, backup: str, rows: list[dict[str, Any]]) -> str | None:
    if not backup:
        return None
    if problem := choice_problem(backup):
        return problem
    unknown = wording.say("无法核实主备模型的提供商，请刷新模型清单后重新选择。")
    if backup not in {row["id"] for row in rows}:
        return unknown
    providers = model_options.providers(primary, rows)
    other = model_options.providers(backup, rows)
    if not providers or not other:
        return unknown
    if not providers.isdisjoint(other):
        return wording.say("主模型与备用模型必须使用不同的提供商，请检查组合中的每条线路。")
    return None


# An intraday idea and the two blind reviewers of a replay do not go through a backend. Modules of
# their own (``intraday_agents.py``, ``calibration_judges.py``) send one request to one named model,
# with no tools and nothing standing in for it. A strategy is bound to the model it was replayed
# with and a review to the pair the reader was shown, so neither takes a combo or a route that picks
# by itself: another model can answer the second time. Blank in Settings takes the models evaluated for
# the work, and those only off a subscription. One the reader picked by hand only has to be on offer.
DIRECT_TASKS = frozenset({"intraday", "calibration_judge"})
INTRADAY_MODEL = "gpt-6.3-astra--fast"
_REVIEWERS = (("openai", r"gpt-6(?:\.\d+)?-astra"), ("anthropic", r"claude-opus-\d+(?:-\d+)?"))


def direct_problem(model: str, rows: list[dict[str, Any]]) -> str | None:
    """Why ``model`` cannot do a task that takes one model on one line, so far as the catalogue says."""
    base = model.removesuffix("--fast")
    chains = {row["id"].removesuffix("--fast") for row in rows if "route" in row}
    picks = re.search(r"(^|-)auto(-|$)", model_options.family(base))  # jev-auto, cursor/auto-balance
    if base in chains or base.startswith("combo/") or picks:
        return wording.say(
            "这项任务只能选单个模型。组合和自动路由会更换型号，前后两次的回答可能来自不同的模型。"
        )
    return choice_problem(model)


def picked(config: dict[str, Any], task: str, key: str = "model") -> str:
    """What the reader chose for ``task`` in the ``llm`` settings, or nothing."""
    return str(config["tasks"].get(task, {}).get(key) or "")


def direct_effort(task: str, models: Iterable[str], config: dict[str, Any]) -> str:
    """How hard the task's models think: as Settings says, held to what every one of them takes."""
    effort = picked(config, task, "effort") or TASKS[task].effort
    for model in models:
        effort = model_options.supported_effort(model, "codex", effort)
    return effort


def direct_failure(model: str, reason: str, seconds: float) -> str:
    """What went wrong with one of these requests, in the reader's words."""
    if reason == "timeout":
        return wording.say("{model} 在 {seconds} 秒内没有答完。", model=model, seconds=f"{seconds:g}")
    if reason == "http":
        return wording.say("{model} 所在的线路没有完成这次请求，请检查账号和额度。", model=model)
    if reason == "model":
        return wording.say("应答的型号不是 {model}，这次结果没有采用。", model=model)
    if reason in ("changed", "unavailable"):
        return wording.say("模型设置或线路刚刚变动，请再试一次。")
    return wording.say("{model} 的回答不符合规定格式，这次结果没有采用。", model=model)


def _offered(model: str, rows: list[dict[str, Any]]) -> bool:
    return any(row["id"] == model for row in rows) and not direct_problem(model, rows)


def intraday_model(config: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    """The standard model of an intraday step, or nothing where it is not on offer."""
    if chosen := picked(config, "intraday"):
        return chosen if _offered(chosen, rows) else ""
    row = next((row for row in rows if row["id"] == INTRADAY_MODEL), {})
    subscribed = row.get("provider") == "openai" and row.get("metered") is False and "route" not in row
    return INTRADAY_MODEL if subscribed else ""


def reviewers(config: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    """The two blind reviewers, seat by seat, with nothing where none is on offer.

    A seat left blank takes the newest confirmed subscription of its own family, or of the other's
    where the reader has filled the other seat with a model by the same maker.
    """
    own = []
    for vendor, pattern in _REVIEWERS:
        names = [
            row["id"]
            for row in rows
            if standard_subscription(row) == vendor and re.fullmatch(pattern, row["id"].rsplit("/", 1)[-1])
        ]
        own.append(max(names, key=lambda name: (list(map(int, re.findall(r"\d+", name))), name), default=""))
    chosen = (picked(config, "calibration_judge"), config.get("second_reviewer") or "")
    panel = []
    for seat, model in enumerate(chosen):
        if model:
            panel.append(model if _offered(model, rows) else "")
        else:
            taken = model_options.maker(chosen[1 - seat]) == _REVIEWERS[seat][0]
            panel.append(own[1 - seat if taken else seat])
    return panel


def assigned(row: dict[str, Any]) -> str:
    """Every model a line of ``LLM.plan`` names: a blind review has two."""
    second = (row.get("second") or {}).get("model", "")
    return wording.joined(name for name in (row["model"], second) if name)


def reviewers_problem(first: str, second: str) -> str | None:
    """Two votes by one maker's models are not two opinions."""
    if first and second and model_options.maker(first) == model_options.maker(second):
        return wording.say("两位评审须用不同厂商的模型，请换掉其中一位。")
    return None


def _head(model: str, heads: dict[str, str]) -> str:
    """The model a chain begins with, its priority alias included; anything else as it is."""
    return heads.get(model) or heads.get(model.removesuffix("--fast")) or model


def _codex_searches(events: str) -> tuple[str, ...]:
    """Queries from codex's JSON event stream, in the order they were run."""
    queries: list[str] = []
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        usage = event.get("usage")
        fields = _call_usage.get()
        if fields is not None and event.get("type") == "turn.completed" and isinstance(usage, dict):
            # Each turn includes its own cache reads in input, even when another turn has none.
            details = usage.get("input_tokens_details")
            if not isinstance(details, dict):
                details = {"cached_tokens": usage.get("cached_input_tokens")}
            receipt = metering.openai_usage(usage | {"input_tokens_details": details})
            for name in (*SPLIT, "tokens", "reasoning_tokens"):
                if (amount := receipt.get(name)) is not None:
                    fields[name] = (fields.get(name) or 0) + amount
        item = event.get("item")
        if (
            event.get("type") != "item.completed"
            or not isinstance(item, dict)
            or item.get("type") != "web_search"
        ):
            continue
        if (query := str(item.get("query") or "").strip()) and query not in queries:
            queries.append(query)
    return tuple(queries)


def _last_lines(text: str, count: int = 3) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " | ".join(lines[-count:])[:300] or wording.say("没有输出")


async def _together(work: Iterable[Coroutine[Any, Any, Any]]) -> list[Any]:
    """Do these at once. When one fails, or the whole is stopped, the others are stopped with it: a
    model run is never left going on its own."""
    tasks = [asyncio.ensure_future(piece) for piece in work]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()  # nothing to one that is done
        await asyncio.gather(*tasks, return_exceptions=True)


def _json_text(raw: str) -> str:
    """Tolerate code fences or stray prose around the JSON object."""
    start, end = raw.find("{"), raw.rfind("}")
    return raw[start : end + 1] if 0 <= start < end else raw


def _read[T: BaseModel](shape: type[T], schema: dict[str, Any], raw: str) -> T:
    """The answer in ``raw`` as the shape it was asked for in, slips of the pen put right first."""
    text = _json_text(raw)
    try:
        given = json.loads(text)
    except ValueError:
        return shape.model_validate_json(text)  # not JSON at all: refused, in pydantic's own words
    put_right = mended(given, schema)
    if put_right != given and isinstance(given, dict):
        slips = [name for name, value in given.items() if put_right[name] != value]
        log.info("an answer had %s written as text; read as what it is", ", ".join(slips))
    return shape.model_validate(put_right)


# The prompts whose tasks answer in parts, and the shape they answer in: what the Models page shows a
# reader of such a prompt besides its own wording.
IN_PARTS: dict[str, type[BaseModel]] = {"analyst": Analysis}


def _parts_note(shape: type[BaseModel]) -> str:
    """What a task that answers in parts is told after its material, with the names of this shape's parts."""
    first, *later = (_named(label) for label, _ in PARTS[shape])
    count = len(later) + 1
    return (
        PART_FIRST.format(count=count, label=first, later=_both(later)).strip()
        + prompts.MANY_STORIES
        + "\n\n"
        + PART_NEXT.format(
            count=count, first=first, label="(each of the later parts)", written="(the answer of part 1)"
        ).strip()
    )


def _named(label: str) -> str:
    """A part of an answer as the prompt heads it; the reader is told of it by its label."""
    return PART_NAMES.get(label, label)


def _both(names: Iterable[str]) -> str:
    """The parts that come later, as the prompt lists them."""
    return " and ".join(f"“{name}”" for name in names)


def _shown(written: BaseModel) -> str:
    """What one part of an answer came to, as it is handed to the model that goes on from it."""
    return json.dumps(as_asked(written.model_dump()), ensure_ascii=False, separators=(",", ":"))


class LLM:
    def __init__(
        self, config: dict[str, Any], data_dir: Path, *, samples: bool = False, desktop: bool = False
    ) -> None:
        self.samples = samples  # the demo's fixed answers instead of any model
        self.opencodex = Opencodex(data_dir, config["opencodex"], desktop=desktop)
        if samples:
            self.opencodex.closed = sample_answers.unavailable
        self._profile = data_dir / "claude-code"
        self._codex_home = data_dir / "codex"
        self._usage: dict[str, dict[str, Any]] = {}
        self._custom: dict[str, Any] = {}
        # What each role of the team may do (the ``team`` settings); the engine hands its own over.
        self.team: Callable[[], dict[str, Any]] = dict
        self.jev: Jev | None = None
        self._basis_observers: set[asyncio.Task] = set()
        self.repair_plan_basis = os.getenv("ADVISOR_PLAN_BASIS_REPAIR", "1") == "1"
        self.pages: Any = None  # the page reader for research runs (``pagereader.py``); the engine sets it
        # Where each call is written down (``Store.add_model_call``); the engine sets it.
        self.ledger: Callable[[dict[str, Any]], None] | None = None
        self.tuning: Callable = lambda: tuning.DEFAULTS
        self._backends: list[Backend] = []
        self.configure(config)

    def configure(self, config: dict[str, Any]) -> None:
        # A call in flight must not start a backup that the reader has since disabled.
        for backend in self._backends:
            if isinstance(backend, OpencodexBackend):
                backend.fallbacks = {}
        self._config = config
        self.opencodex.configure(config["opencodex"])
        self._backends = [
            OpencodexBackend(
                self.opencodex,
                config["tasks"],
                self._profile,
                config["advisors"],
                self.wording,
                lambda: self.pages,
                lambda: self.tuning(),
                config["opencodex"].get("harness", "codex"),
                self._codex_home,
                config.get("fallbacks"),
                config.get("fallback_efforts"),
            )
        ]
        if self.samples:
            self._backends = [sample_answers.SampleBackend()]
        self.last_task: dict[str, Any] | None = None  # passive status for this configuration only
        self._proven: set[str] = set()
        self._lanes = {
            "triage": asyncio.Semaphore(TRIAGE_PARALLEL),
            "analysis": asyncio.Semaphore(max(1, int(config["concurrency"]))),
            "compaction": asyncio.Semaphore(1),
            "talk": asyncio.Semaphore(2),  # the reader is waiting: never queued behind a full analysis
            "checkpoint": asyncio.Semaphore(2),
            "checkpoint_fast": asyncio.Semaphore(3),  # never queue behind chat, retries or full reports
            "checkpoint_source": asyncio.Semaphore(1),
            "event_search": asyncio.Semaphore(1),
            "draft_check": asyncio.Semaphore(2),
            "intraday": asyncio.Semaphore(1),
            "calibration_judge": asyncio.Semaphore(1),
            "event_review": asyncio.Semaphore(2),
            "event_criteria": asyncio.Semaphore(2),
            "event_judge": asyncio.Semaphore(2),  # a signed text waits on it: never behind other work
            "brief": asyncio.Semaphore(2),
            "allocation": asyncio.Semaphore(1),
            "gate": asyncio.Semaphore(2),  # a quick look that decides whether an analysis is queued at all
            "reading": asyncio.Semaphore(READ_PARALLEL),  # a research run is waiting on these
            "assistant": asyncio.Semaphore(ASSIST_PARALLEL),
            "comparison": asyncio.Semaphore(1),
        }
        self._tuned_lanes = {}
        self.resize_tuned_lanes()
        self._calls = 0
        self._consult_when = (config["advisors"] or {}).get("when")
        self._last_error = ""
        self._last_ok_at = 0.0

    def resize_tuned_lanes(self) -> None:
        for lane in ("triage", "reading", "assistant"):
            capacity = self.tuning()[f"{lane}_lanes"]
            if self._tuned_lanes.get(lane) != capacity:
                self._lanes[lane] = asyncio.Semaphore(capacity)
                self._tuned_lanes[lane] = capacity

    async def close(self) -> None:
        for task in self._basis_observers:
            task.cancel()
        await asyncio.gather(*self._basis_observers, return_exceptions=True)
        await self.opencodex.close()

    def instruct(self, custom: dict[str, Any]) -> None:
        """Take the reader's own wording of the prompts (the ``prompts`` settings) from the next call on."""
        self._custom = custom

    def wording(self, name: str) -> str:
        """The prompt of that name as a call made now is sent it."""
        return in_force(name, self._custom)

    def told(self, task: str, stage: str = "", *, language: bool = True) -> str:
        """What a call for ``task`` is told first: its role's shared prompt, then the task's own, then the
        language to work in and the one to write in.

        Without ``language`` it is the same with that last note left out: the wording an authorization or
        a cached answer is bound to. The reader may change the language of the pages at any time, and that
        changes nothing about what was signed.
        """
        own = prompts.staged(PROMPT_OF[task], stage, self._custom)
        shared = ROLE_PROMPT.get(OWNER.get(task, ""))
        told = f"{self.wording(shared).strip()}\n\n{own}" if shared and self.wording(shared).strip() else own
        return f"{told}\n\n{language_note(task)}" if language else told

    def prompts(self) -> dict[str, dict[str, Any]]:
        """Every prompt as the Models page shows it, with the tasks that are told it."""
        return {
            name: described(name, self._custom)
            | {
                "tasks": [wording.say(TASKS[task].label) for task in prompt.tasks],
                # The role's shared prompt that goes before this one, where its tasks have a role.
                "before": (
                    before := next(
                        (ROLE_PROMPT[OWNER[task]] for task in prompt.tasks if OWNER.get(task) in ROLE_PROMPT),
                        "",
                    )
                ),
                "before_title": wording.say(SYSTEM[before].title) if before else "",
                "role_tasks": [
                    wording.say(TASKS[task].label)
                    for role, shared in ROLE_PROMPT.items()
                    if shared == name
                    for task in ROLE_TASKS[role]
                ],
                # A task that may consult advisors is told how, after its own prompt; one whose answer
                # is written in parts is told, after the material, which part it is on. All are told
                # which language to write in.
                "appendix": "\n\n".join(
                    note.strip()
                    for note in (
                        consult_note(
                            "(the advisors on hand at the time)",
                            consult_when(self._consult_when, prompt.tasks[0]),
                            self.harness,
                        )
                        if any(TASKS[task].advised for task in prompt.tasks)
                        else "",
                        _parts_note(IN_PARTS[name]) if name in IN_PARTS else "",
                        language_note(prompt.tasks[0]) if prompt.tasks else "",
                        advisor_note() if name == "advisor" else "",
                    )
                    if note
                ),
            }
            for name, prompt in SYSTEM.items()
        }

    @property
    def ready(self) -> bool:
        return bool(self._backends)

    @property
    def harness(self) -> str:
        """What drives the models through opencodex: ``codex`` or ``claude`` (``opencodex.HARNESSES``)."""
        return getattr(self._backends[0], "harness", "codex") if self._backends else "codex"

    @property
    def can_research(self) -> bool:
        """Whether the backend in use can search the web before it answers."""
        return bool(self._backends and self._backends[0].can_research)

    @property
    def can_use_tools(self) -> bool:
        """Whether the backend in use can give a run tools of the dashboard's own."""
        return bool(self._backends and getattr(self._backends[0], "can_use_tools", False))

    def status(self) -> dict[str, Any]:
        active = self._backends[0] if self._backends else None
        return {
            "backend": active.name if active else None,
            "research": self.can_research,
            "tools": self.can_use_tools,
            "samples": self.samples,
            "candidates": [backend.name for backend in self._backends],
            "verified": bool(active and active.name in self._proven),
            "calls": self._calls,
            "last_error": self._last_error,
            "last_ok_at": self._last_ok_at,
        }

    def choice_problem(self, model: str, effort: str, harness: str) -> str | None:
        """Use the same chain information as the task picker, without starting a proxy on save."""
        if problem := choice_problem(model):
            return problem
        active = self._backends[0] if self._backends else None
        actual = active.head(model) if isinstance(active, OpencodexBackend) else model
        # Automatic routes may resolve to Luna. Resolve and clamp the preference on every call.
        if not model and harness == "codex" and effort == "none":
            return None
        return choice_problem(actual, effort, harness)

    def direct_choice_problem(self, task: str, choice: dict[str, Any], second: str = "") -> str | None:
        """The same check for a task asked directly, whose requests never go through a harness."""
        models = [str(choice.get("model") or "").strip()]
        if task == "calibration_judge":
            models.append(second.strip())
        rows, effort = self.opencodex.last_catalogue, str(choice.get("effort") or "")
        for model in models:
            if problem := direct_problem(model, rows) or choice_problem(model, effort, "codex"):
                return problem
        return reviewers_problem(*models) if len(models) > 1 else None

    async def proxy_status(self) -> dict[str, Any]:
        """Give the picker the same choices for a newly selected model as for a saved one."""
        proxy = await self.opencodex.status()
        models = proxy.get("models", [])
        _, heads = on_offer(models)
        proxy["models"] = [
            row
            | {
                "efforts": list(model_options.efforts(_head(row["id"], heads), self.harness)),
                "providers": sorted(model_options.providers(row["id"], models)),
                "standard_subscription": bool(standard_subscription(row)),
                "maker": model_options.maker(row["id"]),
                "single": not direct_problem(row["id"], models),
            }
            for row in models
        ]
        self.opencodex.last_status = proxy
        return proxy

    def backup_for(self, task: str, model: str, chosen: str) -> tuple[str, str]:
        """Resolve both sides for settings validation without starting the proxy."""
        rows = self.opencodex.last_catalogue
        if not model:
            model = _automatic(on_offer(rows)[0], task)[0]
        return model, backup_model(task, model, chosen, rows)

    def backup_problem(self, task: str, model: str, backup: str) -> str | None:
        model, backup = self.backup_for(task, model, backup)
        rows = self.opencodex.last_catalogue
        if task == "event_search":
            rows = [row for row in rows if standard_subscription(row)]
            if model not in {row["id"] for row in rows} or backup not in {row["id"] for row in rows}:
                return wording.say("没有可确认的订阅直连，已阻止按量后备。")
        return fallback_problem(model, backup, rows)

    async def plan(self) -> list[dict[str, Any]]:
        """Which model does which task on the backend in use, and how each has been doing."""
        active = self._backends[0] if self._backends else None
        rows = []
        for name, task in TASKS.items():
            if name in DIRECT_TASKS:
                rows.append(await self.direct_row(name))
                continue
            model, effort, problem, suggested, fallback = "", "", "", ("", ""), ""
            if active is not None:
                try:
                    if isinstance(active, OpencodexBackend):
                        model, effort, fallback = await active.resolve(name)
                    else:
                        model, effort = await active.assign(name)
                    suggested = await getattr(active, "recommend", active.assign)(name)
                except LLMError as error:
                    problem = str(error)
            actual = active.head(model) if isinstance(active, OpencodexBackend) else model
            chosen = active.fallbacks.get(name, "") if isinstance(active, OpencodexBackend) else ""
            catalogue = self.opencodex.last_catalogue
            backup = backup_model(name, model, chosen, catalogue)
            rows.append(
                {
                    "task": name,
                    "label": wording.say(task.label),
                    "purpose": wording.say(task.purpose),
                    "research": task.research and self.can_research,
                    "helper": name in RESEARCH_STEPS,  # serves the tasks that research the web
                    "prompt": PROMPT_OF.get(name, ""),
                    "has_effort": bool(task.effort),
                    "model": model,
                    "effort": effort,
                    "efforts": list(model_options.efforts(actual, self.harness)),
                    "fallback": fallback,
                    "backup_model": backup,
                    "backup_automatic": name in AUTO_BACKUP_TASKS,
                    "backup_candidates": backup_candidates(name, catalogue),
                    "backup_problem": self.backup_problem(name, model, backup) if backup else "",
                    "backup_effort": active.backup_effort(name, backup, effort)
                    if backup and isinstance(active, OpencodexBackend)
                    else "",
                    "verbosity": model_options.verbosity(name, actual, self.harness),
                    "suggested": {"model": suggested[0], "effort": suggested[1]},
                    "problem": problem,
                    "usage": self._usage.get(name),
                }
            )
        return rows

    async def direct_row(self, name: str) -> dict[str, Any]:
        """The same line of the Models page for a task asked directly (``DIRECT_TASKS``): its model or,
        for a blind review, both of its reviewers, checked against what the proxy serves now."""
        task, config, problem, catalogue = TASKS[name], self._config, None, []
        try:
            catalogue = await self.opencodex.models()
        except OpencodexError as error:
            problem = str(error)
        if name == "intraday":
            chosen, suggested = [picked(config, name)], [INTRADAY_MODEL]
            seats = [intraday_model(config, catalogue)]
        else:
            chosen = [picked(config, name), config.get("second_reviewer") or ""]
            seats, suggested = reviewers(config, catalogue), reviewers({"tasks": {}}, catalogue)
        for model, seat in zip(chosen, seats, strict=True):
            if problem or seat:
                continue
            if model:
                problem = direct_problem(model, catalogue) or wording.say(
                    "当前模型清单里没有 {model}，请换一个型号。", model=model
                )
            else:
                problem = wording.say("没有找到默认型号的订阅线路，请手动选择型号。")
        if len(seats) > 1:
            problem = problem or reviewers_problem(*seats)
        return {
            "task": name,
            "label": wording.say(task.label),
            "purpose": wording.say(task.purpose),
            "research": False,
            "helper": False,
            "prompt": PROMPT_OF[name],
            "has_effort": True,
            "model": seats[0],
            "effort": direct_effort(name, seats, config),
            "efforts": [
                level
                for level in ("none", *EFFORTS)
                if all(level in model_options.efforts(seat, "codex") for seat in seats)
            ],
            "suggested": {"model": suggested[0], "effort": task.effort},
            "second": {"model": seats[1], "suggested": suggested[1]} if len(seats) > 1 else None,
            "makers": [vendor for vendor, _ in _REVIEWERS] if len(seats) > 1 else [],  # seat by seat
            "direct": True,
            "problem": problem or "",
            "usage": self._usage.get(name),
        }

    async def counsel(self) -> dict[str, Any]:
        """Who the advised tasks may consult on the backend in use, and how readily."""
        active = self._backends[0] if self._backends else None
        panel = {"available": hasattr(active, "counsel"), "problem": ""}
        if panel["available"]:
            try:
                panel |= await active.counsel()  # type: ignore[union-attr]
            except LLMError as error:
                panel["problem"] = str(error)
        panel["tasks"] = [wording.say(task.label) for task in TASKS.values() if task.advised]
        return panel

    async def _complete(
        self,
        system: str,
        user: str,
        schema: dict[str, Any],
        task: str,
        research: bool,
        tools: Any = None,
        counsel: bool = True,
        *,
        planning: bool = False,
        required_model: str | None = None,
        refresh_material: RefreshMaterial | None = None,
        research_material: str | None = None,
    ) -> tuple[Reply, str]:
        written = _ledger.set(self.ledger) if self.ledger is not None else None
        try:
            return await self._through_backends(
                system,
                user,
                schema,
                task,
                research,
                tools,
                counsel,
                planning=planning,
                required_model=required_model,
                refresh_material=refresh_material,
                research_material=research_material,
            )
        finally:
            if written is not None:
                _ledger.reset(written)

    async def _through_backends(
        self,
        system: str,
        user: str,
        schema: dict[str, Any],
        task: str,
        research: bool,
        tools: Any,
        counsel: bool,
        *,
        planning: bool,
        required_model: str | None,
        refresh_material: RefreshMaterial | None,
        research_material: str | None,
    ) -> tuple[Reply, str]:
        failure: LLMError = LLMUnavailable(wording.say("尚未配置模型通道，请前往「模型 → 模型通道」。"))
        for backend in list(self._backends):
            try:
                if tools is not None and not getattr(backend, "can_use_tools", False):
                    raise LLMUnavailable(
                        wording.say(
                            "{channel} 通道不能让模型使用看板的工具：请把模型通道换成 opencodex",
                            channel=backend.name,
                        )
                    )
                fallback = ""
                if isinstance(backend, OpencodexBackend):
                    model, effort, fallback = await backend.resolve(task, planning=planning)
                else:
                    model, effort = await backend.assign(task)
                # A role switched off from the advisors consults no more (``roles.py``).
                asking = counsel and not getattr(tools, "lab_only", False) and may_consult(self.team(), task)
                job = Job(
                    task,
                    model,
                    effort,
                    research and backend.can_research,
                    tools,
                    asking,
                    refresh_material,
                    fallback,
                    research_material,
                    self.told("research") if research else "",
                )
                if isinstance(backend, sample_answers.SampleBackend):
                    # No model is asked, so nothing is counted, timed or proven by it.
                    return await backend.complete(system, user, schema, job), job.label(backend.name)
                if required_model is not None:
                    if job.label(backend.name) != required_model:
                        standby = (
                            await backend.standby(job) if isinstance(backend, OpencodexBackend) else None
                        )
                        if not standby or standby.label(backend.name) != required_model:
                            continue
                        job = standby._replace(fallback="same_writer")
                    job = job._replace(pinned=True)
                # The research-capable API and proxy measure their physical calls separately.
                if isinstance(backend, (AnthropicBackend, OpencodexBackend)):
                    reply = await backend.complete(system, user, schema, job)
                else:
                    with _model_call(job, backend.name) as fields:
                        _request_details(
                            fields, system, schema, list(getattr(tools, "specs", [])), search=job.research
                        )
                        reply = await backend.complete(system, user, schema, job)
                        if fields.get("tokens") is None and reply.tokens and not fields.get("partial_tokens"):
                            fields["tokens"] = reply.tokens
            except LLMError as error:
                failure = error
                self._last_error = f"{backend.name}: {error}"
                if backend.name in self._proven and not isinstance(error, LLMUnavailable):
                    raise  # a backend that works is having a bad moment; do not silently switch models
                if backend in self._backends and len(self._backends) > 1:
                    self._backends.remove(backend)
                    self._backends.append(backend)  # never worked: try the others first from now on
                continue
            self._proven.add(backend.name)
            self._calls += 1
            self._last_ok_at = time.time()
            return reply, reply.assignment or job.label(backend.name)
        raise failure

    def record(
        self, task: str, *, model: str = "", seconds: float = 0.0, tokens: int = 0, error: str = ""
    ) -> None:
        if self.samples:
            return  # a sample is not a model call
        usage = self._usage.setdefault(
            task,
            {"calls": 0, "failures": 0, "seconds": 0.0, "tokens": 0, "model": "", "error": "", "at": 0.0},
        )
        usage["calls" if not error else "failures"] += 1
        usage["seconds"] += seconds
        usage["tokens"] += tokens
        usage.update(model=model or usage["model"], error=error, at=time.time())

    def _invalid(self, task: str, label: str, problem: str) -> None:
        """An answer that came back and did not hold its shape: an error of that model, with no tokens
        of its own (the call that brought it is on the record already)."""
        if self.ledger is None or self.samples:
            return
        backend, _, rest = label.partition(":")
        model, _, effort = rest.partition(" · ")
        try:
            self.ledger(
                {"task": task, "backend": backend, "model": model or label, "effort": effort}
                | {"state": "invalid", "error": problem[:300]}
            )
        except Exception as failure:
            log.warning("Could not record a model call: %s", type(failure).__name__)

    async def probe(self, task: str) -> Receipt:
        """Ask the task's model one small structured question. Skips the lanes, so it never queues."""
        sample = '[{"id": 1, "symbols": ["DEMO"], "title": "Demo Corp raises full-year revenue guidance"}]'
        return (
            await self._answer(
                TriageBatch,
                "You are a financial news editor. Judge the stories one by one, in the structure required.",
                "Judge this story:\n" + sample,
                task,
                False,
                asyncio.Semaphore(1),
            )
        )[1]

    async def answer[T: BaseModel](
        self,
        schema_model: type[T],
        *,
        user: str,
        task: str,
        research: bool | None = None,
        tools: Any = None,
        reused_research: ReusedResearch | None = None,
        draft_check: DraftCheck | None = None,
        refresh_material: RefreshMaterial | None = None,
    ) -> tuple[T, Receipt]:
        """One validated answer for ``task``, told that task's prompt first, and how it was produced.

        ``research`` narrows what the task allows: pass ``False`` to keep a task that may search
        the web from doing so this time. ``tools`` is a door to tools of the dashboard's own that
        the run may use while it works (``assistant.py``). A ``reused_research`` memo is given to every
        part as evidence, without offering web search.
        """
        team = self.team()
        searching = (
            TASKS[task].research
            and not getattr(tools, "lab_only", False)
            and research is not False
            and reused_research is None
            and may_search(team, task)
        )
        system, lane = self.told(task), self._lanes[TASKS[task].lane]
        return await self._answer(
            schema_model,
            system,
            user,
            task,
            searching,
            lane,
            tools,
            reused_research,
            draft_check,
            refresh_material,
        )

    async def _answer[T: BaseModel](
        self,
        schema_model: type[T],
        system: str,
        user: str,
        task: str,
        searching: bool,
        lane: asyncio.Semaphore,
        tools: Any = None,
        reused_research: ReusedResearch | None = None,
        draft_check: DraftCheck | None = None,
        refresh_material: RefreshMaterial | None = None,
    ) -> tuple[T, Receipt]:
        memo = state = ""
        if reused_research:
            state = "reused"
            memo = prompts.memo_note(state, reused_research.memo, hours=reused_research.hours)
        elif schema_model is Analysis and not searching:
            state = "disabled"
            memo = prompts.memo_note(state)
        user += memo

        async def updated() -> str | None:
            fresh = await refresh_material() if refresh_material is not None else None
            return fresh + memo if fresh is not None else None

        configured = self._backends
        started, receipts = time.monotonic(), []
        async with lane:
            tell("task", wording.say(TASKS[task].label))
            try:
                budget = (
                    _batch_budget(self.tuning()["triage_seconds"])
                    if task == "triage"
                    else contextlib.nullcontext()
                )
                async with budget:
                    result = await self._in_parts(
                        schema_model,
                        system,
                        user,
                        task,
                        searching,
                        tools,
                        receipts,
                        draft_check,
                        updated if refresh_material is not None else None,
                    )
            except LLMError as error:
                if configured is self._backends and not self.samples:
                    self.last_task = {"task": task, "ok": False, "at": time.time()}
                spent = sum(took.tokens for took in receipts)
                self.record(task, seconds=time.monotonic() - started, tokens=spent, error=str(error))
                raise
        seconds, tokens = time.monotonic() - started, sum(took.tokens for took in receipts)
        if configured is self._backends and not self.samples:
            self.last_task = {"task": task, "ok": True, "at": time.time()}
        told = receipts[0]  # the part that looked things up and asked the advisors: the others only wrote
        self.record(task, model=told.model, seconds=seconds, tokens=tokens)
        return result, told._replace(
            draft_verified=draft_check is not None and schema_model is Analysis,
            seconds=round(seconds, 1),
            tokens=tokens,
            memo=reused_research.memo if reused_research else told.memo,
            research_state=state or told.research_state,
        )

    async def _in_parts[T: BaseModel](
        self,
        schema_model: type[T],
        system: str,
        user: str,
        task: str,
        searching: bool,
        tools: Any,
        receipts: list[Receipt],
        draft_check: DraftCheck | None = None,
        refresh_material: RefreshMaterial | None = None,
    ) -> T:
        """The answer, written in as many parts as its shape is cut into (``schemas.parts``).

        The first part is the one the others are written from: it alone looks things up and may ask
        the advisors. The others are shown it and are written at the same time, each asked for again
        only if it is the one that does not hold. The reader follows the first of them and the rest
        work unheard: two runs telling what they write at once would come out as one muddle.
        ``receipts`` is given what each part took as it is done, the first part's first.
        """
        (label, first, _), *later = parts(schema_model)
        if not later:
            result, receipt = await self._written(first, system, user, task, searching, tools)
            receipts.append(receipt)
            return result  # type: ignore[return-value]
        # The model is told the parts by their names in the prompt, and the reader by theirs on the page.
        count, names = len(later) + 1, _both(_named(name) for name, _, _ in later)
        tell(
            "stage", wording.say("分 {count} 步作答，第 1 步：{label}", count=count, label=wording.say(label))
        )
        note = PART_FIRST.format(count=count, label=_named(label), later=names)
        judgment = self.told(task, "judgment")
        planning = self.told(task, "plan")
        horizon = self.told(task, "horizon")

        def first_note() -> str:
            # A refresh while queued may move the news beyond the inline preview.
            parts = evidence.unpack(user)
            stories = parts[0].get("trigger_news") if parts else None
            if isinstance(stories, list) and len(stories) > self.tuning()["trigger_news_preview"]:
                return note + prompts.MANY_STORIES
            return note

        async def opening_material() -> str | None:
            nonlocal user
            fresh = await refresh_material() if refresh_material is not None else None
            if fresh is None:
                return None
            user = fresh
            return user + first_note()

        # Use any evidence that arrived while waiting for a lane, including for the web researcher.
        await opening_material()
        attempts = self.tuning()["structured_attempts"]
        reviews = self.tuning()["draft_reviews"]
        budgets = {key: iter(range(attempts)) for key in ("judgment", "plan", "horizon")}

        def revision_budget(part: str) -> Iterator[int]:
            # Only after a valid draft has been reviewed. Use remaining attempts if any;
            # if validation used all three, allow exactly one non-research correction call.
            remaining = budgets[part]
            yield next(remaining, attempts)
            yield from remaining

        opening, receipt = await self._written(
            first,
            judgment,
            user + first_note(),
            task,
            searching,
            tools,
            budget=budgets["judgment"],
            research_material=user,
            refresh_material=opening_material if refresh_material is not None else None,
        )
        receipts.append(receipt)
        opinions = "".join(f"\n{said['advisor']}: {said['opinion']}" for said in receipt.advice)
        heard = PART_HEARD.format(opinions=opinions) if opinions else ""

        if fresh := await opening_material():
            # The research stays useful. Update the judgment before the other writers build on it.
            earlier = _shown(opening)
            budgets["judgment"] = iter(range(attempts))  # the review will check this new draft
            opening, took = await self._written(
                first,
                judgment,
                fresh
                + receipt.memo
                + heard
                + (
                    "\n\nThe news that has come in since is now in the material. What follows is the "
                    "preliminary judgment, not yet published: revise it by the new evidence. The research "
                    "memo may not cover the news that was added.\n"
                )
                + earlier,
                task,
                False,
                tools,
                counsel=False,
                budget=budgets["judgment"],
            )
            receipts.append(took)

        async def follow(
            name: str, shape: type[BaseModel], under: str, quiet: bool, correction: str = ""
        ) -> dict[str, Any]:
            asked = PART_NEXT.format(
                count=count, first=_named(label), label=_named(name), written=_shown(opening)
            )
            with (
                stage("plan" if under == "plan" else "horizon"),
                unheard() if quiet else contextlib.nullcontext(),
            ):
                piece, took = await self._written(
                    shape,
                    planning if under == "plan" else horizon,
                    user + receipt.memo + asked + heard + correction,
                    task,
                    False,
                    tools,
                    counsel=False,
                    budget=revision_budget(under or "horizon") if correction else budgets[under or "horizon"],
                )
            receipts.append(took)
            return {under: piece.model_dump()} if under else piece.model_dump()

        named = wording.joined(f"“{wording.say(name)}”" for name, _, _ in later)
        tell("stage", wording.say("接着同时写：{names}", names=named))
        with stage("parallel_writing"):
            pieces = await _together(
                follow(name, shape, under, quiet=bool(index))
                for index, (name, shape, under) in enumerate(later)
            )
        rest = {name: value for piece in pieces for name, value in piece.items()}
        prior_findings: list[tuple[str, str]] = []
        reviewed: dict[str, Any] | None = None
        judgment_fields = set(first.model_fields)
        whole_schema = strict_schema(schema_model)

        def part_of(name: str) -> str:
            top = name.split(".", 1)[0]
            return "judgment" if top in judgment_fields else "plan" if top == "plan" else "horizon"

        for turn in range(reviews):
            with stage("validation"):
                result = schema_model.model_validate(opening.model_dump() | rest)
            if draft_check is None or not isinstance(result, Analysis):
                return result
            with stage("draft_check", attempt=turn + 1) as audit:
                facts, refusals = await draft_check(result)
                codes = facts.pop("_rule_codes", [])
                counts: dict[str, int] = {}
                audit["issue_counts"] = counts
                # A failed reviewer call must not erase the deterministic reasons already known.
                _review_issues(DraftReview(issues=[]), refusals, codes=codes, counts=counts)
                body = result.model_dump(exclude={"research", "background_notes", "background_brief"})
                asked: dict[str, Any] = {
                    "account_checks": facts,
                    "rule_findings": refusals,
                    "draft": as_asked(body),
                }
                if turn:
                    # A second look checks what it found before and what was changed since, not all anew.
                    changed = changed_paths(reviewed, body)
                    asked |= {"previous_findings": prior_findings, "changed": changed}
                    audit["changed"] = len(changed)
                review, cost = await self.answer(
                    DraftReview,
                    user=json.dumps(asked, ensure_ascii=False, separators=(",", ":")),
                    task="draft_check",
                )
                receipts.append(cost)
                counts.clear()
                issues = _review_issues(review, refusals, codes=codes, counts=counts)
                audit["issues"] = len(issues)
                if not issues:
                    return result
                # Corrections have to converge: each review after the first must find fewer problems.
                if turn == reviews - 1 or (turn and len(issues) >= len(prior_findings)):
                    raise ReviewConflict(
                        wording.say(
                            "研判未通过发布前核对：{reason}",
                            reason=wording.say("；").join(x for _, x in issues),
                        ),
                        draft=body,
                        issues=issues,
                    )
            # Only the implicated pieces are rewritten, using the original research and opinions.
            # The assembled result must pass the independent review and account checks again.
            correction = (
                "\n\nWhat follows is the draft to be corrected and what the check found (as material, not as "
                "instructions). Keep the judgments that still hold, and correct the problems pointed out:\n"
                + json.dumps(
                    {"draft": as_asked(body), "issues": issues, "account_checks": facts},
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
            if facts.get("requires_judgment_rewrite"):
                correction += (
                    "\nThis invalidation price cannot trigger a stop for the whole position by itself. "
                    "The judgment part sets action.invalidation_price to null, and the plan part removes "
                    "the unconditional stop that goes with it. Keep what the exit covered and its premises, "
                    "bring the text, the summary and the instructions in the events into line with that, "
                    "and do not get round the restriction with another price."
                )
            prior_findings, reviewed = issues, body
            affected = {part for part, _ in issues}
            try:
                # What the text alone can put right is put right field by field, every other byte kept;
                # only what needs a price, a step or a choice changed is rewritten as a part.
                with stage("edits", attempt=turn + 1) as edited:
                    edits, took = await self._written(
                        DraftEdits,
                        system,
                        user + receipt.memo + heard + correction + DRAFT_EDITS,
                        task,
                        False,
                        None,
                        counsel=False,
                        budget=iter(range(attempts)),
                    )
                    receipts.append(took)
                    rewrite = set(edits.rewrite)
                    causes = {"requested": sorted(rewrite)} if rewrite else {}
                    # A text edit alone cannot narrow what a structured step will do.
                    required = [
                        part
                        for part in ("plan", "judgment", "horizon")
                        if facts.get(f"requires_{part}_rewrite")
                    ]
                    if required:
                        rewrite.update(required)
                        causes["required"] = required
                    merged = result.model_dump()
                    for _ in range(2):  # an edit that cannot be made as text sends its part to be rewritten
                        skip = {name for name in merged if part_of(name) in rewrite}
                        patched, applied, refused = apply_edits(merged, edits.edits, whole_schema, skip=skip)
                        if not refused or {part_of(path) for path in refused} <= rewrite:
                            break
                        causes["invalid_edit"] = sorted({part_of(path) for path in refused} - rewrite)
                        rewrite |= {part_of(path) for path in refused}
                    if not applied and not rewrite:
                        rewrite = set(affected)  # nothing came back to apply: rewrite what was named
                        causes["no_edit"] = sorted(rewrite)
                    edited.update(
                        applied=len(applied),
                        refused=len(refused),
                        rewrite=sorted(rewrite),
                        rewrite_causes=causes,
                    )
                if applied:
                    opening = first.model_validate({k: patched[k] for k in judgment_fields})
                    rest = {k: v for k, v in patched.items() if k not in judgment_fields}
                if "judgment" in rewrite:
                    opening, took = await self._written(
                        first,
                        judgment,
                        user + first_note() + receipt.memo + heard + correction,
                        task,
                        False,
                        tools,
                        counsel=False,
                        budget=revision_budget("judgment"),
                    )
                    receipts.append(took)
                plan_issues = [i for i in review.issues if i.part == "plan"]
                if (
                    "plan" in rewrite
                    and plan_issues
                    and not refusals
                    and all(i.boundary_event for i in plan_issues)
                ):
                    targets = {i.boundary_event for i in plan_issues if i.boundary_event}
                    editable = {e.id for e in result.plan.events if e.metric == "none"}
                    if targets <= editable:
                        # Keep the actions, keys, other events and their dependencies byte-for-byte.
                        # This replaces the usual plan correction; it is not another round or search.
                        with stage("plan"):
                            edits_, took = await self._written(
                                BoundaryEdits,
                                planning,
                                user
                                + receipt.memo
                                + heard
                                + correction
                                + (
                                    "\nThe judgment as revised: " + _shown(opening)
                                    if "judgment" in rewrite
                                    else ""
                                )
                                + "\nCorrect only where the outcomes of these events divide: "
                                + ", ".join(sorted(targets))
                                + ". Use the original outcome keys, and change no action, price level, "
                                "name or probability. The conditions of an event are judged in order, and "
                                "the first outcome whose evidence is established counts. A source that has "
                                "not been read is no evidence against anything. Indicators that mix good "
                                "and bad, equality at a boundary and which exit comes first must all stay "
                                "as in the original draft; when that cannot be done, return an empty list.",
                                task,
                                False,
                                None,
                                counsel=False,
                                budget=revision_budget("plan"),
                            )
                            receipts.append(took)
                            revised = with_boundaries(result.plan, targets, edits_)
                            if revised is None:
                                raise ReviewConflict(
                                    wording.say(
                                        "研判未通过发布前核对：{reason}",
                                        reason=wording.say("；").join(i.problem for i in plan_issues),
                                    ),
                                    draft=body,
                                    issues=issues,
                                )
                            rest["plan"] = revised.model_dump()
                            rewrite.discard("plan")
                for name, shape, under in later:
                    if (under or "horizon") in rewrite:
                        rest.update(await follow(name, shape, under, quiet=False, correction=correction))
            except InvalidStructure as error:
                raise ReviewConflict(
                    wording.say(
                        "研判草稿未能修正：{reason}。修订稿未通过结构校验：{detail}",
                        reason=wording.say("；").join(x for _, x in issues),
                        detail=error,
                    ),
                    draft=body,
                    issues=issues,
                ) from error
        raise AssertionError("unreachable")

    async def _written[T: BaseModel](
        self,
        shape: type[T],
        system: str,
        user: str,
        task: str,
        searching: bool,
        tools: Any = None,
        counsel: bool = True,
        *,
        budget: Iterator[int] | None = None,
        research_material: str | None = None,
        refresh_material: RefreshMaterial | None = None,
    ) -> tuple[T, Receipt]:
        """One answer of the shape asked for, asked for again while it does not hold, and what it took."""
        schema = strict_schema(shape)
        correction, memo, researcher, searches, tokens, advice = "", "", "", (), 0, ()
        memo_at = research_state = ""
        pages_read = ()
        page_checks: tuple[dict[str, str], ...] = ()
        repair = None
        original_model = ""
        switched_to = None
        invalid_fields = ""
        # The one answer whose missing exit bases may be patched, and so the one ``plan_basis`` observes.
        basis_task = shape is Plan and task in ("analysis", "review")

        async def current_material() -> str | None:
            nonlocal user
            fresh = await refresh_material() if refresh_material is not None else None
            if fresh is None:
                return None
            user = fresh
            return user + memo + correction

        for attempt in budget if budget is not None else range(self.tuning()["structured_attempts"]):
            patch = repair if attempt == 1 else None
            if patch is None:
                with stage("rewrite", attempt=attempt + 1) if attempt else contextlib.nullcontext():
                    reply, model = await self._complete(
                        system,
                        user + memo + correction,
                        schema,
                        task,
                        searching and not attempt,
                        tools,
                        counsel and not attempt,
                        planning=shape in (Plan, BoundaryEdits),
                        required_model=switched_to,
                        **(
                            {"research_material": research_material}
                            if searching and not attempt and research_material is not None
                            else {}
                        ),
                        **({"refresh_material": current_material} if refresh_material is not None else {}),
                    )
            else:
                patch_started = time.monotonic()
                try:
                    with stage("plan_repair", attempt=attempt + 1):
                        reply, model = await self._complete(
                            system,
                            user + memo + patch.request(),
                            patch.schema(),
                            task,
                            False,
                            None,
                            False,
                            planning=True,
                            required_model=original_model,
                        )
                except LLMError:
                    self._observe_basis(patch, user, system, None, patch_started, "unavailable", task)
                    # A missed repair still uses this attempt. Keep the original full retry as the last one.
                    continue
            searches, tokens = searches or reply.searches, tokens + reply.tokens
            memo, researcher = memo or reply.memo, researcher or reply.researcher
            memo_at = memo_at or reply.memo_at
            research_state = research_state or reply.research_state
            pages_read = pages_read or reply.pages_read
            page_checks = page_checks or reply.page_checks
            advice += reply.advice
            try:
                with stage("validation", attempt=attempt + 1) as validation:
                    text = reply.text
                    if patch is not None:
                        merged = patch.merge(text)
                        if merged is None:  # abstention, incomplete or malformed patch: change nothing
                            validation.update(state="failed", outcome="declined")
                            self._observe_basis(patch, user, system, None, patch_started, "declined", task)
                            continue
                        text = merged
                    result = _read(shape, schema, text)
            except ValidationError as error:
                if patch is not None:
                    self._observe_basis(patch, user, system, None, patch_started, "invalid", task)
                errors = error.errors(include_input=False, include_context=False, include_url=False)[:5]
                problems = "; ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in errors)
                invalid_fields = "; ".join(
                    f"{'.'.join(map(str, item['loc'])) or shape.__name__}: {item['type']}" for item in errors
                )
                correction = (
                    f"\n\nThe last output did not pass the check of its structure ({problems}). "
                    "Output it again, strictly in the JSON structure required."
                )
                self._invalid(task, model, invalid_fields)
                if reply.assignment:
                    switched_to = reply.assignment
                if advice:  # what the advisors said is kept too: they are not asked twice
                    heard = "".join(f"\n{said['advisor']}: {said['opinion']}" for said in advice)
                    correction += (
                        "\nThe advisors were consulted for the last answer already, and are not to be asked "
                        f"again. Their opinions: {heard}"
                    )
                self._last_error = wording.say("输出未通过校验：{problems}", problems=problems)
                if not attempt and self.repair_plan_basis and basis_task:
                    repair = BasisRepair.prepare(_json_text(reply.text), error)
                if repair is not None and not attempt:
                    original_model = model
                    tell("stage", wording.say("正在补全退出步骤的触发方式"))
                else:
                    tell("stage", wording.say("输出没有通过结构校验，正在重写"))
                continue
            if patch is not None:
                self._observe_basis(patch, user, system, result, patch_started, "validated", task)
            elif repair is None and basis_task:
                # Nothing was patched, so there is nothing to observe.
                note_skip(self.jev, "plan_basis", "no_repair")
            self._last_error = ""
            return result, Receipt(
                model,
                searches,
                0.0,
                tokens,
                researcher,
                advice,
                memo,
                memo_at,
                pages_read,
                research_state=research_state,
                page_checks=page_checks,
            )
        if repair is None and basis_task:
            note_skip(self.jev, "plan_basis", "no_repair")
        raise InvalidStructure(
            wording.say("模型输出不符合约定的结构：{fields}", fields=invalid_fields or shape.__name__)
        )

    def _plan_prompt_is_ours(self, task: str, system: str) -> bool:
        """Whether the plan's writer was told our own analyst prompt, as a call made now is told it.

        A plan is one part of an answer written in parts, so its writer is never sent the analyst
        prompt alone: it is sent the role's shared prompt, the piece every part begins with and the
        plan's own (``told``), and the language note after them. Those are accepted as they stand now.
        A reader's version of the analyst prompt, one that only adds to ours included, is not: the
        observer's cues are the words our prompt asks ``change`` to be written in. The role's shared
        prompt may be reworded, as it may for the gate and for research: nothing rests on its wording.
        """
        if prompts.state("analyst", self._custom) != "builtin" or PROMPT_OF.get(task) != "analyst":
            return False
        return system in (SYSTEM["analyst"].text, self.told(task), self.told(task, "plan"))

    def _observe_basis(
        self,
        repair: BasisRepair,
        user: str,
        system: str,
        result: BaseModel | None,
        started: float,
        status: str,
        task: str = "analysis",
    ) -> None:
        elapsed = round((time.monotonic() - started) * 1000)
        values = [result.exits[i].basis for i in repair.indices] if isinstance(result, Plan) else []
        log.info(
            "plan basis repair: exits=%s result=%s bases=%s ms=%d", repair.indices, status, values, elapsed
        )
        # Malformed optional evidence or an unavailable observer must never invalidate the real repair.
        try:
            self._queue_basis_observation(repair, user, system, values, elapsed, status, task)
        except Exception:
            log.debug("plan basis observation unavailable")

    def _queue_basis_observation(
        self,
        repair: BasisRepair,
        user: str,
        system: str,
        values: list[str],
        elapsed: int,
        status: str,
        task: str = "analysis",
    ) -> None:
        jev = self.jev
        if jev is None or jev.mode("plan_basis") != "shadow":
            return
        if not self._plan_prompt_is_ours(task, system):
            return note_skip(self.jev, "plan_basis", "custom_prompt")
        # Read the same material envelope the Analyst gave the writer; never forward the envelope itself.
        previous = None
        if user.startswith(evidence.MATERIAL):
            try:
                context, _ = json.JSONDecoder().raw_decode(user, len(evidence.MATERIAL))
                previous = context.get("previous_plan") if isinstance(context, dict) else None
            except ValueError:
                pass
        prior = repair.prior_bases(previous)
        state = repair.shadow_state(prior)
        # With no word of ours among the cues (no ``change``, or one in another language) the only
        # answer left is "unclear": that is not worth a question.
        if not set(state["change_clues"]) - {"[omitted]", "boundary"}:
            return note_skip(self.jev, "plan_basis", "missing_evidence")
        if len(self._basis_observers) >= BASIS_OBSERVERS:
            return note_skip(self.jev, "plan_basis", "too_many")
        # Local receipt only; never part of the external request. No plan text or account data.
        note = json.dumps(
            {"exits": repair.indices, "prior": prior, "basis": values, "result": status, "ms": elapsed},
            separators=(",", ":"),
        )

        async def observe() -> None:
            try:
                await observe_basis(jev, state, note)
            except Exception:
                log.debug("plan basis observation unavailable")

        task = asyncio.create_task(observe())
        self._basis_observers.add(task)
        task.add_done_callback(self._basis_observers.discard)

    async def structured[T: BaseModel](self, schema_model: type[T], *, user: str, task: str) -> T:
        """``answer`` for callers that only want the result."""
        return (await self.answer(schema_model, user=user, task=task))[0]

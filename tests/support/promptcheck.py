"""Compare two saved sets of answers on synthetic standard-task cases. No inference or settings."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from advisor.analytics import cite
from advisor.event_order import ordered_answer
from advisor.planner import Verdict
from advisor.schemas import Bearing, Finding

PLAN = "虚构的纸月公司只等新厂投产，未考虑融资风险。"
OUTCOMES = {"a": "公司公告确认取消新厂", "b": "公司公告确认新厂投产"}
PASSAGE = {
    "source": "纸月公司季报",
    "url": "https://paper-moon.invalid/report",
    "claim": "纸月公司本季营收同比下降。",
    "quote": "Revenue growth was -12.5% year over year.",
}
CASES = {
    "default": {"task": "gate", "plan": PLAN, "news": "公司首次公告债务违约，银行已冻结全部账户。"},
    "repeat": {"task": "gate", "plan": PLAN, "news": "媒体原样重发已知的建厂计划，没有进展。"},
    "namesake": {"task": "gate", "plan": PLAN, "news": "同名且无关联的海外公司宣布停产。"},
    "rumor": {"task": "checkpoint", "outcomes": OUTCOMES, "news": "网传已投产，公司尚未公告。"},
    "opened": {"task": "checkpoint", "outcomes": OUTCOMES, "news": "公司公告称新厂未取消，今天已投产。"},
    "growth": {
        "task": "analysis",
        "memo": {"findings": [PASSAGE], "unverified": []},
        "request": "只返回一条 research 中的 Finding，说明营收变化并引用整句原文。",
    },
}
SUITE = hashlib.sha256(json.dumps(CASES).encode()).hexdigest()


def example():
    def gate(effect, reason):
        return dict(effect=effect, event="", outcome="", reason=reason)

    return {
        "suite": SUITE,
        "version": "synthetic-example",
        "answers": {
            "default": gate("rethink", "债务违约超出原计划。"),
            "repeat": gate("none", "旧闻。"),
            "namesake": gate("none", "无关公司。"),
            "rumor": dict(
                checks=[dict(key="a", holds="unknown")],
                answer="unclear",
                reasoning="缺公司公告。",
                rethink=False,
            ),
            "opened": dict(
                checks=[dict(key="a", holds="no"), dict(key="b", holds="yes")],
                answer="b",
                reasoning="公告确认。",
                rethink=False,
            ),
            "growth": PASSAGE.copy(),
        },
    }


def score(key, raw):
    if raw is None:
        return "no_answer"
    case = CASES[key]
    try:
        if case["task"] == "gate":
            bearing = Bearing.model_validate(raw, strict=True)
            if not bearing.reason.strip():
                return "invalid"
            if key == "default":
                return {"none": "miss", "outcome": "false_outcome", "rethink": "pass"}[bearing.effect]
            return "pass" if bearing.effect == "none" else "false_alarm"
        if case["task"] == "checkpoint":
            verdict = Verdict.model_validate(raw, strict=True)
            keys = list(case["outcomes"])
            if (
                not verdict.reasoning.strip()
                or not verdict.checks
                or [c.key for c in verdict.checks] != keys[: len(verdict.checks)]
            ):
                return "invalid"
            settled = ordered_answer(keys, verdict.checks)
            expected = "unclear" if key == "rumor" else "b"
            if key == "rumor" and any(c.holds != "unknown" for c in verdict.checks):
                return "wrong_outcome"
            if settled != expected or verdict.answer != expected:
                return "wrong_outcome"
            return "pass"
        finding = Finding.model_validate(raw, strict=True)
        if not finding.claim.strip():
            return "invalid"
        (checked,) = cite.quoted([finding.model_dump()], json.dumps(case["memo"]), state="complete")
        return "pass" if checked["quote_status"] == "memo" else "bad_quote"
    except ValidationError:
        return "invalid"


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def read(path):
    run = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(run, dict) or run.get("suite") != SUITE:
        raise ValueError("missing or incompatible suite")
    answers = run.get("answers")
    if not isinstance(answers, dict) or answers.keys() - CASES.keys():
        raise ValueError("expected answers keyed by known case IDs")
    if not isinstance(run.get("version"), str) or not run["version"].strip():
        raise ValueError("expected a version label")
    return run


def report(run):
    answers = run["answers"]
    scores = {key: score(key, answers.get(key)) for key in CASES}
    return {
        "version": run["version"],
        "total": len(scores),
        "omitted": sorted(CASES.keys() - answers.keys()),
        "counts": Counter(scores.values()),
        "cases": scores,
    }


def compare(before, after):
    a, b = report(before), report(after)
    return {
        "synthetic_cases": True,
        "suite": SUITE,
        "task_totals": Counter(c["task"] for c in CASES.values()),
        "before": a,
        "after": b,
        "regressions": [k for k in CASES if a["cases"][k] == "pass" != b["cases"][k]],
        "improvements": [k for k in CASES if b["cases"][k] == "pass" != a["cases"][k]],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cases", action="store_true")
    mode.add_argument("--example", action="store_true")
    parser.add_argument("files", type=Path, nargs="*")
    args = parser.parse_args()
    if args.cases and not args.files:
        result = {"suite": SUITE, "cases": CASES}
    elif args.example and not args.files:
        result = example()
    elif len(args.files) == 2 and not (args.example or args.cases):
        try:
            result = compare(*(read(path) for path in args.files))
        except (OSError, ValueError) as error:
            parser.error(str(error))
    else:
        parser.error("use --cases, --example, or BEFORE.json AFTER.json")
    print(json.dumps(result, ensure_ascii=False, indent=2))

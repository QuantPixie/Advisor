"""The advisors, as a tool a Codex run can call: one run-local MCP server, started in the run's directory.

Claude Code lets a run hand a question to a subagent on another model; Codex has no such thing for a
model chosen per call. So a run that may consult is given this small server instead. Its one tool,
``consult``, puts the question to the advisor named, a model opencodex serves, under the advisor's
prompt and at the effort chosen in Settings, through opencodex's own ``/v1/responses``; each advisor
is asked once per run. Who may be asked, and how, is in ``advisors.json`` in the run's directory,
written by ``llm.py`` (``prepare``); every opinion given and the tokens it took are written to
``advisors-log.jsonl`` beside it, for ``llm.py`` to put into the reply and its receipt.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from advisor import metering, model_options
from advisor.toolserver import respond

SERVER = "advisors"
TOOL = "consult"
DATA_FILE = "advisors.json"
LOG = "advisors-log.jsonl"


def prepare(
    workdir: str,
    *,
    base_url: str,
    token: str,
    panel: dict[str, str],
    prompt: str,
    effort: str,
    seconds: float,
    heads: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Write who may be asked into the run's directory; the MCP server entry that offers them."""
    settings = {
        "base_url": base_url.rstrip("/"),
        "token": token,
        "panel": panel,
        "heads": heads or {},
        "prompt": prompt,
        "effort": effort,
        "seconds": seconds,
    }
    with (Path(workdir) / DATA_FILE).open("x", encoding="utf-8") as stream:
        json.dump(settings, stream, ensure_ascii=False)
    return {
        "type": "stdio",
        "command": sys.executable,
        "args": ["-m", "advisor.consult"],
        "timeout": int((seconds + 15) * 1000),
    }


def opinions(workdir: str) -> list[dict[str, Any]]:
    """What the advisors said in a run, in the order they answered."""
    with contextlib.suppress(OSError):
        lines = (Path(workdir) / LOG).read_text(encoding="utf-8").splitlines()
        return [row for row in map(_row, lines) if row]
    return []


def _row(line: str) -> dict[str, Any] | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def spec(panel: dict[str, str]) -> dict[str, Any]:
    names = sorted(panel)
    return {
        "name": TOOL,
        "description": (
            "Put a hard question to a senior advisor and get their opinion. The advisor cannot see your "
            "material, so the question has to stand on its own: what has to be judged, the key facts and "
            "figures, the conclusion you lean towards, and what you are unsure of. Each advisor may be asked "
            "only once. Advisors to choose from: " + ", ".join(f"{name} ({panel[name]})" for name in names)
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "advisor": {"type": "string", "enum": names, "description": "The advisor's name"},
                "question": {"type": "string", "description": "The question, standing on its own"},
            },
            "required": ["advisor", "question"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    }


def _answer(body: Any) -> tuple[str, dict[str, Any]]:
    """The text of a Responses answer and the tokens it reports."""
    said = [
        part.get("text") or ""
        for item in (body.get("output") or [] if isinstance(body, dict) else [])
        if isinstance(item, dict) and item.get("type") == "message"
        for part in item.get("content") or []
        if isinstance(part, dict) and part.get("type") in ("output_text", "text")
    ]
    usage = body.get("usage") if isinstance(body, dict) and isinstance(body.get("usage"), dict) else {}
    text = (
        "".join(said).strip()
        if isinstance(body, dict) and body.get("status", "completed") == "completed"
        else ""
    )
    return text, metering.openai_usage(usage)


def _request(model: str, instructions: str, question: str, effort: str, head: str = "") -> dict[str, Any]:
    content = [{"role": "user", "content": [{"type": "input_text", "text": question}]}]
    request: dict[str, Any] = {"model": model, "input": content, "stream": False, "store": False}
    if verbosity := model_options.verbosity("advisor", head or model, "codex"):
        content.insert(0, {"role": "developer", "content": [{"type": "input_text", "text": instructions}]})
        request["text"] = {"verbosity": verbosity}
    else:
        request["instructions"] = instructions
    if effort:
        request["reasoning"] = {"effort": effort}
    return request


async def serve(settings: dict[str, Any]) -> None:
    panel: dict[str, str] = settings["panel"]
    asked: set[str] = set()
    out = asyncio.Lock()

    async def call(name: str, given: dict[str, Any]) -> tuple[str, bool]:
        advisor, question = str(given.get("advisor") or ""), str(given.get("question") or "").strip()
        if advisor not in panel:
            return f"There is no advisor named {advisor}. Choose from: {', '.join(panel)}", True
        if not question:
            return "The question is empty", True
        if advisor in asked:
            return f"{advisor} has been asked already, and each advisor may be asked only once", True
        asked.add(advisor)
        model = panel[advisor]
        head = settings.get("heads", {}).get(model, model)
        effort = model_options.supported_effort(head, "codex", settings.get("effort") or "")
        request = _request(model, settings["prompt"], question, effort, head)
        row: dict[str, Any] = {
            "advisor": advisor,
            "model": model,
            "question": question,
            "effort": effort,
            "conversation": str(uuid4()),
            "prompt_hash": metering.fingerprint(settings["prompt"]),
            "tools_hash": metering.fingerprint([]),
            "schema_hash": metering.fingerprint(None),
            "verbosity": model_options.verbosity("advisor", head, "codex"),
            "attachments": False,
            "search": False,
        }
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=settings["seconds"], trust_env=False) as client:
                answer = await client.post(
                    settings["base_url"] + "/v1/responses",
                    headers={
                        "Authorization": f"Bearer {settings['token']}",
                        "session_id": row["conversation"],
                    },
                    json=request,
                )
            body = answer.json()
            opinion, row["usage"] = _answer(body)
            if isinstance(body, dict):
                row["served_model"] = metering.identifier(body.get("model"))
            if answer.status_code >= 400:
                detail = (body.get("error") or {}).get("message") if isinstance(body, dict) else ""
                raise RuntimeError(f"HTTP {answer.status_code} {detail or ''}".strip())
            if isinstance(body, dict) and body.get("status", "completed") != "completed":
                raise RuntimeError("the advisor's answer was not completed")
            if not opinion:
                raise RuntimeError("the advisor gave no text")
        except (httpx.HTTPError, ValueError, RuntimeError) as error:
            row["error"] = str(error) or type(error).__name__
            return f"{advisor} could not be asked: {row['error']}. Go on without this opinion.", True
        else:
            row["opinion"] = opinion
            return opinion, False
        finally:
            row["seconds"] = round(time.monotonic() - started, 3)
            _log(row)

    async def handle(message: Any) -> None:
        response = await respond(
            message, server="quantpixie-advisor-advisors", tools=[spec(panel)], call=call
        )
        if response is not None:
            async with out:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()

    reader = asyncio.StreamReader(limit=1 << 24)
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    working: set[asyncio.Task] = set()
    while line := await reader.readline():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        task = asyncio.create_task(handle(message))  # two advisors may be asked at once
        working.add(task)
        task.add_done_callback(working.discard)
    await asyncio.gather(*working, return_exceptions=True)


def _log(row: dict[str, Any]) -> None:
    with contextlib.suppress(OSError), Path(LOG).open("a", encoding="utf-8") as log:
        log.write(json.dumps(row, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    with Path(DATA_FILE).open(encoding="utf-8") as stream:
        asyncio.run(serve(json.load(stream)))

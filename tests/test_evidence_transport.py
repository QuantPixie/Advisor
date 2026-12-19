import asyncio
import json
from pathlib import Path
from typing import Any

from advisor import evidence, timing
from advisor import llm as llm_module
from advisor.llm import Job, OpencodexBackend

COLUMNS = ["symbol", "expiry", "kind", "strike", "delta", "bid"]


def chain(count: int) -> dict[str, Any]:
    rows = [[f"OPT{i}", "2029-01-19", "call", 90 + i / 100, 0.85, 61.05] for i in range(count)]
    return {
        "company": {"name": "例子"},
        "options": {
            "signals": {"spread": 1.15},
            "full_chain": {"source": "example", "complete": False, "columns": COLUMNS, "rows": rows},
        },
    }


def prompt(data, suffix=""):
    return evidence.MATERIAL + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + suffix


def test_small_chain_stays_inline_with_no_side_effect(tmp_path):
    original = prompt(chain(2), "\n查证备忘：维持原样")
    assert evidence.attach(original, str(tmp_path)) == (original, None)
    assert not list(tmp_path.iterdir())


def test_evidence_page_preserves_byte_limit_order_and_exact_matches(monkeypatch):
    monkeypatch.setattr(evidence, "PAGE_BYTES", 25)
    rows = [["重复合约一"], ["重复合约一"], ["third"]]
    chain_data = {"columns": ["contract"], "rows": rows}
    catalogs = {"trigger_news": [{"ref": ref[0]} for ref in rows]}

    def page(reader, data, args):
        result, error = reader(data, args)
        assert not error
        return json.loads(result)

    for reader, data, args, field in (
        (evidence.option_rows, chain_data, {}, ["重复合约一"]),
        (evidence.news_catalog, catalogs, {"catalog": "trigger_news"}, {"ref": "重复合约一"}),
    ):
        first = page(reader, data, args)
        assert (first["rows"], first["matching_rows"], first["next_offset"]) == ([field], 3, 1)
        second = page(reader, data, args | {"offset": 1})
        assert (second["rows"], second["matching_rows"], second["next_offset"]) == ([field], 3, 2)
        beyond = page(reader, data, args | {"offset": 30})
        assert (beyond["rows"], beyond["matching_rows"], beyond["next_offset"]) == ([], 3, None)
    exact = page(evidence.option_rows, chain_data, {"contract": rows[0][0], "offset": 1})
    assert (exact["rows"], exact["matching_rows"], exact["next_offset"]) == ([rows[1]], 2, None)


async def test_large_chain_reaches_the_run_as_a_private_complete_paginated_attachment(tmp_path):
    data = chain(4937)
    expected = data["options"]["full_chain"]["rows"]
    original = prompt(data, "\n查证备忘：保留\n计划接着写")
    assert len(original.encode()) > evidence.INLINE_BYTES

    shown, command = evidence.attach(original, str(tmp_path))
    assert command
    assert shown.endswith("\n查证备忘：保留\n计划接着写")
    parsed = json.loads(shown.removeprefix(evidence.MATERIAL).splitlines()[0])
    receipt = parsed["options"].pop("full_chain")
    assert receipt["columns"] == COLUMNS and receipt["complete"] is False and "rows" not in receipt
    assert receipt["expiry_counts"] == {"2029-01-19": len(expected)}
    data["options"].pop("full_chain")
    assert parsed == data

    requests = [
        {"id": 1, "method": "tools/list"},
        {
            "id": 2,
            "method": "tools/call",
            "params": {"name": evidence.READ, "arguments": {"contract": expected[-1][0]}},
        },
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": evidence.READ, "arguments": {"path": "/etc/passwd"}},
        },
    ]
    proc = await asyncio.create_subprocess_exec(
        command["command"],
        *command["args"],
        cwd=tmp_path,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    outbound = "".join(json.dumps({"jsonrpc": "2.0", **req}) + "\n" for req in requests)
    stdout, _ = await proc.communicate(outbound.encode())
    tools, last, refused = [json.loads(line)["result"] for line in stdout.splitlines()]
    assert [tool["name"] for tool in tools["tools"]] == [evidence.READ]
    assert json.loads(last["content"][0]["text"])["rows"] == [expected[-1]]
    assert refused["isError"] and proc.returncode == 0

    with (tmp_path / evidence.DATA_FILE).open() as stream:
        attached = json.load(stream)
    walked, offset = [], 0
    while offset is not None:
        returned, error = evidence.option_rows(attached, {"offset": offset, "expiry_from": "2029-01-19"})
        page = json.loads(returned)
        assert not error and page["matching_rows"] == len(expected)
        offset = page["next_offset"]
        walked.extend(page["rows"])
    assert walked == expected


async def test_opencodex_supplies_attachment_to_both_research_and_judgment(tmp_path, monkeypatch):
    class Proxy:
        async def ensure(self):
            return "http://127.0.0.1:10101"

        async def models(self):
            return [{"id": "model-example"}]

    backend = OpencodexBackend(Proxy(), {}, tmp_path / "profile", harness="claude")  # type: ignore[arg-type]
    seen = []
    recent = [{"ref": f"n{i}", "headline": f"新闻 {i}", "summary": "报道摘要。" * 20} for i in range(100)]

    async def fake_run(command, shown, workdir, seconds, setting, heard):
        route = json.loads(command[command.index("--mcp-config") + 1])["mcpServers"]
        tools = command[command.index("--allowedTools") + 1].split(",")
        assert route[evidence.SERVER]["type"] == "stdio"
        assert "tools" not in route[evidence.SERVER]
        assert {evidence.TOOL, evidence.CATALOG_TOOL} <= set(tools)
        assert not any(x in tools for x in ("Read", "Bash"))
        with (Path(workdir) / evidence.DATA_FILE).open() as stream:
            assert json.load(stream) == {
                "columns": COLUMNS,
                "rows": chain(4937)["options"]["full_chain"]["rows"],
                "catalogs": {"recent_news": recent},
            }
        seen.append((shown, tools, Path(workdir)))
        (Path(workdir) / evidence.READ_LOG).write_text('{"tool":"news_catalog","ok":true,"offset":20}\n')
        result = {"findings": [], "unverified": ["证据不足"]} if "WebSearch" in tools else {"answer": "yes"}
        return 0, json.dumps({"type": "result", "subtype": "success", "structured_output": result}), ""

    monkeypatch.setattr(llm_module, "_run", fake_run)
    monkeypatch.setattr(llm_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    original = prompt(chain(4937) | {"recent_news": recent}, "\n计划说明保留。")
    attempt = timing.Attempt()
    with timing.using_attempt(attempt):
        reply = await backend.complete(
            "JOB", original, {"type": "object"}, Job("analysis", "m", "medium", True)
        )
    calls = [span for span in attempt.stages if span["name"] == "model_call"]
    assert {span["task"] for span in calls} == {"analysis", "research"}
    assert all(
        span["evidence_reads"] == [{"tool": "news_catalog", "ok": True, "offset": 20}] for span in calls
    )

    (research, research_tools, research_dir), (judgment, judgment_tools, judgment_dir) = seen
    assert "WebSearch" in research_tools and "证据不足" not in research
    assert "WebSearch" not in judgment_tools and "证据不足" in judgment
    assert all("计划说明保留" in text for text in (research, judgment))
    assert not research_dir.exists() and not judgment_dir.exists()
    assert json.loads(reply.text) == {"answer": "yes"}


def story(ref, body):
    return {
        "ref": ref,
        "title": f"原标题 {ref}",
        "summary": "来源原摘要",
        "url": f"https://example.invalid/{ref}",
        "excerpt": body,
    }


async def test_long_trigger_text_is_available_to_the_end_even_without_a_chain(tmp_path):
    body = "原文甲\n" * 22_000 + "原文末尾🟢"
    first, short = story("n123", body), story("n124", "简短正文")
    original = prompt({"options": None, "trigger_news": [first, short]}, "\n后续提示")
    assert len(original.encode()) > evidence.INLINE_BYTES
    shown, command = evidence.attach(original, str(tmp_path))
    assert command and len(shown.encode()) < evidence.INLINE_BYTES
    assert shown.endswith("\n后续提示") and "原文甲" not in shown
    excerpt, preserved = json.JSONDecoder().raw_decode(shown.removeprefix(evidence.MATERIAL))[0][
        "trigger_news"
    ]
    info = excerpt.pop("excerpt_attachment")
    assert excerpt == {k: v for k, v in first.items() if k != "excerpt"}
    assert info["tool"] == evidence.NEWS_TOOL and info["characters"] == len(body)
    assert preserved == short
    proc = await asyncio.create_subprocess_exec(
        command["command"],
        *command["args"],
        cwd=tmp_path,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout

    async def call(method, params):
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode() + b"\n"
        )
        await proc.stdin.drain()
        return json.loads(await proc.stdout.readline())["result"]

    listed = await call("tools/list", {})
    assert [tool["name"] for tool in listed["tools"]] == [evidence.NEWS]
    restored, offset = [], 0
    while offset is not None:
        result = await call(
            "tools/call", {"name": evidence.NEWS, "arguments": {"ref": "n123", "offset": offset}}
        )
        assert not result["isError"]
        page = json.loads(result["content"][0]["text"])
        assert page["characters"] == len(body) and page["offset"] == offset
        restored.append(page["text"])
        offset = page["next_offset"]
    assert "".join(restored) == body
    proc.stdin.close()
    assert await proc.wait() == 0


def test_news_remains_inline_if_moving_rows_is_enough(tmp_path):
    inline = [story("n1", "原文。" * 4000)]
    shown, command = evidence.attach(prompt(chain(4937) | {"trigger_news": inline}), str(tmp_path))
    assert command and json.loads(shown.removeprefix(evidence.MATERIAL))["trigger_news"] == inline
    assert "news" not in json.loads((tmp_path / evidence.DATA_FILE).read_text())


def test_oversize_nonpageable_material_is_marked_and_never_silently_cut(tmp_path):
    recent = [{"summary": "新闻卡片" * 18_000}]
    shown, command = evidence.attach(prompt({"recent_news": recent}), str(tmp_path))
    given = json.loads(shown.removeprefix(evidence.MATERIAL))
    assert command is None and given["recent_news"] == recent
    notice = given["evidence_delivery"]
    assert notice["status"] == "over_inline_budget"
    assert notice["inline_bytes_before_notice"] > notice["target_inline_bytes"]
    assert not list(tmp_path.iterdir())


def test_combined_attachment_moves_only_the_longest_excerpt_needed(tmp_path):
    retained = story("n1", "已知" * 560)
    moved = story("n2", "长正文" * 800)
    given = chain(500) | {"trigger_news": [retained, moved]}
    shown, command = evidence.attach(prompt(given), str(tmp_path), evidence.DEFAULTS | {"inline_bytes": 7000})
    assert command
    continued = json.loads(shown.removeprefix(evidence.MATERIAL))
    assert continued["trigger_news"][0] == retained
    assert "excerpt" not in continued["trigger_news"][1]
    attached = json.loads((tmp_path / evidence.DATA_FILE).read_text())
    assert attached["news"] == {"n2": moved["excerpt"]}
    assert attached["rows"] == given["options"]["full_chain"]["rows"]


async def test_both_news_catalogs_can_be_followed_to_the_end_over_stdio(tmp_path):
    rows = [
        story(f"n{i}", "存档正文。" * 400 + f"正文末尾 {i}")
        | {"published_at": "2026-12-08T09:00:00Z", "importance": 75}
        for i in range(51)
    ]
    recent = [
        {
            "ref": f"n{i}",
            "day": "2026-12-08",
            "headline": f"历史新闻 {i}",
            "summary": "历史摘要。" * 100,
            "importance": 60 if i != 50 else None,
        }
        for i in range(75)
    ]
    shown, command = evidence.attach(
        prompt({"trigger_news": rows, "recent_news": recent}, "\n后续提示"), str(tmp_path)
    )
    assert command and len(shown.encode()) < 15_000
    assert shown.endswith("\n后续提示") and "正文末尾" not in shown and "历史新闻 74" not in shown
    data = json.JSONDecoder().raw_decode(shown.removeprefix(evidence.MATERIAL))[0]
    assert "evidence_delivery" not in data
    for name, original in (("trigger_news", rows), ("recent_news", recent)):
        assert len(data[name]) < len(original)
        assert data["news_catalogs"][name]["rows_by_day"] == {"2026-12-08": len(original)}

    proc = await asyncio.create_subprocess_exec(
        command["command"],
        *command["args"],
        cwd=tmp_path,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout

    async def request(method, params):
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode() + b"\n"
        )
        await proc.stdin.drain()
        return json.loads(await asyncio.wait_for(proc.stdout.readline(), 5))["result"]

    async def read(tool, args):
        result = await request("tools/call", {"name": tool, "arguments": args})
        assert not result["isError"]
        return json.loads(result["content"][0]["text"])

    try:
        tools = await request("tools/list", {})
        assert {tool["name"] for tool in tools["tools"]} == {evidence.NEWS, evidence.CATALOG}
        for name, original in (("trigger_news", rows), ("recent_news", recent)):
            offset, restored = 0, []
            while offset is not None:
                page = await read(evidence.CATALOG, {"catalog": name, "offset": offset})
                assert page["offset"] == offset and page["matching_rows"] == len(original)
                restored.extend(page["rows"])
                offset = page["next_offset"]
            expected = (
                [
                    {k: v for k, v in row.items() if k != "excerpt"}
                    | {"excerpt_characters": len(row["excerpt"])}
                    for row in original
                ]
                if name == "trigger_news"
                else original
            )
            assert restored == expected
        last = await read(evidence.CATALOG, {"catalog": "trigger_news", "ref": "n50", "min_importance": 70})
        assert last["rows"][0]["ref"] == "n50" and last["next_offset"] is None
        missing = await read(evidence.CATALOG, {"catalog": "recent_news", "ref": "n50", "min_importance": 0})
        assert missing["matching_rows"] == 0
        found = await read(
            evidence.CATALOG, {"catalog": "recent_news", "query": "历史新闻 74", "day_from": "2026-12-08"}
        )
        assert found["rows"] == [recent[-1]]
        part = await read(evidence.NEWS, {"ref": "n50"})
        tail = await read(evidence.NEWS, {"ref": "n50", "offset": part["next_offset"]})
        assert part["text"] + tail["text"] == rows[-1]["excerpt"] and tail["next_offset"] is None
        denied = await request("tools/call", {"name": evidence.CATALOG, "arguments": {"path": "/etc/passwd"}})
        assert denied["isError"]
    finally:
        proc.stdin.close()
        assert await asyncio.wait_for(proc.wait(), 5) == 0
    reads = [json.loads(line) for line in (tmp_path / evidence.READ_LOG).read_text().splitlines()]
    assert reads[-1] == {"tool": evidence.CATALOG, "ok": False}
    assert any(r.get("catalog") == "recent_news" and r["offset"] > 0 and r["rows_returned"] for r in reads)
    assert any(r.get("ref") == "n50" and r["offset"] > 0 and r["characters_returned"] for r in reads)
    assert all(not (r.keys() & {"query", "text", "rows", "path"}) for r in reads)

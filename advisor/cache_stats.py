"""Cache coverage is counted in request attempts. Latency and output samples are whole calls."""

from __future__ import annotations

import math
from typing import Any

from .metering import count, millis


def _percentiles(samples: list[float]) -> dict[str, Any]:
    samples.sort()
    size = len(samples)
    return {"n": size} | {
        f"p{p}": samples[math.ceil(size * p / 100) - 1] if size else None for p in (50, 90, 95)
    }


def _ratio(part: int, total: int) -> float | None:
    return part / total if total else None


class CacheStats:
    def __init__(self) -> None:
        self.requests = self.observed = self.synthesized = 0
        self.inputs = self.read_inputs = self.write_inputs = 0
        self.read = self.write = 0
        self.short: int | None = None
        self.long: int | None = None
        self.first_inputs = self.followup_inputs = 0
        self.first_read = self.followup_read = 0
        self.input_cost: float | None = None
        self.page_reads = 0
        self.pages: set[str] = set()
        self.routes: dict[tuple, dict] = {}
        self.samples: dict[str, list] = {
            "first_output_ms": [],
            "duration_ms": [],
            "output_tokens": [],
            "reasoning_tokens": [],
        }

    def call(self, row: dict, attempts: list[dict]) -> None:
        if row.get("task") == "reading" and (page := row.get("page_hash")):
            self.page_reads += 1
            self.pages.add(page)
        if millis(row.get("seconds")) is not None:
            self.samples["duration_ms"].append(round(row["seconds"] * 1000, 3))
        first = millis(row.get("first_output_ms"))
        if first is None:
            first = millis(attempts[0].get("first_output_ms"))
        if first is not None:
            self.samples["first_output_ms"].append(first)
        for name in ("output_tokens", "reasoning_tokens"):
            total = count(row.get(name))
            if total is None and all(count(part.get(name)) is not None for part in attempts):
                total = sum(part[name] for part in attempts)
            if total is not None:
                self.samples[name].append(total)

    def request(self, row: dict, input_cost: float | None) -> None:
        self.requests += 1
        if input_cost is not None:
            self.input_cost = (self.input_cost or 0) + input_cost
        key = (row.get("model", ""), row.get("provider", ""), row.get("channel", ""), row.get("fast"))
        if key not in self.routes:
            self.routes[key] = {
                "model": key[0],
                "provider": key[1],
                "channel": key[2],
                "fast": key[3],
                "requests": 0,
                "tokens": 0,
            }
        route = self.routes[key]
        route["requests"] += 1
        route["tokens"] += row.get("tokens") or 0

        if row.get("cache_source") == "synthesized":
            self.synthesized += 1
            return
        given = row.get("input_tokens")
        read, write = row.get("cache_read_tokens"), row.get("cache_write_tokens")
        if row.get("cache_source") != "observed" or given is None or (read is None and write is None):
            return
        self.observed += 1
        total = given + (read or 0) + (write or 0)
        self.inputs += total
        if read is not None:
            self.read_inputs += total
            self.read += read
            if row.get("request_index") == 0:
                self.first_inputs += total
                self.first_read += read
            elif row.get("request_index") is not None:
                self.followup_inputs += total
                self.followup_read += read
        if write is not None:
            self.write_inputs += total
            self.write += write
            if row.get("cache_write_30m_tokens") is not None:
                self.short = (self.short or 0) + row["cache_write_30m_tokens"]
            if row.get("cache_write_12h_tokens") is not None:
                self.long = (self.long or 0) + row["cache_write_12h_tokens"]

    def summary(self) -> dict[str, Any]:
        repeats = self.page_reads - len(self.pages)
        return {
            "page_reads": self.page_reads,
            "repeat_page_reads": repeats,
            "repeat_page_rate": _ratio(repeats, self.page_reads),
            "requests": self.requests,
            "observed": self.observed,
            "synthesized": self.synthesized,
            "unknown": self.requests - self.observed - self.synthesized,
            "coverage": _ratio(self.observed, self.requests),
            "input_tokens": self.inputs,
            "input_cost": self.input_cost,
            "read_tokens": self.read if self.read_inputs else None,
            "write_tokens": self.write if self.write_inputs else None,
            "read_input_tokens": self.read_inputs,
            "write_input_tokens": self.write_inputs,
            "read_rate": _ratio(self.read, self.read_inputs),
            "write_rate": _ratio(self.write, self.write_inputs),
            "write_30m_tokens": self.short,
            "write_12h_tokens": self.long,
            "first_read_rate": _ratio(self.first_read, self.first_inputs),
            "followup_read_rate": _ratio(self.followup_read, self.followup_inputs),
            "first_input_tokens": self.first_inputs,
            "followup_input_tokens": self.followup_inputs,
            "routes": sorted(self.routes.values(), key=lambda row: -row["tokens"]),
            **{name: _percentiles(samples) for name, samples in self.samples.items()},
        }

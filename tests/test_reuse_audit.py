"""The offline review keeps gate decisions separate from reuse in saved reports."""

import json
import subprocess
import sys
from pathlib import Path

from advisor.util import iso, utcnow

AUDIT = Path(__file__).resolve().parents[1] / "tests/support/reuse_audit.py"


def test_reuse_audit_counts_and_samples_the_right_populations(store, tmp_path):
    now = iso(utcnow())
    common = {
        "symbol": "EX",
        "created_at": now,
        "trigger": "news",
        "news_ids": [],
        "stance": "hold",
        "conviction": 50,
        "importance": 50,
        "headline": "private headline",
        "analysis": {},
        "context": {},
    }
    original = store.add_advisory(common)
    reused = store.add_advisory(common | {"context": {"research": {"reused_from": original}}})
    store.add_advisory(common | {"created_at": "2020-01-01T00:00:00Z"})
    for outcome in ("applied", "applied", "shadow", "passed", "unavailable"):
        store.add_jev_decision("research", outcome)
    store.add_jev_decision("screen", "applied", news_id=11)
    store.add_jev_decision("screen", "shadow", news_id=12)
    store.add_jev_decision("same_story", "applied", news_id=13, symbol="EX", note="restatement")
    store.add_jev_decision("same_story", "passed", news_id=14, symbol="EX", note="development")
    result = subprocess.run(
        [sys.executable, str(AUDIT), str(tmp_path / "test.sqlite3"), "--since", "2021-01-01T00:00:00Z"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "private headline" not in result.stdout
    report = json.loads(result.stdout)
    assert report["retained_research_decisions"] == {"applied": 2, "passed": 1, "shadow": 1, "unavailable": 1}
    assert (report["saved_with_reused_memo"], report["saved_advisories"]) == (1, 2)
    assert report["by_symbol_and_trigger"] == [{"symbol": "EX", "trigger": "news", "reused": 1, "saved": 2}]
    samples = {group["kind"]: group["sample"] for group in report["review"]}
    assert samples["saved_reuse"] == [{"advisory_id": reused, "previous_advisory_id": original}]
    assert [row["lead_news_id"] for row in samples["screen"]] == [11]
    assert [row["lead_news_id"] for row in samples["same_story"]] == [13]

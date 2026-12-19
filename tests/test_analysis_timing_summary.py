"""Which attempts and which news deliveries count in the timing baseline."""

from datetime import timedelta

import pytest

from advisor.util import iso, parse_iso

START = "2026-12-05T12:00:00Z"


def test_advisory_timing_includes_earlier_failures_and_old_reports_need_no_history(store):
    assert store.advisory_timing(17) is None
    store.queue_timing("job", "EX", "news", "live", "revision", START, [])
    store.execute("UPDATE analysis_jobs SET news_at = ? WHERE id = 'job'", (START,))
    store.start_attempt_timing("job", "first", 1, START, 1.0)
    stage = {"id": "first/1", "name": "model", "state": "timeout", "seconds": 4.0}
    store.finish_attempt_timing("job", "first", "timeout", "retry", 5.0, 4.0, [stage], None, None)
    store.start_attempt_timing("job", "second", 2, START, 2.0)
    store.finish_attempt_timing(
        "job", "second", "succeeded", "succeeded", 8.0, 7.0, [], 17, "2026-12-05T12:00:16.234Z"
    )
    details = store.advisory_timing(17)
    assert details["job_id"] == "job" and details["news_to_alert_seconds"] == 16.234
    assert [(a["id"], a["number"], a["state"], a["stages"]) for a in details["attempts"]] == [
        ("first", 1, "timeout", [stage]),
        ("second", 2, "succeeded", []),
    ]


def test_timing_summary_counts_attempts_and_delays_with_distinct_live_job_denominators(store):
    # Millisecond jobs queued in the first included second must be counted.
    queued = "2026-12-05T12:00:00.400Z"
    for i in range(30):
        job = str(i)
        store.queue_timing(job, "EX", "news", "live", "v1", queued, [])
        store.execute("UPDATE analysis_jobs SET news_at = ? WHERE id = ?", (START, job))
        store.start_attempt_timing(job, f"{job}-1", 1, queued, 0.2)
        alert_time = iso(parse_iso(START) + timedelta(seconds=i))
        if i == 0:
            store.finish_attempt_timing(job, f"{job}-1", "retry", "retry", 1, 0.75, [], None, None)
            store.start_attempt_timing(job, "again", 2, queued, 10)
            attempt = "again"
        else:
            attempt = f"{job}-1"
        if i == 29:
            # 30 attempts have failed/succeeded, but they are from only 29 jobs.
            before = store.analysis_timing_summary(START, "live")
            assert before["failure_rate"] is None and before["unfinished_jobs"] == 1
            assert before["news_to_alert_seconds"] == {"count": 29, "p50": None, "p90": None}
        store.finish_attempt_timing(job, attempt, "succeeded", "succeeded", 8, 5, [], i + 1, alert_time)

    # Include a failure that never wrote an advisory, plus cancelled/skipped jobs and a waiting job.
    for job, state in (("error", "failed"), ("aborted", "cancelled"), ("deferred", "skipped")):
        store.queue_timing(job, "EX", "news", "live", "v1", queued, [])
        store.start_attempt_timing(job, job, 1, queued, 0.2)
        store.finish_attempt_timing(job, job, state, state, 1, 0, [], None, None)
    store.queue_timing("waiting", "EX", "news", "live", "v1", queued, [])
    # Only jobs in the same cohort contribute, including to the minimum sample threshold.
    store.queue_timing("merged", "EX", "news", "live", "v1", queued, [])
    store.close_queued_timing("merged", "merged", "waiting")
    store.queue_timing("older", "EX", "news", "live", "v1", "2026-12-05T11:59:59.999Z", [])
    store.queue_timing("demo", "EX", "news", "simulated", "v1", queued, [])
    store.queue_timing("manual", "EX", "manual", "live", "v1", queued, [])
    summary = store.analysis_timing_summary(START, "live", "news")
    assert summary["job_count"] == 34 and summary["unfinished_jobs"] == 1
    assert summary["attempts"] == 34 and summary["attempts_with_outcome"] == 32
    assert summary["failed_attempts"] == 2 and summary["failure_rate"] == pytest.approx(2 / 32)
    assert summary["model_seconds"] == pytest.approx(150.75)
    assert summary["news_to_alert_seconds"] == {"count": 30, "p50": 14.5, "p90": 26.1}
    assert (summary["data_mode"], summary["trigger"]) == ("live", "news")
    store.execute("UPDATE analysis_jobs SET news_at = '2030-01-01T00:00:00Z' WHERE id = '12'")
    assert store.analysis_timing_summary(START, "live")["news_to_alert_seconds"]["p90"] is None
    store.execute("UPDATE analysis_jobs SET data_mode = 'simulated' WHERE data_mode = 'live'")
    demo = store.analysis_timing_summary(START, "simulated")
    assert demo["failure_rate"] is None
    assert store.advisory_timing(13)["news_to_alert_seconds"] is None

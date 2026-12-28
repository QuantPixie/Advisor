"""SQLite persistence. One file, one connection, every SQL statement in this module."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager, nullcontext, suppress
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path
from statistics import median, quantiles
from typing import Any

from . import fact_history, forecasts, metering, notice_timing, timing, wording
from .analytics import intraday as day_rules
from .analytics.credibility import JEV_UNRELATED
from .analytics.ticket import describe_standing
from .event_policy import OFFICIAL
from .util import iso, parse_iso, utcnow

# Watches for a new text in a signed window (``event_watch.CURRENT_SOURCES``, which a test holds
# this to): one decision an event, and one such window a stock in an account across both.
CURRENT_WATCHES = ("sec_event", "rtpr_wire", "event_bundle")

log = logging.getLogger("advisor")

# Version zero covers databases from before schema numbering. Never migrate a newer file backwards.
SCHEMA_VERSION = 1
# A file that has held an order signed to wait for both readings (``event_watches.wait_review``). A
# release that knows only version 1 would ignore the term and send on the first reading, so it must not
# open the file. A file without such an order stays at 1, and the release before can still open it.
WAITING_SCHEMA = NEWEST_SCHEMA = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    section TEXT PRIMARY KEY,
    value   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_changes (
    id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL,
    record_id INTEGER NOT NULL, advisory_id INTEGER, previous_advisory_id INTEGER,
    step_id TEXT, previous_step_id TEXT, before_value TEXT, after_value TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS audit_by_symbol ON audit_changes(symbol,at);
CREATE INDEX IF NOT EXISTS audit_by_record ON audit_changes(kind,record_id,id);

CREATE TABLE IF NOT EXISTS reader_tokens (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL, last_used_at TEXT, binding TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dashboard_sessions (
    digest TEXT PRIMARY KEY,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS community_library (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL, bundle TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS community_undo (
    slot INTEGER PRIMARY KEY CHECK(slot = 1), value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS portfolio_days (
    account_key TEXT NOT NULL, day TEXT NOT NULL, equity REAL NOT NULL, weights TEXT,
    PRIMARY KEY (account_key, day)
);

CREATE TABLE IF NOT EXISTS watchlist (
    symbol     TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    cik        TEXT,
    shares     REAL,
    cost_basis REAL,
    note       TEXT NOT NULL DEFAULT '',
    muted      INTEGER NOT NULL DEFAULT 0,
    added_at   TEXT NOT NULL,
    peers      TEXT NOT NULL DEFAULT '[]',
    sector_etf TEXT NOT NULL DEFAULT '',
    comparison TEXT NOT NULL DEFAULT '{}',
    theme_etf  TEXT NOT NULL DEFAULT '',
    comparison_hint TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS news (
    id           INTEGER PRIMARY KEY,
    uid          TEXT NOT NULL UNIQUE,
    source       TEXT NOT NULL,
    publisher    TEXT NOT NULL DEFAULT '',
    tier         INTEGER NOT NULL DEFAULT 4,
    title        TEXT NOT NULL,
    summary      TEXT NOT NULL DEFAULT '',
    content      TEXT NOT NULL DEFAULT '',
    url          TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL,
    fetched_at   TEXT NOT NULL,
    symbols      TEXT NOT NULL DEFAULT '[]',
    cluster_id   INTEGER,
    status       TEXT NOT NULL DEFAULT 'new',
    importance   INTEGER,
    sentiment    INTEGER,
    event_type   TEXT NOT NULL DEFAULT '',
    summary_zh   TEXT NOT NULL DEFAULT '',
    flags        TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS triage_batches (
    started_at TEXT NOT NULL, finished_at TEXT NOT NULL, stories INTEGER NOT NULL,
    saved INTEGER NOT NULL, error TEXT
);
CREATE INDEX IF NOT EXISTS news_by_time ON news (published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS news_by_status ON news (status, published_at DESC);
CREATE INDEX IF NOT EXISTS news_by_cluster ON news (cluster_id);
CREATE INDEX IF NOT EXISTS news_by_story ON news (COALESCE(cluster_id, id));
CREATE INDEX IF NOT EXISTS news_by_source ON news (source, published_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS news_by_title ON news (title COLLATE NOCASE, published_at DESC);

CREATE TABLE IF NOT EXISTS decision_replays (
    id          INTEGER PRIMARY KEY,
    symbol      TEXT NOT NULL,
    replay_key  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    opened_at   TEXT NOT NULL,
    until_at    TEXT NOT NULL,
    evidence    TEXT NOT NULL,
    UNIQUE (replay_key, opened_at)
);
CREATE INDEX IF NOT EXISTS decision_replays_active ON decision_replays (until_at);
CREATE INDEX IF NOT EXISTS decision_replays_key ON decision_replays (replay_key, id DESC);
CREATE INDEX IF NOT EXISTS decision_replays_symbol ON decision_replays (symbol, opened_at DESC);

CREATE TABLE IF NOT EXISTS decision_replay_marks (
    replay_id INTEGER NOT NULL REFERENCES decision_replays (id) ON DELETE CASCADE,
    name      TEXT NOT NULL,
    seen_at   TEXT NOT NULL,
    reading   TEXT NOT NULL,
    PRIMARY KEY (replay_id, name)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS news_symbols (
    symbol  TEXT NOT NULL,
    news_id INTEGER NOT NULL REFERENCES news (id) ON DELETE CASCADE,
    PRIMARY KEY (symbol, news_id)
) WITHOUT ROWID;

-- Public attachments from a provider feed. These are separate from the article's trading history.
CREATE TABLE IF NOT EXISTS news_attachments (
    news_id INTEGER PRIMARY KEY REFERENCES news(id) ON DELETE CASCADE,
    files TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS news_versions (
    id            INTEGER PRIMARY KEY,
    news_id       INTEGER NOT NULL REFERENCES news(id) ON DELETE CASCADE,
    received_at   TEXT NOT NULL,
    published_at  TEXT NOT NULL,
    title         TEXT NOT NULL,
    origin        TEXT NOT NULL,
    url           TEXT NOT NULL,
    digest        TEXT NOT NULL,
    body_hash     TEXT NOT NULL,
    revision      TEXT NOT NULL,
    sec_item      TEXT,
    report_period TEXT,
    legacy        INTEGER NOT NULL,
    previous_text TEXT,
    UNIQUE(news_id, digest)
);
-- A missing result is neither noise nor a decision. NULL retry_at requires reader review.
CREATE TABLE IF NOT EXISTS triage_gaps (
    news_id INTEGER PRIMARY KEY REFERENCES news(id) ON DELETE CASCADE,
    version_id INTEGER NOT NULL REFERENCES news_versions(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    retry_at TEXT
);
CREATE TABLE IF NOT EXISTS rtpr_symbol_receipts (
    version_id INTEGER NOT NULL REFERENCES news_versions(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    received_at TEXT NOT NULL,
    PRIMARY KEY(version_id, symbol)
);
CREATE INDEX IF NOT EXISTS rtpr_symbol_time ON rtpr_symbol_receipts(received_at);
CREATE INDEX IF NOT EXISTS versions_by_news ON news_versions(news_id,id);
CREATE TABLE IF NOT EXISTS intraday_runs (
    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, state TEXT NOT NULL,
    spec TEXT NOT NULL, context TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS intraday_one_active ON intraday_runs(active) WHERE active=1;
CREATE TABLE IF NOT EXISTS intraday_funding (
    run_id TEXT PRIMARY KEY REFERENCES intraday_runs(id), revision INTEGER NOT NULL, funding TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intraday_mandates (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES intraday_runs(id), revision INTEGER NOT NULL,
    terms TEXT NOT NULL, funding TEXT NOT NULL, account_id TEXT NOT NULL, paper INTEGER NOT NULL,
    signed_at TEXT NOT NULL, revoked_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS intraday_one_mandate ON intraday_mandates((1)) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS portfolio_priority (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, context TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS portfolio_grants (
    id TEXT PRIMARY KEY, strategy TEXT NOT NULL, account_id TEXT NOT NULL,
    paper INTEGER NOT NULL CHECK(paper=0),
    terms TEXT NOT NULL, funding TEXT NOT NULL, context TEXT NOT NULL, signed_at TEXT NOT NULL,
    seal TEXT NOT NULL, paused_at TEXT, revoked_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS portfolio_one_grant ON portfolio_grants(strategy) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS portfolio_positions (
    id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES portfolio_grants(id), strategy TEXT NOT NULL,
    account_id TEXT NOT NULL, day TEXT NOT NULL, signal TEXT NOT NULL, symbol TEXT NOT NULL,
    state TEXT NOT NULL, version INTEGER NOT NULL, context TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE(strategy,day,signal)
);
CREATE INDEX IF NOT EXISTS portfolio_by_date ON portfolio_positions(day,strategy);
CREATE UNIQUE INDEX IF NOT EXISTS portfolio_owner ON portfolio_positions(symbol)
    WHERE state NOT IN ('miss','closed','manual');
CREATE TABLE IF NOT EXISTS portfolio_children (
    client_order_id TEXT PRIMARY KEY REFERENCES orders(client_order_id),
    position_id TEXT NOT NULL REFERENCES portfolio_positions(id), slot TEXT NOT NULL,
    UNIQUE(position_id,slot)
);
CREATE TABLE IF NOT EXISTS portfolio_sessions (
    strategy TEXT NOT NULL, day TEXT NOT NULL, revision TEXT NOT NULL, roster TEXT NOT NULL,
    PRIMARY KEY(strategy,day)
);
CREATE TABLE IF NOT EXISTS intraday_days (
    run_id TEXT NOT NULL REFERENCES intraday_runs(id), day TEXT NOT NULL, pnl REAL NOT NULL,
    context TEXT NOT NULL, PRIMARY KEY (run_id,day)
);
CREATE TABLE IF NOT EXISTS intraday_cache (
    key TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS intraday_live (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES intraday_runs(id), day TEXT NOT NULL,
    symbol TEXT NOT NULL, state TEXT NOT NULL, context TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS intraday_by_date ON intraday_live(day,id);
CREATE TABLE IF NOT EXISTS intraday_tracks (
    id TEXT PRIMARY KEY, track TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES intraday_runs(id),
    member INTEGER NOT NULL, revision INTEGER NOT NULL, automatic INTEGER NOT NULL,
    account_id TEXT NOT NULL, paper INTEGER NOT NULL, funding TEXT NOT NULL, terms TEXT NOT NULL,
    seal TEXT NOT NULL, signed_at TEXT NOT NULL, revoked_at TEXT, UNIQUE(track, revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS intraday_track_current ON intraday_tracks(track) WHERE revoked_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS intraday_one_per_track ON intraday_live(
    coalesce(json_extract(context,'$.track'),'watch'))
    WHERE state IN ('armed','entry','open','cancel','closing','blocked');
CREATE UNIQUE INDEX IF NOT EXISTS intraday_one_per_symbol ON intraday_live(symbol)
    WHERE state IN ('armed','entry','open','cancel','closing','blocked');
DROP INDEX IF EXISTS intraday_one_trade;
CREATE TABLE IF NOT EXISTS intraday_usage (
    day TEXT PRIMARY KEY, context TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS intraday_news_receipt ON news_versions(received_at,id);


CREATE TABLE IF NOT EXISTS fact_claims (
    version_id    INTEGER NOT NULL REFERENCES news_versions(id) ON DELETE CASCADE,
    topic         TEXT NOT NULL,
    person        TEXT NOT NULL,
    role          TEXT NOT NULL,
    stage         TEXT NOT NULL,
    claim         TEXT NOT NULL,
    occurred_on   TEXT,
    uncertain     INTEGER NOT NULL,
    recall        INTEGER NOT NULL,
    denied        INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS claims_by_version ON fact_claims(version_id);
CREATE INDEX IF NOT EXISTS claims_by_topic ON fact_claims(topic,version_id) WHERE topic!='';

CREATE TABLE IF NOT EXISTS story_links (
    news_id    INTEGER NOT NULL REFERENCES news (id) ON DELETE CASCADE,
    symbol     TEXT NOT NULL,
    earlier_id INTEGER NOT NULL REFERENCES news (id) ON DELETE CASCADE,
    relation   TEXT NOT NULL,
    applied    INTEGER NOT NULL,
    at         TEXT NOT NULL,
    PRIMARY KEY (news_id, symbol)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS advisories (
    id              INTEGER PRIMARY KEY,
    symbol          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    trigger         TEXT NOT NULL,
    news_ids        TEXT NOT NULL DEFAULT '[]',
    stance          TEXT NOT NULL,
    conviction      INTEGER NOT NULL,
    importance      INTEGER NOT NULL,
    headline        TEXT NOT NULL,
    price           REAL,
    benchmark_price REAL,
    analysis        TEXT NOT NULL,
    context         TEXT NOT NULL,
    model           TEXT NOT NULL DEFAULT '',
    plan_multiplier INTEGER NOT NULL DEFAULT 1,
    plan_starting_shares REAL,
    plan_starting_settled TEXT,
    plan_lots       INTEGER NOT NULL DEFAULT 0,
    plan_target_shares INTEGER NOT NULL DEFAULT 0,
    research_memo   TEXT NOT NULL DEFAULT '',
    split_at        TEXT,                    -- units changed, never reuse this plan's prices
    plan_ways       TEXT NOT NULL DEFAULT '{}'  -- how the reader chose to carry out a step
);
CREATE INDEX IF NOT EXISTS advisories_by_symbol ON advisories (symbol, id DESC);
CREATE INDEX IF NOT EXISTS advisories_by_time ON advisories (created_at);

-- Observations only. The in-process scheduler owns the jobs and their retry policy.
CREATE TABLE IF NOT EXISTS analysis_jobs (
    id          TEXT PRIMARY KEY,
    symbol      TEXT NOT NULL,
    trigger     TEXT NOT NULL,
    data_mode   TEXT NOT NULL,
    version     TEXT NOT NULL,
    queued_at   TEXT NOT NULL,
    state       TEXT NOT NULL,
    news_at     TEXT,
    alert_at    TEXT,
    advisory_id INTEGER,
    merged_into TEXT
);
CREATE INDEX IF NOT EXISTS analysis_jobs_by_time ON analysis_jobs (queued_at);
CREATE INDEX IF NOT EXISTS analysis_jobs_by_advisory ON analysis_jobs (advisory_id);

CREATE TABLE IF NOT EXISTS analysis_attempts (
    id            TEXT PRIMARY KEY,
    job_id        TEXT NOT NULL REFERENCES analysis_jobs (id),
    number        INTEGER NOT NULL,
    started_at    TEXT NOT NULL,
    queue_seconds REAL NOT NULL,
    state         TEXT NOT NULL,
    seconds       REAL,
    model_seconds REAL,
    stages        TEXT NOT NULL DEFAULT '[]',
    UNIQUE (job_id, number)
);

CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY,
    created_at  TEXT NOT NULL,
    level       TEXT NOT NULL,
    symbol      TEXT,
    advisory_id INTEGER,
    plan_step   TEXT,
    portfolio_id TEXT,
    event_group TEXT,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    deliveries  TEXT NOT NULL DEFAULT '{}',
    read_at     TEXT
);
CREATE INDEX IF NOT EXISTS alerts_by_time ON alerts (id DESC);
CREATE INDEX IF NOT EXISTS alerts_by_symbol ON alerts (symbol, id DESC);

CREATE TABLE IF NOT EXISTS alert_outbox (
    alert_id    INTEGER NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    channel     TEXT NOT NULL,
    destination TEXT NOT NULL,
    obey_mute   INTEGER NOT NULL,
    trade_result INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'queued',
    attempts    INTEGER NOT NULL DEFAULT 0,
    due_at      TEXT,
    PRIMARY KEY (alert_id, channel)
);
CREATE INDEX IF NOT EXISTS alert_due ON alert_outbox (due_at) WHERE due_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS options_history (
    symbol            TEXT NOT NULL,
    day               TEXT NOT NULL,
    atm_iv            REAL,
    expected_move_pct REAL,
    put_call_volume   REAL,
    put_call_oi       REAL,
    skew              REAL,
    PRIMARY KEY (symbol, day)
) WITHOUT ROWID;

-- Earlier rows have no provenance. Leave them intact for older installations.
CREATE TABLE IF NOT EXISTS options_by_feed (
    source            TEXT NOT NULL,
    symbol            TEXT NOT NULL,
    day               TEXT NOT NULL,
    atm_iv            REAL,
    expected_move_pct REAL,
    put_call_volume   REAL,
    put_call_oi       REAL,
    skew              REAL,
    PRIMARY KEY (source, symbol, day)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS cache (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    fetched_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    id      INTEGER PRIMARY KEY,
    at      TEXT NOT NULL,
    kind    TEXT NOT NULL,
    level   TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL
);

-- What successive analyses have learned about a stock: a standing brief and a dated log.
CREATE TABLE IF NOT EXISTS background (
    symbol     TEXT PRIMARY KEY,
    brief      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS background_notes (
    id          INTEGER PRIMARY KEY,
    symbol      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    date        TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL,   -- event | fact | question | resolved | user
    text        TEXT NOT NULL,
    advisory_id INTEGER,
    archived_at TEXT             -- set when a consolidation folded this note into newer ones
);
CREATE INDEX IF NOT EXISTS idx_background_notes_symbol ON background_notes (symbol, id);

-- What has become of each step of an advisory's plan: whether its condition was met, whether the
-- reader was told, and what they did about it. A step with no row is simply still waiting.
CREATE TABLE IF NOT EXISTS plan_steps (
    advisory_id INTEGER NOT NULL,
    step_id     TEXT NOT NULL,       -- b1.. buys, s1.. stops, t1.. targets, r1.. sales, c1.. events
    symbol      TEXT NOT NULL,
    status      TEXT NOT NULL,       -- waiting | due | done | skipped
    due_at      TEXT,                -- when its condition was met
    reminded_at TEXT,                -- when a checkpoint's advance notice went out
    told_at     TEXT,                -- when the reader was told that it is due
    verdict     TEXT,                -- how an event turned out and who said so, as JSON
    settled_at  TEXT,                -- when the reader marked it done or skipped
    done_by     TEXT,                -- sole order responsible for an automatic completion
    PRIMARY KEY (advisory_id, step_id)
) WITHOUT ROWID;

-- Observations only. Restoring a price line to waiting does not erase a previous trigger. An outcome
-- the reader takes back was never one: ``withdrawn_at``.
CREATE TABLE IF NOT EXISTS execution_triggers (
    id INTEGER PRIMARY KEY,
    advisory_id INTEGER NOT NULL REFERENCES advisories(id) ON DELETE CASCADE,
    step_id TEXT NOT NULL, due_at TEXT NOT NULL, trigger_qty REAL,
    plan_multiplier INTEGER, plan_lots INTEGER, event_ref TEXT, done_by TEXT, withdrawn_at TEXT
);
CREATE INDEX IF NOT EXISTS execution_due ON execution_triggers(advisory_id,step_id,due_at);

-- The probabilities each plan gave its events, as they stood when it was saved. Written once: what a
-- later plan or the reader says of the event never reaches back to them (``forecasts.py``).
CREATE TABLE IF NOT EXISTS forecast_locks (
    advisory_id INTEGER NOT NULL,
    event_id    TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    locked_at   TEXT NOT NULL,
    data_mode   TEXT NOT NULL,
    model       TEXT NOT NULL,
    position    INTEGER NOT NULL,       -- where in the plan the event stands
    fact        TEXT NOT NULL,          -- the same event in any plan
    definition  TEXT NOT NULL,          -- a fingerprint of what was asked and of its outcomes
    chances     TEXT NOT NULL,          -- {outcome: 0 to 1}
    PRIMARY KEY (advisory_id, event_id)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS forecast_locks_stand BEFORE UPDATE ON forecast_locks
BEGIN SELECT RAISE(ABORT, 'a forecast on file is not rewritten'); END;

-- One evidence review per plan/version and event. A requested review can outlive a plan,
-- but its receipt never restores the plan, confers authority or becomes an order receipt.
CREATE TABLE IF NOT EXISTS checkpoint_reviews (
    advisory_id INTEGER NOT NULL REFERENCES advisories(id) ON DELETE CASCADE,
    step_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    issuer TEXT NOT NULL,
    fiscal_period TEXT NOT NULL,
    requested INTEGER NOT NULL,
    review_at TEXT NOT NULL,
    next_check TEXT,
    started_at TEXT,
    checked_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    fingerprint TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'waiting',
    review TEXT,
    PRIMARY KEY (advisory_id, step_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS reviews_by_time ON checkpoint_reviews(next_check) WHERE next_check IS NOT NULL;

CREATE TABLE IF NOT EXISTS checkpoint_readings (
    id INTEGER PRIMARY KEY,
    advisory_id INTEGER NOT NULL,
    step_id TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    review TEXT NOT NULL,
    FOREIGN KEY (advisory_id, step_id) REFERENCES checkpoint_reviews(advisory_id, step_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS readings_by_event ON checkpoint_readings(advisory_id, step_id);

-- The reader's conversations with the analyst about one stock, both sides, oldest first. A
-- conversation is a thread, numbered within its stock; what was said before there were several is
-- the first.
CREATE TABLE IF NOT EXISTS discussion (
    id          INTEGER PRIMARY KEY,
    symbol      TEXT NOT NULL,
    thread      INTEGER NOT NULL DEFAULT 1,
    advisory_id INTEGER,
    created_at  TEXT NOT NULL,
    role        TEXT NOT NULL,       -- reader | analyst
    kind        TEXT NOT NULL,       -- explain | ask | challenge
    quote       TEXT NOT NULL DEFAULT '',   -- the passage of the analysis the reader selected
    text        TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'done',   -- queued | pending | done | failed | stopped (steered)
    verdict     TEXT,                -- what the analyst made of a challenge, as JSON
    model       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_discussion_symbol ON discussion (symbol, id);

-- The reader's conversations with the assistant, both sides, oldest first. A conversation is a
-- thread; an answer keeps what it took to give (the steps, what it proposed, what it cost) as JSON.
CREATE TABLE IF NOT EXISTS assistant (
    id         INTEGER PRIMARY KEY,
    thread     INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    role       TEXT NOT NULL,                  -- reader | assistant
    text       TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'done',   -- queued | pending | done | failed | stopped (steered)
    work       TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_assistant_thread ON assistant (thread, id);

-- Orders the reader confirmed in advance, each for one step of one plan: sent by the desk when that
-- step comes due, once. When the plan is replaced, one whose step the new plan has again on the same
-- terms is filed under that step (advisory_id, step_id, branch follow the plan in force); any other is void.
CREATE TABLE IF NOT EXISTS standing_orders (
    id              INTEGER PRIMARY KEY,
    created_at      TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    advisory_id     INTEGER NOT NULL,
    step_id         TEXT NOT NULL,
    branch          TEXT NOT NULL,       -- due (a price step reached) | the key of an event's outcome
    account_id      TEXT NOT NULL,
    paper           INTEGER NOT NULL,
    ticket          TEXT NOT NULL,       -- what to send, as the reader confirmed it
    condition       TEXT NOT NULL,       -- when it fires, in the words the reader was shown
    expires_at      TEXT NOT NULL,
    status          TEXT NOT NULL,       -- armed | firing | fired | awaiting_approval
                                         -- | unknown | failed | revoked | void | expired; and once
                                         -- the order that was sent is over at the broker:
                                         -- filled | unfilled | replaced
    detail          TEXT NOT NULL DEFAULT '',
    client_order_id TEXT,
    settled_at      TEXT,
    exit_epoch      INTEGER,
    exit_reason     TEXT,
    watch_id        INTEGER,             -- the event watch whose finding alone sends it; else NULL
    notice          TEXT,                -- claimed before dispatch, then last reported stage
    pending_end     TEXT,                -- terminal receipt awaiting the plan and its alert
    correction_id   TEXT                 -- the one order the reader confirmed to undo what it filled
);
-- One generation per long equity position. A confirmed liquidation advances it permanently.
CREATE TABLE IF NOT EXISTS equity_lifetimes (
    account_id TEXT NOT NULL, paper INTEGER NOT NULL, symbol TEXT NOT NULL,
    held INTEGER NOT NULL, epoch INTEGER NOT NULL, saw_flat INTEGER NOT NULL,
    PRIMARY KEY (account_id, paper, symbol)
);
CREATE INDEX IF NOT EXISTS idx_standing_symbol ON standing_orders (symbol, id);
CREATE INDEX IF NOT EXISTS idx_standing_attempt ON standing_orders (client_order_id);

-- An event of the plan whose outcome is read off a first-hand text (``source``: an SEC filing is
-- the first kind). The orders confirmed for its outcomes are rows of ``standing_orders`` that name
-- it (``watch_id``): nothing sends one of those but this watch's own quick finding.
CREATE TABLE IF NOT EXISTS event_monitors (
    id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL, advisory_id INTEGER NOT NULL, event_id TEXT NOT NULL,
    created_at TEXT NOT NULL, changed_at TEXT NOT NULL, expires_at TEXT NOT NULL,
    revision INTEGER NOT NULL, status TEXT NOT NULL, spec TEXT NOT NULL, automatic INTEGER NOT NULL,
    health TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_event_monitors ON event_monitors(status,expires_at);
CREATE TABLE IF NOT EXISTS notice_timings (
    source       TEXT NOT NULL,
    document     TEXT NOT NULL,
    published_at TEXT,
    detected_at  TEXT NOT NULL,
    judged_at    TEXT,
    backlog      INTEGER NOT NULL,
    missing_added INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(source,document)
);
CREATE INDEX IF NOT EXISTS notice_detected ON notice_timings(detected_at);
CREATE TABLE IF NOT EXISTS event_observations (
    id INTEGER PRIMARY KEY, monitor_id TEXT NOT NULL, revision INTEGER NOT NULL,
    source TEXT NOT NULL, doc_key TEXT NOT NULL, at TEXT NOT NULL, published_at TEXT,
    title TEXT NOT NULL, url TEXT NOT NULL, state TEXT NOT NULL,
    UNIQUE(monitor_id, revision, source, doc_key)
);
CREATE INDEX IF NOT EXISTS idx_observation_at ON event_observations(at);
-- What an article came to for the plan of one stock (``CAME_TO``): each stock it is about has an answer of
-- its own. ``owed`` is set until the analysis it called for is written. What a feed brought has a row from
-- when its question is asked for, or from the analysis that read it. A page the monitors brought in has one
-- where it is about none of the stock's events: what was found for an event keeps the same with the finding.
CREATE TABLE IF NOT EXISTS page_answers (
    symbol TEXT NOT NULL, news_id INTEGER NOT NULL REFERENCES news (id) ON DELETE CASCADE,
    result TEXT NOT NULL, note TEXT NOT NULL, settled_at TEXT NOT NULL, owed INTEGER NOT NULL,
    PRIMARY KEY (symbol, news_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_page_answers_news ON page_answers (news_id);
CREATE TABLE IF NOT EXISTS event_costs (
    receipt TEXT PRIMARY KEY, day TEXT NOT NULL, monitor_id TEXT NOT NULL, category TEXT NOT NULL,
    source TEXT NOT NULL, at TEXT NOT NULL, reserved INTEGER NOT NULL,
    charged INTEGER, tokens INTEGER, state TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_costs ON event_costs(day,monitor_id);
CREATE TABLE IF NOT EXISTS event_handoffs (
    watch_id INTEGER PRIMARY KEY, claimed_at TEXT NOT NULL, recovered INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS event_attempts (
    watch_id INTEGER NOT NULL, document TEXT NOT NULL, started_at TEXT NOT NULL,
    status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', completed_at TEXT,
    PRIMARY KEY(watch_id,document)
);
CREATE TABLE IF NOT EXISTS event_watches (
    id            INTEGER PRIMARY KEY,
    armed_at      TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    advisory_id   INTEGER NOT NULL,
    event_id      TEXT NOT NULL,
    account_id    TEXT NOT NULL,
    paper         INTEGER NOT NULL,
    source        TEXT NOT NULL,       -- the kind of text waited for: sec_filing
    spec          TEXT NOT NULL,       -- which text, in that kind's own terms
    spec_key      TEXT NOT NULL,       -- ``spec`` as one string: a text is waited for once in an account
    question      TEXT NOT NULL DEFAULT '',
    what          TEXT NOT NULL DEFAULT '',
    outcomes      TEXT NOT NULL,       -- [{key, label, criteria}] as the reader was shown them
    checks        TEXT,                -- the questions the text is read by, as they were shown them
    expires_at    TEXT NOT NULL,
    sessions      TEXT NOT NULL,       -- regular | extended (4:00 to 20:00 in New York; never the night)
    fresh_seconds INTEGER NOT NULL,    -- how old the text may be when the finding arrives
    status        TEXT NOT NULL,       -- armed | decided | void | revoked | expired
    detail        TEXT NOT NULL DEFAULT '',
    doc_id        TEXT,                -- the one text its findings are about, once one arrived
    url           TEXT,
    published_at  TEXT,
    sha256        TEXT,
    fast          TEXT,                -- the quick finding, as received: the first one stands
    review        TEXT,                -- the independent review's, likewise
    decided       TEXT,                -- the outcome the quick finding named
    decided_at    TEXT,
    disagreement  INTEGER NOT NULL DEFAULT 0,
    judge         TEXT NOT NULL DEFAULT 'jev',  -- who reads the text for the quick finding, as signed
    shadow        TEXT,                -- another reader's finding on the same text: recorded, never acted on
    wait_review   INTEGER NOT NULL DEFAULT 0  -- as signed: the order waits for the review to agree
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_watch_event ON event_watches (advisory_id, event_id)
    WHERE status = 'armed';
-- One text is waited for once in an account, whichever events it bears on: two watches for it
-- would send two orders on the one finding, or one against the other.
CREATE UNIQUE INDEX IF NOT EXISTS idx_watch_text ON event_watches (account_id, paper, source, spec_key)
    WHERE status = 'armed';

-- Every order the reader confirmed, written down before it is sent and updated with the answer.
CREATE TABLE IF NOT EXISTS orders (
    id              INTEGER PRIMARY KEY,
    created_at      TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    client_order_id TEXT NOT NULL UNIQUE,   -- also the confirmation the reader gave: one use
    broker_order_id TEXT,
    approval_id     TEXT,
    paper           INTEGER NOT NULL,
    request         TEXT NOT NULL,
    status          TEXT NOT NULL,   -- pending | awaiting_approval | submitted | rejected
                                    -- | unknown | dismissed
    detail          TEXT NOT NULL DEFAULT '',
    account_id      TEXT NOT NULL DEFAULT '',
    updated_at      TEXT,
    step_kind       TEXT,            -- an option order sent for a step of a plan: that step's kind,
    step_price      REAL,            -- and its price (none for the holding as a whole)
    held_at         TEXT,            -- when the account was first seen to hold what the order opened
    over_at         TEXT             -- when it stopped standing for that step: never filled, or gone
);

-- Replay jobs are separate from live judgments, stock replays and orders. Only a completed
-- report explicitly released by the reader can qualify its exact model and policy.
CREATE TABLE IF NOT EXISTS calibration_runs (
    id TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    use TEXT NOT NULL,
    days INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    version TEXT NOT NULL,
    total INTEGER NOT NULL,
    observations INTEGER NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    used_tokens INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'running',
    issued_at TEXT,
    released INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS calibration_release ON calibration_runs(model, use) WHERE released=1;
CREATE UNIQUE INDEX IF NOT EXISTS calibration_running ON calibration_runs(state) WHERE state='running';
CREATE TABLE IF NOT EXISTS calibration_cases (
    run_id TEXT NOT NULL REFERENCES calibration_runs(id),
    key TEXT NOT NULL,
    at TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    observed INTEGER NOT NULL,
    actual INTEGER,
    expected INTEGER,
    needs_label INTEGER NOT NULL,
    story TEXT NOT NULL DEFAULT '',   -- the news event, whatever evidence was drawn; '' in older rows
    origin TEXT NOT NULL DEFAULT '',  -- the run that asked the model, for a row carried from its pool
    PRIMARY KEY (run_id,key)
) WITHOUT ROWID;
-- The two independent standard-model answers are never human labels. Preserve old
-- rows, including partially reviewed v1 runs, without even rewriting their cases.
CREATE TABLE IF NOT EXISTS calibration_reviews (
    run_id TEXT PRIMARY KEY REFERENCES calibration_runs(id),
    mode TEXT NOT NULL DEFAULT 'mixed',
    diagnose INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'idle',
    models TEXT NOT NULL DEFAULT '[]',
    stamp TEXT NOT NULL DEFAULT '',
    protocol INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    ceiling INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0,
    inherited_labels INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS calibration_review_running ON calibration_reviews(state)
    WHERE state='running';
CREATE TABLE IF NOT EXISTS calibration_votes (
    run_id TEXT NOT NULL,
    key TEXT NOT NULL,
    slot INTEGER NOT NULL CHECK (slot IN (0,1)),
    model TEXT NOT NULL,
    allow INTEGER,
    reason TEXT NOT NULL,
    error TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    PRIMARY KEY (run_id, key, slot,generation),
    FOREIGN KEY (run_id,key) REFERENCES calibration_cases(run_id,key)
) WITHOUT ROWID;


CREATE TABLE IF NOT EXISTS calibration_changes (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES calibration_runs(id),
    at TEXT NOT NULL,
    action TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_skips (
    hour TEXT NOT NULL, model TEXT NOT NULL, use TEXT NOT NULL, reason TEXT NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (hour, model, use, reason)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS jev_decisions (
    id      INTEGER PRIMARY KEY,
    at      TEXT NOT NULL,
    use     TEXT NOT NULL,
    outcome TEXT NOT NULL,
    news_id INTEGER,
    symbol  TEXT NOT NULL DEFAULT '',
    millis  INTEGER,
    answers TEXT NOT NULL DEFAULT '{}',
    note    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS jev_decisions_by_use ON jev_decisions (use, id);

-- One row per call to a model (``llm._model_call``, an advisor consulted, a decision model asked),
-- with the tokens it reported, so the Models page can say what each model used and cost over time.
CREATE TABLE IF NOT EXISTS model_calls (
    job_id             TEXT,
    attempt_id         TEXT,
    id                 INTEGER PRIMARY KEY,
    at                 TEXT NOT NULL,                 -- when the call ended
    task               TEXT NOT NULL,
    backend            TEXT NOT NULL DEFAULT '',
    model              TEXT NOT NULL,
    effort             TEXT NOT NULL DEFAULT '',
    kind               TEXT NOT NULL DEFAULT 'call',  -- call | advisor | decision
    state              TEXT NOT NULL,                 -- ok | failed | timeout | cancelled | invalid
    error              TEXT NOT NULL DEFAULT '',
    seconds            REAL,
    tokens             INTEGER,                       -- NULL: the backend reported nothing
    input_tokens       INTEGER,                       -- input not read from the cache
    output_tokens      INTEGER,
    cache_read_tokens  INTEGER,
    cache_write_tokens INTEGER,
    -- an automatic combo's run: the models opencodex served it with, and each one's tokens as
    -- {model: [input, output, cache read, cache write]} (``Engine._price_served``); NULL otherwise
    routed             TEXT,
    metering           TEXT,  -- content-free call settings and receipt, NULL on historical calls
    model_requests     TEXT   -- per-model totals or ordered OpenCodex attempts as logs arrive
);
CREATE INDEX IF NOT EXISTS model_calls_by_at ON model_calls (at);
CREATE TABLE IF NOT EXISTS model_budget_days (day TEXT PRIMARY KEY);
"""

JSON_COLUMNS = frozenset(
    {"value", "symbols", "flags", "news_ids", "analysis", "context", "deliveries", "request", "verdict"}
    | {"pending_end", "ticket", "work", "plan_starting_settled", "stages", "plan_ways", "peers", "comparison"}
    | {"spec", "funding", "outcomes", "checks", "fast", "review", "shadow"}
)
NEWS_LIST_COLUMNS = (
    "n.id, n.source, n.publisher, n.tier, n.title, n.summary, n.url, n.published_at, n.symbols, "
    "n.cluster_id, n.status, n.importance, n.sentiment, n.event_type, n.summary_zh, n.flags, n.plan_note"
)
ADVISORY_COLUMNS = (
    "id, symbol, created_at, trigger, news_ids, stance, conviction, importance, headline, "
    "price, benchmark_price, analysis, context, model, plan_multiplier, plan_starting_shares, "
    "plan_starting_settled, plan_lots, plan_target_shares, plan_ways, split_at"
)
ACTIVITY_KEEP = 400
ACTIVITY_PRUNE_EVERY = 50
ACTIVITY_LIMIT = ACTIVITY_KEEP + ACTIVITY_PRUNE_EVERY - 1
JEV_DECISIONS_KEEP = 50_000
MODEL_CALLS_KEEP_DAYS = 400
MODEL_CALLS_PRUNE_EVERY = 500
TIMING_BASELINE_JOBS = 30
# Both times belong to the same job. Corrupt dates, missing alerts and reversed clocks remain unknown.
NEWS_TO_ALERT_SECONDS = (
    "CASE WHEN julianday(alert_at) >= julianday(news_at) "
    "THEN ROUND((julianday(alert_at) - julianday(news_at)) * 86400, 3) END"
)
# What an order confirmed in advance is told when its plan is replaced and nobody said what it becomes.
STANDING_REPLACED = "计划已更新，这条预授权随旧计划一起作废"
# Columns added after their table first shipped. CREATE TABLE covers a new database; these bring an
# existing file up to date.
ADDED_COLUMNS = (
    ("notice_timings", "missing_added", "INTEGER NOT NULL DEFAULT 0"),
    ("advisories", "split_at", "TEXT"),
    ("alerts", "plan_step", "TEXT"),
    ("alerts", "portfolio_id", "TEXT"),
    ("alerts", "event_group", "TEXT"),
    ("alert_outbox", "trade_result", "INTEGER NOT NULL DEFAULT 0"),
    ("news_versions", "asof_symbols", "TEXT"),
    ("advisories", "plan_multiplier", "INTEGER NOT NULL DEFAULT 1"),
    ("advisories", "plan_starting_shares", "REAL"),
    ("advisories", "plan_starting_settled", "TEXT"),
    ("advisories", "plan_lots", "INTEGER NOT NULL DEFAULT 0"),
    ("advisories", "plan_target_shares", "INTEGER NOT NULL DEFAULT 0"),
    ("advisories", "research_memo", "TEXT NOT NULL DEFAULT ''"),
    ("advisories", "plan_ways", "TEXT NOT NULL DEFAULT '{}'"),
    ("discussion", "thread", "INTEGER NOT NULL DEFAULT 1"),
    ("background_notes", "archived_at", "TEXT"),
    ("orders", "account_id", "TEXT NOT NULL DEFAULT ''"),
    ("orders", "updated_at", "TEXT"),
    ("orders", "approval_id", "TEXT"),
    ("calibration_cases", "story", "TEXT NOT NULL DEFAULT ''"),
    ("calibration_cases", "origin", "TEXT NOT NULL DEFAULT ''"),
    ("plan_steps", "done_by", "TEXT"),
    ("standing_orders", "notice", "TEXT"),
    ("standing_orders", "pending_end", "TEXT"),
    ("standing_orders", "exit_epoch", "INTEGER"),
    ("standing_orders", "exit_reason", "TEXT"),
    ("standing_orders", "watch_id", "INTEGER"),
    ("standing_orders", "correction_id", "TEXT"),
    # An option order sent for a step of a plan, and how long it stands for that step (``uses.py``).
    ("orders", "step_kind", "TEXT"),
    ("orders", "step_price", "REAL"),
    ("orders", "held_at", "TEXT"),
    ("orders", "over_at", "TEXT"),
    # What a story meant for the plan in force when it arrived, where it was weighed and not analysed.
    ("news", "pending_since", "TEXT"),
    ("news", "triage_failed_at", "TEXT"),
    ("news", "plan_note", "TEXT NOT NULL DEFAULT ''"),
    # The companies the reader compares a stock with, and the sector ETF they chose over the rule's.
    ("watchlist", "peers", "TEXT NOT NULL DEFAULT '[]'"),
    ("watchlist", "sector_etf", "TEXT NOT NULL DEFAULT ''"),
    ("watchlist", "comparison", "TEXT NOT NULL DEFAULT '{}'"),
    # The theme ETF beside the sector's, and what the reader asks of the search for peers and funds.
    ("watchlist", "theme_etf", "TEXT NOT NULL DEFAULT ''"),
    ("watchlist", "comparison_hint", "TEXT NOT NULL DEFAULT ''"),
    ("model_calls", "job_id", "TEXT"),
    ("model_calls", "attempt_id", "TEXT"),
    ("model_calls", "routed", "TEXT"),
    ("model_calls", "metering", "TEXT"),
    ("model_calls", "model_requests", "TEXT"),
    # Who reads a watched text for the quick finding (``event_watch.SOURCE_JUDGES``), as the reader signed it,
    # and what another reader made of the same text beside it, kept to compare and never acted on.
    ("event_watches", "judge", "TEXT NOT NULL DEFAULT 'jev'"),
    ("event_watches", "shadow", "TEXT"),
    ("event_handoffs", "recovered", "INTEGER NOT NULL DEFAULT 0"),
    # Which decision model a watch read by one was signed for (``provider/model``); blank: Jev, the
    # only one there was. And which one gave each recorded answer, so a week's tally is per model.
    ("event_watches", "decision_model", "TEXT NOT NULL DEFAULT ''"),
    ("jev_decisions", "model", "TEXT NOT NULL DEFAULT ''"),
    # Signed to send only once the independent review agrees. What was signed before the choice keeps 0.
    ("event_watches", "wait_review", "INTEGER NOT NULL DEFAULT 0"),
    # The news a finding was filed as, and what became of it against the plan (``event_checks.py``).
    ("event_observations", "news_id", "INTEGER"),
    ("event_observations", "result", "TEXT NOT NULL DEFAULT ''"),
    ("event_observations", "note", "TEXT NOT NULL DEFAULT ''"),
    ("event_observations", "settled_at", "TEXT"),
    ("event_observations", "what", "TEXT NOT NULL DEFAULT ''"),  # the event's name as it then was
    # Whether the analysis it called for is still to be written: 1, or 2 where the day's ceiling is not to
    # stop that.
    ("event_observations", "owed", "INTEGER NOT NULL DEFAULT 0"),
)

COMPARISON_FIELDS = ("peers", "sector_etf", "theme_etf")


def comparison_source(watch: dict[str, Any], field: str) -> str:
    """Preserve nonempty values saved before the field's origin was tracked."""
    entry = (watch.get("comparison") or {}).get(field) or {}
    return entry.get("by") or ("reader" if watch.get(field) else "")


def comparison_due(watch: dict[str, Any], field: str, since: str) -> bool:
    """Whether a field is the agent's to look for again: nobody filled it, or the agent found fewer
    peers than make a group, and the last look began before ``since``."""
    entry = (watch.get("comparison") or {}).get(field) or {}
    source = comparison_source(watch, field)
    open_ = not source or (source == "agent" and entry.get("outcome") == "partial")
    return open_ and entry.get("at", "") < since


# What a finding came to for the plan, from the least to the most. An answer stands until a later
# telling of the story comes to as much. That the reader was told, or that the event's own reader has
# it, is none of these and stands for good.
CAME_TO = ("", "checking", "none", "rethink", "outcome")
# An answer that says an analysis on file has read the article.
READ = "(owed = 0 AND result IN ('rethink','outcome'))"
UNREAD = f"(? != 'rethink' OR NOT {READ})"  # what calls for another analysis is no news to one of those
# How far a story came for a stock, as the reader is told (``Store.answers``): its question was skipped, or
# is waited for. It left the plan alone, it called for an analysis that is still to be written, or it was
# read by one that is.
STATES = ("skipped", "waiting", "left", "called", "read")
# What the event monitors file for the newsroom goes under these names, and no news feed has one of them.
# Each such article is a story of its own. What a feed brings is judged as if it were not there, also where
# that is the same report, and no feed ever revises it: its uid begins with the name.
MONITORED = ("web", "ir", "agency")
# A finding that was filed as any of these articles (``Store._filed``). The key of an SEC filing or its
# exhibit begins with the number the newsroom collects the filing under.
OF_ARTICLES = (
    "(news_id IN (SELECT value FROM json_each(?)) OR (source IN ('sec','exhibit') "
    "AND 'sec:'||substr(doc_key,1,20) IN (SELECT value FROM json_each(?))))"
)
# An article (``news n``) that no monitor of a stock (``news_symbols s``) found for one of its events.
FOUND_FOR_NO_EVENT = (
    "NOT EXISTS (SELECT 1 FROM event_observations o JOIN event_monitors m ON m.id = o.monitor_id "
    "WHERE o.news_id = n.id AND o.state = 'lead' AND m.symbol = s.symbol)"
)


def _listed(value: Any) -> list[Any]:
    return json.loads(value) if isinstance(value, str) else list(value)


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    for column in JSON_COLUMNS & record.keys():
        if isinstance(record[column], str):
            record[column] = json.loads(record[column])
    return record


def online_backup(source: Path, target: Path) -> None:
    """Copy committed pages, including WAL, without opening a Store or running migrations."""
    deadline = time.monotonic() + 600

    def progress(status: int, remaining: int, total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError

    with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as reader:
        target.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(target.absolute().as_uri() + "?mode=rw", uri=True)) as writer:
            reader.backup(writer, pages=256, progress=progress)
            # Only the snapshot changes journal mode. It must stand alone after closing.
            if writer.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise sqlite3.DatabaseError


def _version(db: sqlite3.Connection) -> int:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not 0 <= version <= NEWEST_SCHEMA:
        raise sqlite3.DatabaseError(wording.say("数据库版本不兼容，请用创建该库的版本或更高版本。"))
    return version


def isolate_recovery(path: Path) -> None:
    """Operate only on a verified, private working copy. Preserve all broker evidence."""
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        _version(db)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "reader_tokens" in tables and db.execute("SELECT 1 FROM reader_tokens LIMIT 1").fetchone():
            db.execute("DELETE FROM reader_tokens")
        if (
            "dashboard_sessions" in tables
            and db.execute("SELECT 1 FROM dashboard_sessions LIMIT 1").fetchone()
        ):
            db.execute("DELETE FROM dashboard_sessions")
        # A snapshot can predate a dispatch, a revocation or the receipt. Keep every original
        # identifier. No saved authority may spring back to life when trading is enabled again.
        now = iso(utcnow())
        reason = wording.say("已从快照恢复，请先到券商核实原订单和持仓，重新授权。")
        db.execute(
            "UPDATE standing_orders SET status='void',detail=?,settled_at=? WHERE status='armed'",
            (reason, now),
        )
        if "notice" in {r[1] for r in db.execute("PRAGMA table_info(standing_orders)")}:
            # Only an uninterrupted database can establish that a claim never reached open_order.
            db.execute(
                "UPDATE standing_orders SET notice=NULL WHERE status='firing' AND notice='claimed' "
                "AND NOT EXISTS (SELECT 1 FROM orders WHERE client_order_id=standing_orders.client_order_id)"
            )
        if "event_watches" in tables:
            db.execute("UPDATE event_watches SET status='void',detail=? WHERE status='armed'", (reason,))
        for table in ("intraday_mandates", "intraday_tracks", "portfolio_grants"):
            if table in tables:
                db.execute(f"UPDATE {table} SET revoked_at=? WHERE revoked_at IS NULL", (now,))
        if "intraday_runs" in tables:
            db.execute("UPDATE intraday_runs SET active=0 WHERE active=1")
        if "intraday_live" in tables:
            db.execute("UPDATE intraday_live SET state='expired' WHERE state IN ('idea','armed')")
            db.execute(
                "UPDATE intraday_live SET state='blocked',context=json_set(context,'$.problem',?) "
                "WHERE state IN ('entry','open','cancel','closing')",
                (reason,),
            )
        if "alert_outbox" in tables:
            # Delivery may have succeeded after the cut. Surface it for review, never enqueue it.
            rows = db.execute(
                "SELECT alert_id,channel FROM alert_outbox WHERE status IN ('queued','retry','sending')"
            )
            db.executemany(
                "UPDATE alerts SET deliveries=json_set(deliveries,?,?) WHERE id=?",
                (
                    ("$." + channel, wording.say("推送结果不明，请先核对收件记录"), key)
                    for key, channel in rows
                ),
            )
            db.execute(
                "UPDATE alert_outbox SET status='unknown', due_at=NULL "
                "WHERE status IN ('queued','retry','sending')"
            )
        for section, value in db.execute(
            "SELECT section,value FROM settings WHERE section IN ('trading','events')"
        ).fetchall():
            switches = json.loads(value)
            if not isinstance(switches, dict):
                raise sqlite3.DatabaseError
            keys = (
                ("enabled", "paid")
                if section == "events"
                else (
                    "enabled",
                    "standing",
                    "standing_on_model",
                    "standing_on_source",
                    "standing_on_wire",
                    "standing_on_media",
                    "overnight",
                    "options",
                )
            )
            for key in keys:
                if key in switches:
                    switches[key] = False
            db.execute("UPDATE settings SET value=? WHERE section=?", (json.dumps(switches), section))


def check_snapshot(path: Path) -> dict[str, Any]:
    """Read a closed, standalone snapshot only. Never apply immutable mode to the live DB."""
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        version = _version(db)
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.DatabaseError
        counts = {
            table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("settings", "advisories", "alerts", "standing_orders", "orders")
        }
        latest = db.execute("SELECT max(updated_at) FROM orders").fetchone()[0]
        if latest is not None and not isinstance(latest, str):
            raise sqlite3.DatabaseError
        return {
            "schema_version": version,
            "rows": counts,
            "last_order_update": iso(parse_iso(latest)) if latest else None,
        }


class Store:
    def __init__(self, path: Path | str, on_activity: Callable[[], None] | None = None) -> None:
        if path != ":memory:":
            # A directory made here is its owner's alone; one that was there is left as it was made.
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._on_activity = on_activity
        self.alert_targets: Callable[[dict[str, Any]], tuple[str | None, dict[str, str]]] | None = None
        self.on_triage_reopened: Callable[[], None] | None = None
        self.on_standing_alert: Callable[[dict], None] | None = None
        self._plan_stamps: dict[str, int] = {}  # symbol -> how often what its plan reads as was written
        self._standing_written = 0  # how often an order confirmed in advance was put on file or taken off
        self._model_calls_written = 0
        self._opened_at = iso(utcnow())
        self.receipt_revision = 0
        self._last_news_id = 0  # the highest there was when articles were last deleted
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        try:
            version = _version(self._conn)
        except sqlite3.DatabaseError:
            self._conn.close()
            raise
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "foreign_keys=ON", "busy_timeout=5000"):
            self._conn.execute(f"PRAGMA {pragma}")
        self._conn.executescript(SCHEMA)
        for table, column, definition in ADDED_COLUMNS:
            if column not in {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS model_calls_by_job ON model_calls(job_id) WHERE job_id IS NOT NULL"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS alerts_by_portfolio ON alerts(portfolio_id, id DESC) "
            "WHERE portfolio_id IS NOT NULL"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS advisories_by_split ON advisories (symbol, id) "
            "WHERE split_at IS NOT NULL"
        )
        # Capture overwritten state atomically, including recovery and bulk cancellations.
        # Triggers use only ordinary scalar columns and are installed after legacy migrations.
        for table, key, plan, step, field, detail in (
            ("standing_orders", "id", "advisory_id", "step_id", "status", "detail"),
            ("event_watches", "id", "advisory_id", "event_id", "status", "detail"),
            ("orders", "id", None, None, "status", "detail"),
            ("plan_steps", "advisory_id", "advisory_id", "step_id", "status", None),
            ("advisories", "id", "id", None, "plan_multiplier", None),
            ("advisories", "id", "id", None, "plan_lots", None),
            ("advisories", "id", "id", None, "plan_target_shares", None),
            ("advisories", "id", "id", None, "plan_ways", None),
        ):
            aid, old_aid = (f"NEW.{plan}", f"OLD.{plan}") if plan else ("NULL", "NULL")
            sid, old_sid = (f"NEW.{step}", f"OLD.{step}") if step else ("NULL", "NULL")
            self._conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS audit_{table}_{field} AFTER UPDATE ON {table} "
                f"WHEN OLD.{field} IS NOT NEW.{field} OR {old_aid} IS NOT {aid} OR {old_sid} IS NOT {sid} "
                "BEGIN INSERT INTO audit_changes(symbol,at,kind,record_id,advisory_id,previous_advisory_id,"
                "step_id,previous_step_id,before_value,after_value,detail) "
                f"VALUES(NEW.symbol,strftime('%Y-%m-%dT%H:%M:%SZ','now'),'{table}',NEW.{key},"
                f"{aid},{old_aid},{sid},{old_sid},OLD.{field},NEW.{field},"
                + (f"NEW.{detail}" if detail else f"'{field}'")
                + "); END"
            )
        # After the columns, so that a file from before this one has it to guard.
        self._conn.execute(
            "CREATE TRIGGER IF NOT EXISTS event_watches_wait_stands BEFORE UPDATE OF wait_review "
            "ON event_watches WHEN NEW.wait_review IS NOT OLD.wait_review "
            "BEGIN SELECT RAISE(ABORT, 'whether an order waits is as it was signed'); END"
        )
        self._backfill_versions()
        # A release from before the review list may have revised an article on it. The revision is new.
        self._conn.execute(
            "DELETE FROM triage_gaps WHERE version_id != "
            "(SELECT max(v.id) FROM news_versions v WHERE v.news_id = triage_gaps.news_id)"
        )
        self._backfill_answers()
        waits = self._conn.execute("SELECT 1 FROM event_watches WHERE wait_review = 1 LIMIT 1").fetchone()
        if version < (needed := WAITING_SCHEMA if waits else SCHEMA_VERSION):
            self._conn.execute(f"PRAGMA user_version={needed}")
        if path != ":memory:":
            # The file keeps the credentials entered on the Settings page, and so do the two SQLite
            # writes beside it: nobody but the owner reads them, whatever the umask was.
            for suffix in ("", "-wal", "-shm"):
                with suppress(OSError):  # not there yet, or a file system that has no such modes
                    os.chmod(f"{path}{suffix}", 0o600)

    def close(self) -> None:
        self._conn.close()

    def schema_version(self) -> int:
        """What this file is marked with, which can be higher than a new file's (``NEWEST_SCHEMA``)."""
        return _version(self._conn)

    # --- primitives -----------------------------------------------------------------

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [_decode(row) for row in self._conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Iterable[Any] = ()) -> Any:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
        return row[0] if row else None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    # --- Intraday. Replays never write to the ordinary plan, event, or order tables. -----

    # --- Independently confirmed intraday programs. The original watch has its own tables. ---

    def portfolio_priority(self, keys: list[str]) -> dict:
        row = self.one("SELECT * FROM portfolio_priority WHERE id=1") or {}
        previous = row.get("context", [])
        return {
            "revision": row.get("revision", 0),
            "keys": [k for k in previous if k in keys] + [k for k in keys if k not in previous],
        }

    def portfolio_rank(self, revision: int, keys: list[str]) -> bool:
        with self._durable_watch():
            if revision != self.portfolio_priority(keys)["revision"] or len(set(keys)) != len(keys):
                return False
            self.execute(
                "INSERT OR REPLACE INTO portfolio_priority VALUES (1,?,?)", (revision + 1, json.dumps(keys))
            )
            return True

    def portfolio_grants(self) -> list[dict]:
        return self.query("SELECT * FROM portfolio_grants WHERE revoked_at IS NULL ORDER BY rowid")

    def portfolio_grant(self, ident: str) -> dict | None:
        return self.one("SELECT * FROM portfolio_grants WHERE id=?", (ident,))

    def portfolio_authorise(self, data: dict) -> bool:
        try:
            with self._durable_watch():
                if self.scalar(
                    "SELECT 1 FROM portfolio_positions WHERE strategy=? "
                    "AND state NOT IN ('closed','manual','miss')",
                    (data["strategy"],),
                ):
                    return False
                self.execute(
                    "INSERT INTO portfolio_grants (id,strategy,account_id,paper,terms,funding,"
                    "context,signed_at,seal) VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        data["id"],
                        data["strategy"],
                        data["account_id"],
                        int(data["paper"]),
                        data["terms"],
                        json.dumps(data["funding"], allow_nan=False),
                        json.dumps(data["context"], allow_nan=False),
                        data["signed_at"],
                        data["seal"],
                    ),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def portfolio_suspend(self, ident: str | None = None, *, revoke: bool = True) -> bool:
        # A pause is one way. It preserves the already agreed cancellations and exits.
        with self._durable_watch():
            column = "revoked_at" if revoke else "paused_at"
            return bool(
                self.execute(
                    f"UPDATE portfolio_grants SET {column}=? WHERE {column} IS NULL "
                    "AND revoked_at IS NULL AND (? IS NULL OR id=?)",
                    (iso(utcnow()), ident, ident),
                ).rowcount
            )

    def portfolio_latest_session(self, key: str) -> dict | None:
        """Last roster already locked by the desk. A waiting heartbeat cannot create one."""
        return self.one(
            "SELECT day, revision, roster FROM portfolio_sessions WHERE strategy=? ORDER BY day DESC LIMIT 1",
            (key,),
        )

    def portfolio_session(self, key: str, day: str, revision: str, roster: str) -> bool:
        args = (key, day, revision, roster)
        with self._lock:
            if not self.scalar("SELECT 1 FROM portfolio_sessions WHERE strategy=? AND day=?", args[:2]):
                # A second program can come online between preparing the account snapshot and
                # checking priority inside portfolio_step. Join that durable claim if present.
                insert = "INSERT OR IGNORE INTO portfolio_sessions VALUES (?,?,?,?)"
                if self._conn.in_transaction:
                    self.execute(insert, args)
                else:
                    with self._durable_watch():
                        self.execute(insert, args)
        return bool(
            self.scalar(
                "SELECT 1 FROM portfolio_sessions WHERE strategy=? AND day=? AND revision=? AND roster=?",
                args,
            )
        )

    def portfolio_open(self) -> list[dict]:
        return self.query(
            "SELECT * FROM portfolio_positions WHERE state NOT IN ('miss','closed','manual') ORDER BY rowid"
        )

    def portfolio_final_misses(self) -> list[dict]:
        """Read only unreported exceptions. Terminal positions must never return to dispatch."""
        return self.query(
            "SELECT * FROM portfolio_positions WHERE state IN ('miss','closed','manual') "
            "AND json_array_length(context,'$.missed') > "
            "coalesce(json_extract(context,'$.reported_misses'),0) "
            "ORDER BY rowid LIMIT 32"
        )

    def portfolio_owner(self, symbol: str) -> dict | None:
        return self.one(
            "SELECT * FROM portfolio_positions WHERE symbol=? AND state NOT IN ('miss','closed','manual')",
            (symbol,),
        )

    def portfolio_position(self, ident: str) -> dict | None:
        return self.one("SELECT * FROM portfolio_positions WHERE id=?", (ident,))

    def last_portfolio_alert(self, ident: str) -> dict | None:
        return self.one("SELECT * FROM alerts WHERE portfolio_id=? ORDER BY id DESC LIMIT 1", (ident,))

    def portfolio_today(self, day: str) -> list[dict]:
        return self.query("SELECT * FROM portfolio_positions WHERE day=? ORDER BY rowid", (day,))

    def portfolio_recent(self, key: str, offset: int, limit: int) -> list[dict]:
        return self.query(
            "SELECT * FROM portfolio_positions WHERE strategy=? ORDER BY rowid DESC LIMIT ? OFFSET ?",
            (key, limit, offset),
        )

    def portfolio_core(self, symbol: str) -> bool:
        return bool(
            self.scalar(
                "SELECT 1 FROM standing_orders WHERE symbol=? AND ((status='armed' AND expires_at>?) "
                "OR status IN ('firing','awaiting_approval','unknown','fired'))",
                (symbol, iso(utcnow())),
            )
        )

    def portfolio_protected_order(self, broker_id: str) -> bool:
        # If the broker has not supplied an ID yet, a bare ID cannot safely identify an unrelated order.
        return bool(
            self.scalar(
                "SELECT 1 FROM portfolio_children c JOIN orders o USING(client_order_id) "
                "JOIN portfolio_positions p ON p.id=c.position_id "
                "WHERE p.state NOT IN ('closed','manual','miss') "
                "AND (o.broker_order_id=? OR (o.broker_order_id IS NULL "
                "AND o.status IN ('pending','unknown')))",
                (broker_id,),
            )
        )

    def portfolio_order_epoch(self) -> int:
        return self.scalar("SELECT COALESCE(MAX(id),0) FROM orders")

    def portfolio_child(self, client_order_id: str) -> bool:
        return bool(
            self.scalar("SELECT 1 FROM portfolio_children WHERE client_order_id=?", (client_order_id,))
        )

    def portfolio_miss(self, row: dict, context: dict) -> bool:
        with self._durable_watch():
            return self._portfolio_create(row, "miss", context)

    def _portfolio_create(self, row: dict, state: str, context: dict) -> bool:
        return bool(
            self.execute(
                "INSERT OR IGNORE INTO portfolio_positions (id,grant_id,strategy,account_id,day,signal,"
                "symbol,state,version,context,updated_at) VALUES (?,?,?,?,?,?,?,?,1,?,?)",
                (
                    row["id"],
                    row["grant_id"],
                    row["strategy"],
                    row["account_id"],
                    row["day"],
                    row["signal"],
                    row["symbol"],
                    state,
                    json.dumps(context, allow_nan=False),
                    iso(utcnow()),
                ),
            ).rowcount
        )

    def portfolio_step(
        self,
        row: dict,
        state: str,
        context: dict,
        *,
        record: dict | None = None,
        cancelling: bool = False,
        check: Callable[[], bool] | None = None,
    ) -> bool:
        """Book ownership, reservation, exact child and pending order in one durable commit.

        A receipt update needs no authority. Every new broker write does. A stale caller
        must lose even if another worker brought the position back to the same state.
        """
        try:
            with self._durable_watch():
                if record or cancelling:
                    grant = self.portfolio_grant(row["grant_id"])
                    buying = record and record["request"]["side"] == "buy"
                    if (
                        not grant
                        or grant["revoked_at"]
                        or (buying and grant["paused_at"])
                        or grant["account_id"] != row["account_id"]
                        or grant["strategy"] != row["strategy"]
                        or not check
                        or not check()
                    ):
                        return False
                if row.get("version") is None:
                    if (
                        not record
                        or record["request"]["side"] != "buy"
                        or (
                            (owner := self.intraday_owner(row["symbol"]))
                            and context.get("yields") != owner["id"]
                        )
                        or not self._portfolio_create(row, state, context)
                    ):
                        return False
                    if prior := context.get("yields"):
                        other = self.intraday_live(prior)
                        if (
                            not other
                            or other["state"] != "armed"
                            or not other["context"].get("mandate_id")
                            or other["symbol"] != row["symbol"]
                        ):
                            raise sqlite3.IntegrityError("watch changed")
                        why = wording.say("同股机会按排序由另一套已授权策略执行。")
                        result = other["context"] | dict(problem=why, resolved_at=utcnow().timestamp())
                        if not self.execute(
                            "UPDATE intraday_live SET state='miss',context=?,updated_at=? "
                            "WHERE id=? AND state='armed'",
                            (json.dumps(result), iso(utcnow()), prior),
                        ).rowcount:
                            raise sqlite3.IntegrityError("watch changed")
                elif not self.execute(
                    "UPDATE portfolio_positions SET state=?,context=?,version=version+1,updated_at=? "
                    "WHERE id=? AND version=? AND grant_id=? AND symbol=? AND state=? "
                    "AND state NOT IN ('closed','manual','miss')",
                    (
                        state,
                        json.dumps(context, allow_nan=False),
                        iso(utcnow()),
                        row["id"],
                        row["version"],
                        row["grant_id"],
                        row["symbol"],
                        row["state"],
                    ),
                ).rowcount:
                    return False
                if record:
                    last = context["children"][-1]
                    if (
                        record["account_id"] != row["account_id"]
                        or record["paper"]
                        or record["symbol"] != row["symbol"]
                        or record["client_order_id"] != last["client"]
                        or record["request"]["client_order_id"] != last["client"]
                    ):
                        raise ValueError("invalid portfolio child")
                    self._insert_order(record)
                    self.execute(
                        "INSERT INTO portfolio_children VALUES (?,?,?)",
                        (last["client"], row["id"], last["slot"]),
                    )
        except sqlite3.IntegrityError:
            return False
        return True

    def portfolio_unsent(self, row: dict, state: str, context: dict, client: str, detail: str) -> None:
        """Take back a claim whose request never left. Both records change together or neither does.

        Only the caller that made the claim, and has not begun to send it, may say so.
        """
        with self._durable_watch():
            settled = self.execute(
                "UPDATE orders SET status='rejected',detail=?,updated_at=? WHERE client_order_id=? "
                "AND status='pending' AND broker_order_id IS NULL AND EXISTS "
                "(SELECT 1 FROM portfolio_children WHERE client_order_id=? AND position_id=?)",
                (detail, iso(utcnow()), client, client, row["id"]),
            ).rowcount
            released = self.execute(
                "UPDATE portfolio_positions SET state=?,context=?,version=version+1,updated_at=? "
                "WHERE id=? AND version=? AND state=?",
                (
                    state,
                    json.dumps(context, allow_nan=False),
                    iso(utcnow()),
                    row["id"],
                    row["version"],
                    row["state"],
                ),
            ).rowcount
            if settled != 1 or released != 1:
                raise ValueError("claim changed")

    def portfolio_missed_alert(self, row: dict, notice: dict) -> int | None:
        """Advance the notification cursor only with the alert and its delivery queue."""
        count = len(row["context"]["missed"])
        with self._durable_watch():
            if not self.execute(
                "UPDATE portfolio_positions SET context=json_set(context,'$.reported_misses',?),"
                "version=version+1 WHERE id=? AND version=? AND json_array_length(context,'$.missed')=? "
                "AND coalesce(json_extract(context,'$.reported_misses'),0)<?",
                (count, row["id"], row["version"], count, count),
            ).rowcount:
                return None
            return self.add_alert(dict(notice, portfolio_id=row["id"], created_at=iso(utcnow())))

    def intraday_create(self, key: str, spec: dict, info: dict) -> None:
        self.execute(
            "INSERT INTO intraday_runs(id,created_at,state,spec,context) VALUES (?,?,'running',?,?)",
            (key, iso(utcnow()), json.dumps(spec), json.dumps(info)),
        )

    def intraday_progress(self, key: str, info: dict, state: str = "running") -> None:
        self.execute(
            "UPDATE intraday_runs SET state=?,context=? WHERE id=? AND state='running'",
            (state, json.dumps(info, allow_nan=False), key),
        )

    _INTRADAY_RUN = (
        "SELECT r.*,f.funding,COALESCE(f.revision,0) AS funding_revision FROM intraday_runs r "
        "LEFT JOIN intraday_funding f ON f.run_id=r.id "
    )

    def intraday_run(self, key: str) -> dict | None:
        return self.one(self._INTRADAY_RUN + "WHERE r.id=?", (key,))

    def intraday_history(self) -> list[dict]:
        return self.query("SELECT * FROM intraday_runs ORDER BY rowid DESC LIMIT 40")

    def intraday_tracks(self) -> list[dict]:
        return self.query("SELECT * FROM intraday_tracks WHERE revoked_at IS NULL ORDER BY run_id,member")

    def intraday_track(self, track: str) -> dict | None:
        return self.one("SELECT * FROM intraday_tracks WHERE track=? AND revoked_at IS NULL", (track,))

    def track_revision(self, track: str) -> int:
        return self.scalar("SELECT coalesce(max(revision),0) FROM intraday_tracks WHERE track=?", (track,))

    def sign_track(self, grant: dict) -> bool:
        with self._durable_watch():
            track = grant["track"]
            run = self.intraday_run(grant["run_id"])
            if (
                not run
                or run["active"]
                or self.intraday_busy(track)
                or (self.intraday_busy() or {}).get("run_id") == grant["run_id"]
                or grant["revision"] != self.track_revision(track) + 1
                or not grant["seal"]
                or not grant["terms"]
                or grant["terms"] != day_rules.track_terms(run, grant)
                or (not self.intraday_track(track) and len(self.intraday_tracks()) >= 8)
            ):
                return False
            self._retire_track(track)
            self.execute(
                "INSERT INTO intraday_tracks(id,track,run_id,member,revision,automatic,account_id,paper,"
                "funding,terms,seal,signed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    grant["id"],
                    track,
                    grant["run_id"],
                    grant["member"],
                    grant["revision"],
                    grant["automatic"],
                    grant["account_id"],
                    grant["paper"],
                    json.dumps(grant["funding"]),
                    grant["terms"],
                    grant["seal"],
                    grant["signed_at"],
                ),
            )
            return True

    def _retire_track(self, track: str) -> None:
        self.execute(
            "UPDATE intraday_tracks SET revoked_at=? WHERE track=? AND revoked_at IS NULL",
            (iso(utcnow()), track),
        )
        self.execute(
            "UPDATE intraday_live SET state='expired' WHERE state IN ('idea','armed') "
            "AND json_extract(context,'$.track')=?",
            (track,),
        )

    def pause_track(self, track: str, revision: int) -> bool:
        with self._durable_watch():
            current = self.intraday_track(track)
            if not current or current["revision"] != revision:
                return False
            self._retire_track(track)
            return True

    def intraday_active(self, track: str = "") -> dict | None:
        if not track:
            return self.one(self._INTRADAY_RUN + "WHERE r.active=1")
        grant = self.intraday_track(track)
        if not grant or not (run := self.intraday_run(grant["run_id"])):
            return None
        return day_rules.track_run(run, grant["member"]) | dict(
            active=1, funding=grant["funding"], funding_revision=grant["revision"]
        )

    def intraday_mandate(self, track: str = "") -> dict | None:
        if track:
            grant = self.intraday_track(track)
            return grant if grant and grant["automatic"] else None
        return self.one("SELECT * FROM intraday_mandates WHERE revoked_at IS NULL")

    def intraday_pending_idea(self, track: str = "") -> dict | None:
        grant = self.intraday_mandate(track)
        if not grant:
            return None
        return self.one(
            "SELECT * FROM intraday_live WHERE run_id=? AND state='idea' "
            "AND json_extract(context,'$.mandate_id')=? AND coalesce(json_extract(context,'$.track'),'')=? "
            "ORDER BY rowid LIMIT 1",
            (grant["run_id"], grant["id"], track),
        )

    @contextmanager
    def _durable_watch(self) -> Iterator[None]:
        # A pause must survive a crash as reliably as a broker-write claim.
        with self._lock:
            self._conn.execute("PRAGMA synchronous=FULL")
            try:
                with self.transaction():
                    yield
            finally:
                self._conn.execute("PRAGMA synchronous=NORMAL")

    def intraday_activate(
        self, key: str | None, funding: dict | None = None, *, mandate: dict | None = None
    ) -> bool:
        with self._durable_watch():
            # Changing the watch must never resize or consume a signed trade. An
            # explicit pause can still invalidate an unsent entry at any time.
            if key and (
                self.intraday_busy()
                or any(g["run_id"] == key for g in self.intraday_tracks())
                or any(r["run_id"] == key for r in self.intraday_positions())
            ):
                return False
            self.execute(
                "UPDATE intraday_mandates SET revoked_at=? WHERE revoked_at IS NULL", (iso(utcnow()),)
            )
            self.execute("UPDATE intraday_runs SET active=0 WHERE active=1")
            if (
                key
                and not self.execute(
                    "UPDATE intraday_runs SET active=1 WHERE id=? AND state='complete' "
                    "AND json_type(spec,'$.parallel') IS NULL",
                    (key,),
                ).rowcount
            ):
                raise ValueError("incomplete intraday study")
            if key and funding is not None:
                self.execute(
                    "INSERT INTO intraday_funding(run_id,revision,funding) VALUES(?,1,?) "
                    "ON CONFLICT(run_id) DO UPDATE SET revision=revision+1,funding=excluded.funding",
                    (key, json.dumps(funding, allow_nan=False)),
                )
            if mandate is not None:
                current = self.intraday_active()
                if not current or current["funding_revision"] != mandate["revision"] or not funding:
                    raise ValueError("stale recurring authorisation")
                self.execute(
                    "INSERT INTO intraday_mandates "
                    "(id,run_id,revision,terms,funding,account_id,paper,signed_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        mandate["id"],
                        key,
                        mandate["revision"],
                        mandate["terms"],
                        json.dumps(funding),
                        mandate["account_id"],
                        mandate["paper"],
                        mandate["signed_at"],
                    ),
                )
            # Existing positions and their confirmed exits are independent of the next watch.
            self.execute(
                "UPDATE intraday_live SET state='expired' WHERE state IN ('idea','armed') "
                "AND json_extract(context,'$.track') IS NULL"
            )
        return True

    def intraday_day(self, key: str, day: str, pnl: float, detail: dict) -> None:
        self.execute(
            "INSERT INTO intraday_days VALUES(?,?,?,?)", (key, day, pnl, json.dumps(detail, allow_nan=False))
        )

    def intraday_days(self, key: str, offset: int = 0, limit: int = 2000) -> list[dict]:
        return self.query(
            "SELECT day,pnl,context FROM intraday_days WHERE run_id=? ORDER BY day LIMIT ? OFFSET ?",
            (key, limit, offset),
        )

    def intraday_curve(self, key: str) -> list[dict]:
        return self.query("SELECT day,pnl FROM intraday_days WHERE run_id=? ORDER BY day", (key,))

    def intraday_exceptions(self, key: str) -> list[dict]:
        """Only the stored days needed to explain a historical size or pricing failure."""
        return self.query(
            "SELECT day,context FROM intraday_days WHERE run_id=? AND "
            """(instr(context,'"sizing"') OR instr(context,'"gap"') OR instr(context,'"exit_thin"')) """
            "ORDER BY day",
            (key,),
        )

    def intraday_get_cache(self, key: str) -> bytes | None:
        return self.scalar("SELECT payload FROM intraday_cache WHERE key=?", (key,))

    def intraday_set_cache(self, key: str, data: bytes) -> None:
        self.execute("INSERT OR IGNORE INTO intraday_cache VALUES(?,?,?)", (key, iso(utcnow()), data))

    def intraday_news_start(self, *, include_rtpr: bool = False) -> str | None:
        """The first dated news links kept since this capability was installed."""
        return self.scalar(
            "SELECT v.received_at FROM news_versions v JOIN news n ON n.id=v.news_id "
            "WHERE v.legacy=0 AND v.asof_symbols IS NOT NULL AND v.asof_symbols!='[]' AND v.title!='' "
            "AND (? OR n.source!='rtpr') ORDER BY v.received_at,v.id LIMIT 1",
            (int(include_rtpr),),
        )

    def intraday_news(self, start: str, end: str, *, include_rtpr: bool = False) -> list[dict]:
        # No mutable article title, current importance, event outcome, or final cluster membership.
        rows = self.query(
            "SELECT v.id,v.received_at,v.published_at,v.title,v.asof_symbols AS symbols,v.revision,n.source "
            "FROM news_versions v JOIN news n ON n.id=v.news_id "
            "WHERE v.legacy=0 AND v.asof_symbols IS NOT NULL AND v.received_at>=? "
            "AND v.received_at<=? AND v.published_at<=? AND v.title!='' "
            "AND (? OR n.source!='rtpr') "
            "ORDER BY v.received_at,v.id",
            (start, end, end, int(include_rtpr)),
        )
        if include_rtpr:
            # A second ticker may arrive in another poll. Never backdate that association
            # to the first ticker, or mutate the original version and its content digest.
            rows.extend(
                self.query(
                    "SELECT v.id,l.received_at,v.published_at,v.title,json_group_array(l.symbol) AS symbols,"
                    "'initial' AS revision,'rtpr' AS source FROM rtpr_symbol_receipts l "
                    "JOIN news_versions v ON v.id=l.version_id "
                    "WHERE l.received_at BETWEEN ? AND ? AND v.published_at<=? "
                    "GROUP BY v.id,l.received_at",
                    (start, end, end),
                )
            )
            rows.sort(key=lambda r: (r["received_at"], r["id"]))
        return rows

    def intraday_add(self, row: dict) -> bool:
        return bool(
            self.execute(
                "INSERT OR IGNORE INTO intraday_live VALUES(?,?,?,?,?,?,?)",
                (
                    row["id"],
                    row["run_id"],
                    row["day"],
                    row["symbol"],
                    row["state"],
                    json.dumps(row["context"], allow_nan=False),
                    iso(utcnow()),
                ),
            ).rowcount
        )

    def intraday_live(self, key: str) -> dict | None:
        return self.one("SELECT * FROM intraday_live WHERE id=?", (key,))

    _BUSY = "SELECT * FROM intraday_live WHERE state IN ('armed','entry','open','cancel','closing','blocked')"

    def intraday_positions(self) -> list[dict]:
        return self.query(self._BUSY + " ORDER BY rowid")

    def intraday_owner(self, name: str) -> dict | None:
        return self.one(self._BUSY + " AND symbol=?", (name,))

    def intraday_busy(self, track: str = "") -> dict | None:
        return self.one(self._BUSY + " AND coalesce(json_extract(context,'$.track'),'')=?", (track,))

    def intraday_today(self, day: str, track: str = "") -> list[dict]:
        return self.query(
            "SELECT * FROM intraday_live WHERE day=? "
            "AND coalesce(json_extract(context,'$.track'),'')=? ORDER BY rowid",
            (day, track),
        )

    def intraday_closed(self, day: str, track: str, run_id: str) -> list[dict]:
        """Switching a standalone replay between watch modes must not reset its daily limits."""
        if track:
            scopes = (
                "json_extract(context,'$.track')=? OR (run_id=? AND json_extract(context,'$.track') IS NULL)"
            )
            args = (track, run_id)
        else:
            # Retain the shared daily count across replacements of the original watch.
            scopes = "json_extract(context,'$.track') IS NULL OR json_extract(context,'$.track')=?"
            args = (day_rules.track_key(run_id, 0),)
        return self.query(
            f"SELECT * FROM intraday_live WHERE state='closed' AND day=? AND ({scopes}) ORDER BY rowid",
            (day, *args),
        )

    def intraday_recent(self, limit: int = 50, offset: int = 0) -> list[dict]:
        return self.query("SELECT * FROM intraday_live ORDER BY rowid DESC LIMIT ? OFFSET ?", (limit, offset))

    def intraday_change(self, row: dict, state: str, **fields: Any) -> bool:
        """Compare and swap. Claim *before* any broker call, also when only its receipt is pending."""
        with self._lock:
            try:
                current = self.intraday_live(row["id"])
                if not current or any(
                    current[k] != row[k] for k in ("run_id", "day", "symbol", "state", "context")
                ):
                    return False
                saved = current["context"] | fields
                if state in ("armed", "entry"):
                    track = saved.get("track", "")
                    grant = self.intraday_mandate(track)
                    if self.portfolio_owner(row["symbol"]) or (
                        track and not day_rules.same_watch(self.intraday_active(track), row)
                    ):
                        return False
                    if saved.get("mandate_id") != (grant or {}).get("id"):
                        return False
                full = state in {"armed", "entry", "cancel", "closing", "blocked"}
                if full:
                    self._conn.execute("PRAGMA synchronous=FULL")
                try:
                    return bool(
                        self.execute(
                            "UPDATE intraday_live SET state=?,context=?,updated_at=? WHERE id=? AND state=?",
                            (
                                state,
                                json.dumps(saved, allow_nan=False),
                                iso(utcnow()),
                                row["id"],
                                row["state"],
                            ),
                        ).rowcount
                    )
                finally:
                    if full:
                        self._conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.IntegrityError:
                return False

    def intraday_recover(self) -> None:
        # Work is never silently re-started. Confirmed exposure stays on file for reconciliation.
        self.execute("UPDATE intraday_runs SET state='interrupted' WHERE state='running'")
        self.execute("UPDATE intraday_live SET state='expired' WHERE state IN ('idea','armed')")

    def intraday_meter(self, day: str, usage: dict | None = None) -> dict:
        if usage is not None:
            self.execute(
                "INSERT INTO intraday_usage VALUES (?,?) ON CONFLICT(day) "
                "DO UPDATE SET context=excluded.context",
                (day, json.dumps(usage)),
            )
        return (self.one("SELECT context FROM intraday_usage WHERE day=?", (day,)) or {}).get("context", {})

    # --- decision replay ------------------------------------------------------------

    def add_replay(
        self, symbol: str, key: str, kind: str, start: str, until: str, evidence: dict[str, Any]
    ) -> dict[str, Any]:
        """Open one episode. Until a terminal mark there is only one episode for its key."""
        with self.transaction():
            previous = self.one(
                "SELECT r.* FROM decision_replays r WHERE r.replay_key = ? ORDER BY r.id DESC LIMIT 1",
                (key,),
            )
            if previous is not None and previous["until_at"] >= start:
                terminal = self.scalar(
                    "SELECT MAX(seen_at) FROM decision_replay_marks WHERE replay_id = ? "
                    "AND name = 'recovered'",
                    (previous["id"],),
                )
                if terminal is None or terminal >= start or kind == "opportunity":
                    return self._replay_record(previous)
            cursor = self._conn.execute(
                "INSERT INTO decision_replays (symbol, replay_key, kind, opened_at, until_at, evidence) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (symbol, key, kind, start, until, json.dumps(evidence, ensure_ascii=False)),
            )
            return {
                "id": cursor.lastrowid,
                "symbol": symbol,
                "replay_key": key,
                "kind": kind,
                "opened_at": start,
                "until_at": until,
                "evidence": evidence,
            }

    @staticmethod
    def _replay_record(row: dict[str, Any]) -> dict[str, Any]:
        return row | {"evidence": json.loads(row["evidence"])}

    def latest_replay(self, key: str) -> dict[str, Any] | None:
        row = self.one("SELECT * FROM decision_replays WHERE replay_key = ? ORDER BY id DESC LIMIT 1", (key,))
        return self._replay_record(row) if row is not None else None

    def replay_episodes(
        self, symbol: str = "", *, active_at: str = "", since: str = "", limit: int = 100, after: int = 0
    ) -> list[dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM decision_replays WHERE (? = '' OR symbol = ?) AND (? = '' OR until_at >= ?) "
            "AND (? = '' OR opened_at >= ?) AND id > ? ORDER BY id DESC LIMIT ?",
            (symbol, symbol, active_at, active_at, since, since, after, limit),
        )
        return [self._replay_record(row) for row in rows]

    def replay_marks(self, replay_ids: Iterable[int]) -> dict[int, dict[str, dict[str, Any]]]:
        ids = list(replay_ids)
        if not ids:
            return {}
        rows = self.query(
            f"SELECT * FROM decision_replay_marks WHERE replay_id IN ({','.join('?' for _ in ids)})", ids
        )
        marks: dict[int, dict[str, dict[str, Any]]] = {}
        for row in rows:
            marks.setdefault(row["replay_id"], {})[row["name"]] = {
                "seen_at": row["seen_at"],
                **json.loads(row["reading"]),
            }
        return marks

    def add_replay_mark(self, replay_id: int, name: str, seen_at: str, reading: dict[str, Any]) -> bool:
        return bool(
            self.execute(
                "INSERT OR IGNORE INTO decision_replay_marks VALUES (?, ?, ?, ?)",
                (replay_id, name, seen_at, json.dumps(reading, ensure_ascii=False)),
            ).rowcount
        )

    def add_replay_alert(
        self, replay_id: int, name: str, seen_at: str, reading: dict[str, Any], alert: dict[str, Any]
    ) -> dict[str, Any] | None:
        """The opportunity alert and its mark survive a crash together."""
        with self.transaction():
            if self.add_replay_mark(replay_id, name, seen_at, reading):
                return alert | {"id": self.add_alert(alert)}
        return None

    # --- local portfolio history and imported copies --------------------------------

    def save_portfolio_day(self, key: str, day: str, equity: float, weights: list[dict] | None) -> None:
        self.execute(
            "INSERT INTO portfolio_days VALUES (?, ?, ?, ?) ON CONFLICT(account_key, day) "
            "DO UPDATE SET equity = excluded.equity, weights = excluded.weights",
            (key, day, equity, json.dumps(weights) if weights is not None else None),
        )

    def portfolio_days(self, key: str, start: str, end: str) -> list[dict]:
        rows = self.query(
            "SELECT day, equity, weights FROM portfolio_days WHERE account_key = ? "
            "AND day BETWEEN ? AND ? ORDER BY day LIMIT 367",
            (key, start, end),
        )
        for row in rows:
            if row["weights"] is not None:
                row["weights"] = json.loads(row["weights"])
        return rows

    def save_community_item(self, key: str, title: str, bundle: str) -> dict:
        self.execute(
            "INSERT INTO community_library VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            (key, title, iso(utcnow()), bundle),
        )
        return self.one("SELECT id, title, created_at FROM community_library WHERE id = ?", (key,)) or {}

    def community_items(self) -> list[dict]:
        return self.query(
            "SELECT id, title, created_at FROM community_library ORDER BY created_at DESC, rowid DESC"
        )

    def community_index(self) -> list[dict]:
        """Project only the fields needed to browse copies, never prompt text or positions."""
        return self.query(
            """SELECT id, title, created_at,
               (SELECT json_group_array(key) FROM json_each(bundle, '$.prompts')) AS task_names,
               json_extract(bundle, '$.portfolio.source') AS source_kind,
               json_extract(bundle, '$.portfolio.measure') AS measure,
               json_extract(bundle, '$.portfolio.points') AS chart_points,
               json_array_length(bundle, '$.portfolio.snapshots') AS snapshot_count,
               json_extract(bundle, '$.portfolio.snapshots[#-1].day') AS last_snapshot
               FROM community_library ORDER BY created_at DESC, rowid DESC"""
        )

    def community_item(self, key: str) -> dict | None:
        item = self.one("SELECT id, title, created_at, bundle FROM community_library WHERE id = ?", (key,))
        if item is not None:
            item["bundle"] = json.loads(item["bundle"])
        return item

    def community_undo(self) -> dict | None:
        row = self.one("SELECT value FROM community_undo WHERE slot = 1")
        return row["value"] if row else None

    def set_community_undo(self, undo: dict | None) -> None:
        if undo is None:
            self.execute("DELETE FROM community_undo WHERE slot = 1")
        else:
            self.execute("INSERT OR REPLACE INTO community_undo VALUES (1, ?)", (json.dumps(undo),))

    # --- settings and cache ----------------------------------------------------------

    def load_settings(self) -> dict[str, dict[str, Any]]:
        return {row["section"]: row["value"] for row in self.query("SELECT section, value FROM settings")}

    def save_settings(self, section: str, value: dict[str, Any]) -> None:
        self.execute(
            "INSERT INTO settings (section, value) VALUES (?, ?) "
            "ON CONFLICT (section) DO UPDATE SET value = excluded.value",
            (section, json.dumps(value, ensure_ascii=False)),
        )

    def add_dashboard_session(self, digest: str, lifetime: int) -> None:
        now = time.time()
        with self.transaction():
            self.execute("DELETE FROM dashboard_sessions WHERE expires_at <= ?", (now,))
            self.execute("INSERT INTO dashboard_sessions VALUES (?, ?)", (digest, now + lifetime))

    def dashboard_session_active(self, digest: str) -> bool:
        return bool(
            self.scalar(
                "SELECT 1 FROM dashboard_sessions WHERE digest = ? AND expires_at > ?", (digest, time.time())
            )
        )

    def revoke_dashboard_session(self, digest: str) -> None:
        self.execute("DELETE FROM dashboard_sessions WHERE digest = ?", (digest,))

    def clear_dashboard_sessions(self) -> None:
        self.execute("DELETE FROM dashboard_sessions")
        self.execute("DELETE FROM reader_tokens")

    def audit_rows(self, symbol: str, start: str, stop: str) -> dict[str, list[dict[str, Any]]]:
        """A bounded read transaction. Follow explicit references back across the start date."""
        result: dict[str, list[dict[str, Any]]] = {}
        with self.calibration_snapshot() as reader:
            db = reader._conn
            deadline = time.monotonic() + 10
            remaining, budget = 5000, 8 * 1024 * 1024
            old_limit = db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, budget)
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)

            def take(table: str, where: str, params: tuple = (), columns: str = "*") -> list[dict]:
                nonlocal remaining, budget
                rows: list[dict[str, Any]] = []
                for row in db.execute(f"SELECT {columns} FROM {table} WHERE {where}", params):
                    budget -= sum(len(v.encode()) if isinstance(v, str) else 8 for v in row)
                    remaining -= 1
                    if remaining < 0 or budget < 0:
                        raise OverflowError
                    rows.append(_decode(row))
                result.setdefault(table, []).extend(rows)
                return result[table]

            def within(*fields: str) -> str:
                return "(" + " OR ".join(f"({k}>=?2 AND {k}<?3)" for k in fields) + ")"

            scope = (symbol, start, stop)
            try:
                changes = take("audit_changes", "symbol=?1 AND " + within("at"), scope)
                indexed = {
                    kind: json.dumps([r["record_id"] for r in changes if r["kind"] == kind])
                    for kind in ("standing_orders", "event_watches", "orders", "advisories")
                }

                def selected(kind: str, *times: str) -> list[dict]:
                    return take(
                        kind,
                        "symbol=?1 AND (" + within(*times) + " OR id IN (SELECT value FROM json_each(?4)))",
                        (*scope, indexed[kind]),
                    )

                orders = selected("orders", "created_at", "updated_at")
                keys = json.dumps([r["client_order_id"] for r in orders])
                standing = take(
                    "standing_orders",
                    "symbol=?1 AND ("
                    + within("created_at", "settled_at")
                    + " OR id IN (SELECT value FROM json_each(?4))"
                    " OR client_order_id IN (SELECT value FROM json_each(?5))"
                    " OR correction_id IN (SELECT value FROM json_each(?5)))",
                    (*scope, indexed["standing_orders"], keys),
                    # The current plan may even postdate the export window. Read the original
                    # signature from the first recorded transition, in insertion order.
                    "*, (SELECT previous_advisory_id FROM audit_changes WHERE kind='standing_orders' "
                    "AND record_id=standing_orders.id AND symbol=?1 ORDER BY id LIMIT 1) "
                    "AS signed_advisory_id,"
                    "(SELECT previous_step_id FROM audit_changes WHERE kind='standing_orders' "
                    "AND record_id=standing_orders.id AND symbol=?1 ORDER BY id LIMIT 1) AS signed_step_id",
                )
                for row in standing:
                    row["signed_advisory_id"] = row["signed_advisory_id"] or row["advisory_id"]
                    row["signed_step_id"] = row["signed_step_id"] or row["step_id"]
                watches = take(
                    "event_watches",
                    "symbol=?1 AND ("
                    + within("armed_at", "decided_at")
                    + " OR id IN (SELECT value FROM json_each(?4))"
                    " OR id IN (SELECT value FROM json_each(?5)))",
                    (*scope, indexed["event_watches"], json.dumps([r["watch_id"] for r in standing])),
                )
                alerts = take(
                    "alerts",
                    "symbol=?1 AND " + within("created_at"),
                    scope,
                    "id,created_at,level,symbol,advisory_id,plan_step,title,body",
                )
                steps = take(
                    "plan_steps",
                    "symbol=?1 AND ("
                    + within("due_at", "reminded_at", "told_at", "settled_at")
                    + " OR advisory_id IN (SELECT id FROM advisories WHERE symbol=?1 AND "
                    + within("created_at")
                    + ") OR done_by IN (SELECT value FROM json_each(?4))"
                    " OR advisory_id||'/'||step_id IN (SELECT value FROM json_each(?5)))",
                    (
                        *scope,
                        keys,
                        json.dumps(
                            [f"{r['record_id']}/{r['step_id']}" for r in changes if r["kind"] == "plan_steps"]
                        ),
                    ),
                )
                # All that is on record of the state of just these records, whenever it changed: how an
                # authorisation came down from its signing, and whether a state in between is missing.
                # Charge every additional row to the same budget.
                take(
                    "audit_changes",
                    "symbol=?1 AND NOT (at>=?2 AND at<?3) AND ("
                    "(kind='standing_orders' AND record_id IN (SELECT value FROM json_each(?4)))"
                    " OR (kind='orders' AND record_id IN (SELECT value FROM json_each(?5)))"
                    " OR (kind='event_watches' AND record_id IN (SELECT value FROM json_each(?6)))"
                    " OR (kind='plan_steps' AND record_id||'/'||step_id IN "
                    "(SELECT value FROM json_each(?7))))",
                    (
                        *scope,
                        *(json.dumps([r["id"] for r in rows]) for rows in (standing, orders, watches)),
                        json.dumps([f"{r['advisory_id']}/{r['step_id']}" for r in steps]),
                    ),
                )
                changes.sort(key=lambda r: r["id"])
                reviews = take(
                    "checkpoint_reviews", "symbol=?1 AND " + within("checked_at", "started_at"), scope
                )
                aids = {
                    r["advisory_id"]
                    for rows in (standing, watches, alerts, steps, reviews, changes)
                    for r in rows
                    if r["advisory_id"]
                }
                aids.update(r["previous_advisory_id"] for r in changes if r["previous_advisory_id"])
                aids.update(r["signed_advisory_id"] for r in standing)
                versions = take(
                    "advisories",
                    "symbol=?1 AND ("
                    + within("created_at", "split_at")
                    + " OR id IN (SELECT value FROM json_each(?4))"
                    " OR id IN (SELECT value FROM json_each(?5)))",
                    (*scope, indexed["advisories"], json.dumps(sorted(aids))),
                )
                created = {r["id"]: r["created_at"] for r in versions}
                for row in standing:
                    # A legacy order may have been inherited before transitions were logged.
                    # Its earliest surviving reference cannot be the signature if it came later.
                    if created.get(row["signed_advisory_id"], "") > row["created_at"]:
                        row["signed_advisory_id"] = row["signed_step_id"] = None
                trades = take(
                    "intraday_live",
                    "symbol=?1 AND ("
                    + within("updated_at")
                    + " OR (day>=substr(?2,1,10) AND day<substr(?3,1,10)))",
                    scope,
                )
                grants = json.dumps([r["context"].get("mandate_id") for r in trades])
                for table in ("intraday_tracks", "intraday_mandates"):
                    take(
                        table,
                        "id IN (SELECT value FROM json_each(?))",
                        (grants,),
                        "id,run_id,account_id,paper,terms,funding,signed_at,revoked_at"
                        + (",track,member,automatic,revision" if table == "intraday_tracks" else ",revision"),
                    )
                positions = take(
                    "portfolio_positions",
                    "symbol=?1 AND ("
                    + within("updated_at")
                    + " OR id IN (SELECT position_id FROM portfolio_children "
                    "WHERE client_order_id IN (SELECT value FROM json_each(?4))))",
                    (*scope, keys),
                )
                take(
                    "portfolio_children",
                    "position_id IN (SELECT value FROM json_each(?))",
                    (json.dumps([r["id"] for r in positions]),),
                )
                take(
                    "portfolio_grants",
                    "id IN (SELECT value FROM json_each(?))",
                    (json.dumps([r["grant_id"] for r in positions]),),
                    "id,strategy,account_id,paper,terms,funding,context,signed_at,paused_at,revoked_at",
                )
            except sqlite3.Error as error:
                if error.sqlite_errorcode in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_TOOBIG):
                    raise OverflowError from error
                raise
            finally:
                db.set_progress_handler(None, 0)
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, old_limit)
        return result

    def reader_binding(self) -> str:
        return self.scalar("SELECT binding FROM reader_tokens LIMIT 1") or ""

    def retire_reader_tokens(self, binding: str) -> None:
        self.execute("DELETE FROM reader_tokens WHERE binding != ?", (binding,))

    def reader_tokens(self) -> list[dict[str, Any]]:
        return self.query("SELECT id,name,created_at,last_used_at FROM reader_tokens ORDER BY rowid DESC")

    def add_reader_token(self, ident: str, name: str, digest: str, binding: str) -> None:
        self.execute(
            "INSERT INTO reader_tokens VALUES (?,?,?,?,NULL,?)", (ident, name, digest, iso(utcnow()), binding)
        )

    def revoke_reader_token(self, ident: str) -> None:
        self.execute("DELETE FROM reader_tokens WHERE id=?", (ident,))

    def reader_token_active(self, digest: str) -> bool:
        return bool(self.scalar("SELECT 1 FROM reader_tokens WHERE digest=?", (digest,)))

    def use_reader_token(self, digest: str) -> bool:
        return bool(
            self.execute(
                "UPDATE reader_tokens SET last_used_at=? WHERE digest=?", (iso(utcnow()), digest)
            ).rowcount
        )

    def reader_feed(self, kind: str, limit: int) -> list[dict[str, Any]]:
        # No text written by a reader, model, broker or publisher crosses this boundary.
        queries = {
            "advisories": "SELECT id,symbol,created_at,stance,conviction,importance FROM advisories",
            "plans": "SELECT id,symbol,created_at,split_at IS NOT NULL AS suspended,"
            "(SELECT COUNT(*) FROM plan_steps WHERE advisory_id=a.id AND status='due') AS due_steps "
            "FROM advisories a WHERE id=(SELECT MAX(id) FROM advisories WHERE symbol=a.symbol)",
            "alerts": "SELECT id,symbol,created_at,level,advisory_id FROM alerts",
        }
        return self.query(queries[kind] + " ORDER BY id DESC LIMIT ?", (min(100, max(1, limit)),))

    def cache_get(self, key: str, max_age_seconds: float | None = None) -> Any | None:
        row = self.one("SELECT value, fetched_at FROM cache WHERE key = ?", (key,))
        if row is None:
            return None
        if max_age_seconds is not None and time.time() - row["fetched_at"] > max_age_seconds:
            return None
        return row["value"]

    def cache_put(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO cache (key, value, fetched_at) VALUES (?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, fetched_at = excluded.fetched_at",
            (key, json.dumps(value, ensure_ascii=False, separators=(",", ":")), time.time()),
        )

    def last_day_puts(self, symbol: str, day: str) -> list[dict[str, Any]] | None:
        """The puts of ``symbol`` last written down as held with ``day`` their last, whichever
        account's record was written last (``put_settlement`` is the record itself, by account).
        None where nothing was written down for that day."""
        rows = self.query(
            "SELECT key FROM cache WHERE key = ? OR key LIKE ? ORDER BY fetched_at DESC, key DESC LIMIT 1",
            (f"plan:lastday:{symbol}", f"plan:lastday:{symbol}:%"),
        )
        kept = (self.cache_get(rows[0]["key"]) if rows else None) or {}
        return kept.get("puts") if kept.get("day") == day else None

    def keep_last_day_puts(self, symbol: str, day: str, puts: list[dict[str, Any]] | None) -> None:
        self.cache_put(f"plan:lastday:{symbol}", {"day": day, "puts": puts})

    def put_settlement(self, symbol: str, account: str | None = None) -> dict[str, Any] | None:
        """What is written down of the puts of ``symbol`` that ``account`` holds and that expire
        first: ``day`` (their last), ``puts``, ``shares`` (the shares held beside them when they
        were last written down; None where not known), ``events`` (what the broker's record said
        became of them), ``later`` (the lots after them, kept while these are in doubt) and
        ``released`` (when the reader said they had looked). It stands from the bell of that day
        until something proves what became of the puts, however many days that takes
        (``overlays.at_the_bell``). The planner writes it; the desk goes by it.

        Kept by account: one account's puts say nothing of another's. A record written before
        that (under the stock alone, with no shares) is taken to be of whichever account asks,
        until that account has one of its own: nothing is then taken to have been delivered, and
        it stands like any other until it is accounted for.
        """
        kept = self.cache_get(f"plan:lastday:{symbol}:{account}") if account else None
        if kept is None:
            kept = self.cache_get(f"plan:lastday:{symbol}")
        if not kept or not kept.get("day") or not kept.get("puts"):
            return None
        blank = {"shares": None, "released": None, "account": None, "later": []}
        return blank | kept | {"events": kept.get("events") or []}

    def keep_put_settlement(
        self, symbol: str, record: dict[str, Any] | None, account: str | None = None
    ) -> None:
        """Write down ``record`` for ``account``; None: nothing is kept in mind (which is written
        down too, so that an older record under the stock alone is not taken up again)."""
        key = f"plan:lastday:{symbol}:{account}" if account else f"plan:lastday:{symbol}"
        self.cache_put(
            key, (record | {"v": 2, "account": account}) if record else {"day": None, "puts": None}
        )

    def cache_drop(self, prefix: str) -> None:
        self.execute("DELETE FROM cache WHERE key LIKE ?", (prefix + "%",))

    def claim_first_plan(self, symbol: str) -> bool:
        """Whether the guide's one request for a stock's first analysis is still to be made; it now is."""
        claimed = self.execute(
            "INSERT OR IGNORE INTO cache (key, value, fetched_at) VALUES (?, 'true', ?)",
            (f"first-plan:{symbol}", time.time()),
        )
        return claimed.rowcount > 0

    def forget_first_plan(self, symbol: str) -> None:
        self.execute("DELETE FROM cache WHERE key = ?", (f"first-plan:{symbol}",))

    # --- watchlist --------------------------------------------------------------------

    def watchlist(self) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM watchlist ORDER BY added_at, symbol")

    def watch(self, symbol: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM watchlist WHERE symbol = ?", (symbol,))

    def add_watch(self, symbol: str, name: str, cik: str | None) -> None:
        self.execute(
            "INSERT OR IGNORE INTO watchlist (symbol, name, cik, added_at) VALUES (?, ?, ?, ?)",
            (symbol, name, cik, iso(utcnow())),
        )
        self._plan_written(symbol)

    def set_watch_identity(self, symbol: str, name: str, cik: str) -> None:
        self.execute("UPDATE watchlist SET name = ?, cik = ? WHERE symbol = ?", (name, cik, symbol))

    def update_watch(self, symbol: str, fields: dict[str, Any], *, automatic: Iterable[str] = ()) -> None:
        allowed = {
            "shares",
            "cost_basis",
            "note",
            "muted",
            "peers",
            "sector_etf",
            "theme_etf",
            "comparison_hint",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        automatic = set(automatic) & set(COMPARISON_FIELDS)
        with self.transaction():
            watch = self.watch(symbol)
            if watch is None:
                return
            comparison = watch["comparison"]
            before = comparison.copy()
            for field in COMPARISON_FIELDS:
                if field in automatic:
                    comparison.pop(field, None)
                    updates[field] = [] if field == "peers" else ""
                elif field in updates:
                    comparison[field] = {"by": "reader"}
            if comparison != before:
                updates["comparison"] = comparison
            self._write_watch(symbol, updates)

    def _write_watch(self, symbol: str, updates: dict[str, Any]) -> None:
        if updates:
            assignments = ", ".join(f"{column} = ?" for column in updates)
            values = [json.dumps(value) if key in JSON_COLUMNS else value for key, value in updates.items()]
            self.execute(f"UPDATE watchlist SET {assignments} WHERE symbol = ?", (*values, symbol))

    def begin_comparison(self, symbol: str, fields: list[str], run: str, at: str) -> list[str]:
        """Mark the fields a run looks for. One the agent filled in part keeps what it holds, and who
        filled it, until the run says otherwise."""
        with self.transaction():
            watch = self.watch(symbol)
            if watch is None:
                return []
            comparison = watch["comparison"]
            missing = [field for field in fields if comparison_due(watch, field, at)]
            for field in missing:
                kept = comparison.get(field) if comparison_source(watch, field) == "agent" else None
                comparison[field] = {**(kept or {}), "run": run, "at": at}
            if missing:
                self._write_watch(symbol, {"comparison": comparison})
            return missing

    def finish_comparison(
        self,
        symbol: str,
        run: str,
        choices: dict[str, list[dict[str, str]]],
        *,
        outcome: str,
        short: dict[str, dict[str, Any]] | None = None,
    ) -> bool:
        """Save what a run found. ``short`` says, field by field, what fell short and why: peers
        found but fewer than a group (``partial``, saved and looked for again), a fund that has no
        peers (``fund``), or nothing found (the run's ``outcome``), each with the model's reason."""
        short = short or {}
        with self.transaction():
            watch = self.watch(symbol)
            if watch is None:
                return False
            comparison, updates = watch["comparison"], {}
            changed = False
            for field in COMPARISON_FIELDS:
                entry = comparison.get(field) or {}
                if entry.get("run") != run or comparison_source(watch, field) == "reader":
                    continue
                changed = True
                said = short.get(field) or {}
                note = {"note": said["note"]} if said.get("note") else {}
                kept = entry.get("evidence") or [] if entry.get("by") == "agent" else []
                if (evidence := choices.get(field)) and len(evidence) >= len(kept):
                    symbols = [item["symbol"] for item in evidence]
                    updates[field] = symbols if field == "peers" else symbols[0]
                    partial = {"outcome": "partial"} if said.get("outcome") == "partial" else {}
                    comparison[field] = (
                        {"at": entry["at"], "by": "agent", "evidence": evidence} | partial | note
                    )
                elif entry.get("by") == "agent":
                    # A second look that found less keeps what the first found.
                    comparison[field] = {key: value for key, value in entry.items() if key != "run"}
                else:
                    comparison[field] = {"at": entry["at"], "outcome": said.get("outcome") or outcome} | note
            if changed:
                self._write_watch(symbol, updates | {"comparison": comparison})
            return changed

    def remove_watch(self, symbol: str) -> None:
        self.execute("DELETE FROM watchlist WHERE symbol = ?", (symbol,))
        self.execute("DELETE FROM story_links WHERE symbol = ?", (symbol,))
        self.execute("DELETE FROM plan_steps WHERE symbol = ?", (symbol,))
        self.execute("DELETE FROM discussion WHERE symbol = ?", (symbol,))
        self._plan_written(symbol)

    # --- news -------------------------------------------------------------------------

    def _backfill_versions(self) -> None:
        """Older libraries have only the stored text and the article's original receipt time."""
        after = 0
        while batch := self.query(
            "SELECT n.* FROM news n WHERE id > ? AND NOT EXISTS "
            "(SELECT 1 FROM news_versions v WHERE v.news_id = n.id) ORDER BY id LIMIT 250",
            (after,),
        ):
            with self.transaction():
                for article in batch:
                    self._record_version(article, article["fetched_at"], legacy=True)
            after = batch[-1]["id"]

    def _backfill_answers(self) -> None:
        """An earlier release kept what an article came to with the article, for all its stocks alike, so for
        all of them it stays closed. Whose analysis read it is known from the analyses. The reason it was
        left alone goes with a stock only where the article is about no other."""
        self.execute(
            "INSERT INTO page_answers (symbol, news_id, result, note, settled_at, owed) "
            "SELECT s.symbol, n.id, CASE WHEN n.status='analyzed' AND EXISTS (SELECT 1 FROM advisories a, "
            "json_each(a.news_ids) j WHERE a.symbol=s.symbol AND j.value=n.id) "
            "THEN 'rethink' ELSE 'none' END, "
            "CASE WHEN n.status='weighed' AND json_array_length(n.symbols)=1 THEN n.plan_note ELSE '' END, "
            "n.fetched_at, 0 FROM news n JOIN news_symbols s ON s.news_id=n.id "
            f"WHERE n.status IN ('weighed','analyzed') AND n.source NOT IN {MONITORED} "
            "AND NOT EXISTS (SELECT 1 FROM page_answers WHERE news_id=n.id)"
        )

    def _record_version(self, article: dict, received: str, *, legacy=False, previous=None) -> None:
        if previous is not None:
            self.execute("DELETE FROM triage_gaps WHERE news_id=?", (article["id"],))
        title, body = article["title"], article.get("content") or ""
        revision = fact_history.revision_kind(title)
        if previous is None and revision == "updated":
            revision = "initial"
        filing = fact_history.is_502(article)
        version = self._conn.execute(
            "INSERT INTO news_versions (news_id, received_at, published_at, title, origin, url, "
            "digest, body_hash, revision, sec_item, report_period, legacy, asof_symbols) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                article["id"],
                received,
                article["published_at"],
                title,
                fact_history.origin(article),
                article.get("url", ""),
                fact_history.digest(article),
                fact_history.fingerprint(body) if body else "",
                revision,
                fact_history.sec_502(body) if filing else None,
                article.get("report_period"),
                legacy,
                None if legacy else json.dumps(article.get("symbols", [])),
            ),
        ).lastrowid
        self._conn.executemany(
            "INSERT INTO fact_claims (version_id, topic, person, role, stage, claim, occurred_on, "
            "uncertain, recall, denied) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(version, *claim) for claim in fact_history.claims(article)],
        )

    def _news_attachments(self, item: dict) -> None:
        if item.get("source") == "moomoo" and item.get("files"):
            self.execute(
                "INSERT OR REPLACE INTO news_attachments(news_id,files) "
                "SELECT id,? FROM news WHERE uid=? AND published_at<=?",
                (json.dumps(item["files"]), item["uid"], item["published_at"]),
            )

    def refresh_news(self, item: dict, *, first_title: Callable[[dict], None] | None = None) -> dict | None:
        """A repeated poll may enrich a story. Preserve the text that an earlier judgment saw."""
        with self.transaction():
            self._news_attachments(item)
            return self._refresh_news(item, first_title=first_title)

    def _refresh_news(self, item: dict, *, first_title: Callable[[dict], None] | None = None) -> dict | None:
        current = self.one(
            "SELECT n.*, v.id AS version_id, v.report_period, v.digest FROM news n "
            "JOIN news_versions v ON n.id = v.news_id WHERE n.uid = ? ORDER BY v.id DESC LIMIT 1",
            (item["uid"],),
        )
        if not current or item["published_at"] < current["published_at"]:
            return
        if current["source"] == "rtpr" and not item["title"]:
            return  # A body-free REST reference can never erase a pushed headline.
        explicit = fact_history.revision_kind(item["title"]) != "updated"
        body = item.get("content") or ""
        changed = bool(body.strip() and body != current["content"])
        summary = item.get("summary") or ""
        # Moomoo returns a different excerpt of a shared article for each matching symbol.
        scoped_excerpt = (
            current["source"] == "moomoo"
            and item["published_at"] == current["published_at"]
            and current["summary"]
            and (len(current["symbols"]) > 1 or item.get("symbols") != current["symbols"])
        )
        revised = bool(summary.strip() and summary != current["summary"] and not scoped_excerpt)
        if not changed and not revised and item["title"] == current["title"]:
            return
        if current["source"] == "sec" and not changed:
            return  # locally translated form labels are not changes to a filing
        replace = explicit or item["title"] != current["title"]
        updated = current | {
            "title": item["title"],
            "summary": summary if summary.strip() or replace else current["summary"],
            "content": body if body.strip() or replace else current["content"],
            "published_at": item["published_at"],
            "url": item.get("url") or current["url"],
        }
        digest = fact_history.digest(updated)
        if digest == current["digest"] or self.scalar(
            "SELECT 1 FROM news_versions WHERE news_id = ? AND digest = ?", (current["id"], digest)
        ):
            return
        self.execute(
            "UPDATE news_versions SET previous_text = ? WHERE id = ?",
            (json.dumps([current["summary"], current["content"]], ensure_ascii=False), current["version_id"]),
        )
        # An index entry has no text to revise. The first headline is a new observation,
        # including for historical replay, and uses the normal age, noise and cluster rules.
        first = current["source"] == "rtpr" and not current["title"]
        received = iso(utcnow())
        self._record_version(updated, received, previous=None if first else current)
        self.execute(
            "UPDATE news SET title=?, summary=?, content=?, published_at=?, url=? WHERE id=?",
            tuple(updated[key] for key in ("title", "summary", "content", "published_at", "url", "id")),
        )
        if first and first_title:
            updated["status"] = "new"
            first_title(updated)
            updated["cluster_id"] = updated.get("cluster_id") or current["id"]
            self.execute(
                "UPDATE news SET cluster_id=?, pending_since=?, triage_failed_at=NULL WHERE id=?",
                (updated["cluster_id"], received, current["id"]),
            )
            self.save_triage(current["id"], updated)
            return updated
        if (
            current["source"] in ("moomoo", "alpaca")
            and not explicit
            and not revised
            and current["title"] == item["title"]
            and current["published_at"] == item["published_at"]
            and (
                " ".join(body.split()) == current["content"]
                or (len(current["content"]) == 6000 and " ".join(body.split()).startswith(current["content"]))
            )
        ):
            # The former local 6,000-character cut was lifted. Preserve both versions without
            # presenting a historic article as breaking news or reopening a settled decision.
            return
        if current["source"] != "sec":
            # It is told anew, as a story of its own. Where a story had its number, the others keep that
            # story under the number of the next, so that no earlier decision covers the revision or the
            # other way round.
            self.execute(
                "UPDATE news SET cluster_id=(SELECT min(id) FROM news WHERE cluster_id=? AND id!=?) "
                "WHERE cluster_id=? AND id!=?",
                (current["id"],) * 4,
            )
            self.execute(
                "UPDATE news SET status='new', summary_zh='', importance=NULL, sentiment=NULL, "
                "event_type='', flags='[]', plan_note='', cluster_id=id, "
                "pending_since=?, triage_failed_at=NULL WHERE id=?",
                (received, current["id"]),
            )
            self.execute("DELETE FROM story_links WHERE news_id=?", (current["id"],))
            self.execute("DELETE FROM page_answers WHERE news_id=?", (current["id"],))
            # Existing articles stay out of the new-arrivals list. Signal the triage loop
            # separately so a revision need not wait for the next headline or idle poll.
            if self.on_triage_reopened:
                self.on_triage_reopened()
        return None

    def versions_current(self, versions: dict) -> bool:
        """Match a snapshot again after awaited model calls."""
        return not versions or not self.scalar(
            "SELECT 1 FROM json_each(?) v WHERE v.value IS NOT "
            "(SELECT MAX(id) FROM news_versions WHERE news_id = v.key) LIMIT 1",
            (json.dumps(versions),),
        )

    def pending_versions(self, versions: dict, symbols: dict | None = None) -> bool:
        """A new tag, revision, removal or independent decision supersedes an in-flight triage."""
        return not self.scalar(
            "SELECT 1 FROM json_each(?) v LEFT JOIN news n ON n.id=v.key "
            "WHERE n.status IS NOT 'new' OR v.value IS NOT "
            "(SELECT MAX(id) FROM news_versions WHERE news_id=n.id) "
            "OR (? AND json(n.symbols) IS NOT json_extract(?, '$.' || v.key)) LIMIT 1",
            (json.dumps(versions), symbols is not None, json.dumps(symbols)),
        )

    def company_facts(
        self, symbol: str, *, as_of: str | datetime | None = None, limit: int = 50
    ) -> list[dict]:
        """Most recently observed claims and changes with their antecedents, including archived news."""
        cutoff = iso(parse_iso(as_of) if isinstance(as_of, str) else as_of or utcnow())
        return self._facts(symbol, cutoff, max(0, limit))

    def news_facts(
        self, symbol: str, news_ids: list[int], *, revisions: bool = False, monitored: bool = True
    ) -> list[dict]:
        """Look through the complete company archive even when the triggering article is old.
        ``monitored``: whether what only a monitor brought in is part of that history."""
        if not news_ids:
            return []
        return self._facts(symbol, iso(utcnow()), -1, news_ids, revisions, monitored)

    def _facts(self, symbol, cutoff, limit, news_ids=None, revisions=True, monitored=True):
        restrict = " AND s.news_id IN (SELECT value FROM json_each(?))" if news_ids else ""
        latest = (
            ""
            if revisions
            else " AND v.id = (SELECT MAX(id) FROM news_versions WHERE news_id=s.news_id "
            " AND received_at<=? AND published_at<=?)"
        )
        with self._lock:
            selected = self.query(
                "SELECT v.id FROM news_symbols s JOIN news_versions v ON v.news_id=s.news_id "
                "WHERE s.symbol=? AND v.received_at<=? AND v.published_at<=?"
                + restrict
                + latest
                + " ORDER BY v.received_at DESC, v.id DESC LIMIT ?",
                (
                    symbol,
                    cutoff,
                    cutoff,
                    *([json.dumps(news_ids)] if news_ids else []),
                    *([] if revisions else [cutoff, cutoff]),
                    limit,
                ),
            )
            versions = {v["id"] for v in selected}
            if not versions:
                return []
            rows = self.query(
                "WITH chosen AS (SELECT value AS id FROM json_each(?)), related AS ("
                " SELECT news_id FROM news_versions JOIN chosen USING(id)"
                " UNION SELECT news_id FROM news_versions v JOIN fact_claims c ON c.version_id=v.id"
                " JOIN news_symbols s USING(news_id) WHERE s.symbol=? AND c.topic!='' AND c.topic IN "
                " (SELECT topic FROM fact_claims JOIN chosen ON version_id=chosen.id WHERE topic!=''))"
                " SELECT v.id AS version_id,v.news_id,s.symbol,n.uid,n.source,n.publisher,"
                " v.origin,v.url,v.title,"
                " v.revision,v.sec_item,v.published_at,v.received_at,v.legacy,v.digest,v.body_hash,"
                " json_array_length(n.symbols)>1 AS multi_company,c.topic,c.person,c.role,c.stage,c.claim,"
                " c.occurred_on,c.uncertain,c.recall,c.denied"
                " FROM related r JOIN news_versions v USING(news_id)"
                " JOIN fact_claims c ON c.version_id=v.id JOIN news n ON n.id=v.news_id"
                " JOIN news_symbols s ON s.news_id=n.id WHERE s.symbol=?"
                " AND v.received_at<=? AND v.published_at<=?"
                " ORDER BY v.received_at,v.id,c.rowid",
                (json.dumps(sorted(versions)), symbol, symbol, cutoff, cutoff),
            )
            refs = self.query(
                "SELECT a.id, a.created_at, j.value AS news_id, "
                "json_extract(a.context, '$.news_versions.' || j.value) AS version_id"
                " FROM advisories a, json_each(a.news_ids) j WHERE a.symbol=? AND a.created_at<=?",
                (symbol, cutoff),
            )
        if not monitored:
            rows = [row for row in rows if row["source"] not in MONITORED]
        uses: dict[int, list[int]] = {}
        latest_by_id: dict[int, int] = {}
        for row in rows:
            latest_by_id[row["news_id"]] = row["version_id"]
        for row in rows:
            row["superseded"] = latest_by_id[row["news_id"]] != row["version_id"]
        for ref in refs:
            # Old advisories name the article, with no immutable version receipt.
            version = ref["version_id"]
            if not version:
                version = next(
                    (
                        r["version_id"]
                        for r in reversed(rows)
                        if r["news_id"] == ref["news_id"] and r["received_at"] <= ref["created_at"]
                    ),
                    None,
                )
            if version:
                uses.setdefault(version, []).append(ref["id"])
        facts = fact_history.describe(rows, versions, uses)
        return facts[:limit] if limit >= 0 else facts

    def add_news(self, item: dict[str, Any]) -> int | None:
        """Store a normalized article and its symbols. Return the id only on first insertion. The number of an
        article that was deleted is not given to another: a question or an analysis under way may still
        know the first by it."""
        with self.transaction():
            received = iso(utcnow())
            spent = self._last_news_id
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO news (id, uid, source, publisher, tier, title, summary, content, url, "
                "published_at, fetched_at, symbols, cluster_id, status, importance, sentiment, event_type, "
                "summary_zh, flags, pending_since) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    max(spent, self.scalar("SELECT max(id) FROM news") or 0) + 1 if spent else None,
                    item["uid"],
                    item["source"],
                    item.get("publisher", ""),
                    item.get("tier", 4),
                    item["title"],
                    item.get("summary", ""),
                    item.get("content", ""),
                    item.get("url", ""),
                    item["published_at"],
                    received,
                    json.dumps(item["symbols"]),
                    item.get("cluster_id"),
                    item.get("status", "new"),
                    item.get("importance"),
                    item.get("sentiment"),
                    item.get("event_type", ""),
                    item.get("summary_zh", ""),
                    json.dumps(item.get("flags", []), ensure_ascii=False),
                    received,
                ),
            )
            self._news_attachments(item)
            if cursor.rowcount == 0:
                self._link_news_symbols(item["uid"], item["symbols"])
                self._refresh_news(item)
                return None
            news_id = int(cursor.lastrowid)
            if item["source"] == "sec":
                self.notice_seen(
                    "sec",
                    item["uid"].removeprefix("sec:"),
                    item.get("accepted_at", item["published_at"]),
                    received,
                    symbols=item["symbols"],
                )
            self._record_version(item | {"id": news_id}, received)
            self._conn.executemany(
                "INSERT OR IGNORE INTO news_symbols (symbol, news_id) VALUES (?, ?)",
                [(symbol, news_id) for symbol in item["symbols"]],
            )
            if item.get("cluster_id") is None:
                self._conn.execute("UPDATE news SET cluster_id = id WHERE id = ?", (news_id,))
        return news_id

    def expand_disclosure(self, item: dict) -> bool:
        """Repair a legacy local cut only. Any actual revision still goes through normal triage."""
        if item.get("source") not in {"moomoo", "alpaca"} or len(item.get("content") or "") <= 6000:
            return False
        with self.transaction():
            current = self.one("SELECT * FROM news WHERE uid=?", (item["uid"],))
            if (
                not current
                or any(current[k] != item.get(k) for k in ("source", "title", "publisher", "published_at"))
                or len(current["content"] or "") != 6000
                or not " ".join(item["content"].split()).startswith(current["content"])
                or fact_history.revision_kind(current["title"]) != "updated"
            ):
                return False
            self._news_attachments(item)
            self._refresh_news({**current, "content": item["content"]})
            return True

    def disclosure_news(self, symbol: str, since: str, through: str) -> list[dict]:
        """Reports independent of headline rank and triage. No RTPR links or content here."""
        rows = self.query(
            "SELECT n.id,n.uid,n.published_at,n.source,n.publisher,n.title,n.content,a.files,"
            "(SELECT max(v.id) FROM news_versions v WHERE v.news_id=n.id) AS version "
            "FROM news_symbols s JOIN news n ON n.id=s.news_id "
            "LEFT JOIN news_attachments a ON a.news_id=n.id "
            "WHERE s.symbol=? AND n.published_at BETWEEN ? AND ? AND "
            "(n.source='sec' OR (n.source IN ('moomoo','alpaca') AND "
            "(length(n.content)>500 OR a.files IS NOT NULL))) "
            "ORDER BY CASE WHEN n.source='sec' OR a.files IS NOT NULL "
            "OR length(n.content)>=6000 THEN 0 ELSE 1 END,"
            "n.published_at DESC,n.id DESC LIMIT 80",
            (symbol, since, through),
        )
        return [{**r, "files": json.loads(r["files"] or "[]")} for r in rows]

    def known_news_symbols(self, uids: list[str]) -> dict[str, set[str]]:
        """Look up existing articles and the symbols still indexed for each one."""
        if not uids:
            return {}
        marks = ",".join("?" * len(uids))
        rows = self.query(
            "SELECT n.uid, s.symbol FROM news n LEFT JOIN json_each(n.symbols) AS tag ON 1 = 1 "
            "LEFT JOIN news_symbols s ON s.symbol = tag.value AND s.news_id = n.id "
            f"WHERE n.uid IN ({marks})",
            uids,
        )
        known: dict[str, set[str]] = {}
        for row in rows:
            linked = known.setdefault(row["uid"], set())
            if row["symbol"] is not None:
                linked.add(row["symbol"])
        return known

    def link_news_symbols(self, uid: str, symbols: list[str]) -> None:
        with self.transaction():
            self._link_news_symbols(uid, symbols)

    def _link_news_symbols(self, uid: str, symbols: list[str]) -> None:
        row = self.one("SELECT id, symbols, status, flags, source FROM news WHERE uid = ?", (uid,))
        if row is None:
            return
        self._conn.executemany(
            "INSERT OR IGNORE INTO news_symbols (symbol, news_id) VALUES (?, ?)",
            [(symbol, row["id"]) for symbol in symbols],
        )
        merged = list(dict.fromkeys([*row["symbols"], *symbols]))
        if merged != row["symbols"]:
            if row["source"] == "rtpr":
                stamp = iso(utcnow())
                self._conn.executemany(
                    "INSERT OR IGNORE INTO rtpr_symbol_receipts(version_id,symbol,received_at) "
                    "SELECT id,?,? FROM news_versions WHERE news_id=? AND legacy=0 AND title!='' "
                    "ORDER BY id DESC LIMIT 1",
                    [(symbol, stamp, row["id"]) for symbol in merged if symbol not in row["symbols"]],
                )
            self.execute("UPDATE news SET symbols = ? WHERE id = ?", (json.dumps(merged), row["id"]))
            if row["status"] == "new" and self.on_triage_reopened:
                self.on_triage_reopened()  # an in-flight judgment has the earlier tags
            self._reopen_jev_noise(row)

    def _reopen_jev_noise(self, row: dict[str, Any]) -> None:
        """A new stock tag or article body was never put to Jev. Called inside the writer's transaction."""
        if row["status"] == "noise" and JEV_UNRELATED in row["flags"]:
            flags = [flag for flag in row["flags"] if flag != JEV_UNRELATED]
            self.execute(
                "UPDATE news SET status='new', flags=?, pending_since=?, triage_failed_at=NULL WHERE id=?",
                (json.dumps(flags), iso(utcnow()), row["id"]),
            )
            if self.on_triage_reopened:
                self.on_triage_reopened()

    def cluster_candidates(self, symbol: str, since: str) -> list[dict[str, Any]]:
        """What a new article may be another telling of. Nothing a monitor brought in is among it."""
        return self.query(
            "SELECT n.id, n.title, n.publisher, n.cluster_id, n.published_at FROM news n "
            "JOIN news_symbols s ON s.news_id = n.id WHERE s.symbol = ? AND n.published_at >= ? "
            f"AND n.source NOT IN {MONITORED}",
            (symbol, since),
        )

    def earlier_headline(self, row: dict, before: str) -> dict | None:
        """Only supply prior evidence. A recurring headline does not prove a repeated event. Nothing a
        monitor brought in is handed on with other news."""
        return self.one(
            "SELECT n.published_at, substr(n.summary,1,400) AS summary, substr(n.content,1,400) AS excerpt "
            "FROM news n INDEXED BY news_by_title JOIN news_symbols s ON s.news_id=n.id "
            "WHERE n.title=? COLLATE NOCASE AND n.published_at<? AND s.symbol=? "
            f"AND n.source NOT IN {MONITORED} "
            "AND (n.summary!='' OR n.content!='') ORDER BY n.published_at DESC LIMIT 1",
            (row["title"], before, row["symbols"][0]),
        )

    def note_triage_gap(self, versions: dict, reason: str, retry_at: str) -> None:
        """One delayed retry per version, even across restarts or changes of representative."""
        with self.transaction():
            if self.pending_versions(versions):
                self._conn.executemany(
                    "INSERT INTO triage_gaps VALUES (?,?,?,?) ON CONFLICT(news_id) DO UPDATE "
                    "SET reason=excluded.reason, retry_at=NULL",
                    [(key, version, reason, retry_at) for key, version in versions.items()],
                )

    def next_gap_retry(self) -> str | None:
        return self.scalar(
            "SELECT MIN(g.retry_at) FROM triage_gaps g JOIN news n ON n.id=g.news_id "
            "WHERE n.status='new' AND g.retry_at>?",
            (iso(utcnow()),),
        )

    def triage_gaps(self) -> list[dict]:
        """Keep a bounded review list independent of the news page's search and date filters."""
        return self.query(
            "SELECT n.id, n.title, n.symbols, g.version_id, g.reason, g.retry_at "
            "FROM triage_gaps g JOIN news n ON n.id=g.news_id WHERE n.status='new' "
            "ORDER BY g.retry_at, n.published_at DESC, n.id DESC LIMIT 10"
        )

    def retry_gap(self, news_id: int, version: int) -> bool:
        with self.transaction():
            if not self.pending_versions({news_id: version}):
                return False
            changed = self.execute(
                "DELETE FROM triage_gaps WHERE news_id=? AND version_id=? AND retry_at IS NULL",
                (news_id, version),
            )
            if changed.rowcount and self.on_triage_reopened:
                self.on_triage_reopened()
            return bool(changed.rowcount)

    def triage_backlog(self) -> dict:
        """Count stories across the entire queue, including articles reopened long after publication."""
        return (
            self.one(
                "SELECT COUNT(*) AS articles, COUNT(DISTINCT COALESCE(cluster_id,id)) AS stories, "
                "MIN(pending_since) AS oldest, COUNT(DISTINCT CASE WHEN triage_failed_at IS NOT NULL "
                "THEN COALESCE(cluster_id,id) END) AS failed, "
                "MIN(CASE WHEN triage_failed_at IS NOT NULL THEN COALESCE(pending_since,triage_failed_at) "
                "END) "
                "AS waiting_since FROM news WHERE status='new'"
            )
            or {}
        )

    def mark_triage_failure(self, versions: dict, symbols: dict, now: str) -> bool:
        if not self.pending_versions(versions, symbols):
            return False
        self.execute(
            "UPDATE news SET triage_failed_at=COALESCE(triage_failed_at,?) "
            "WHERE id IN (SELECT CAST(key AS INTEGER) FROM json_each(?))",
            (now, json.dumps(versions)),
        )
        return True

    def record_triage_batch(
        self, started: str, finished: str, stories: int, saved: int, error: str | None
    ) -> None:
        self.execute(
            "INSERT INTO triage_batches (started_at,finished_at,stories,saved,error) VALUES (?,?,?,?,?)",
            (started, finished, stories, saved, error),
        )

    def pending_triage(self, limit: int, *, before: tuple[str, int] | None = None) -> list[dict[str, Any]]:
        earlier = " AND (published_at, id) < (?, ?)" if before else ""
        return self.query(
            "SELECT id, source, publisher, tier, title, summary, published_at, symbols, cluster_id, "
            "content != '' AS has_content, substr(content,1,1600) AS content, "
            "(SELECT MAX(id) FROM news_versions WHERE news_id=news.id) AS version_id, "
            "g.reason AS triage_gap FROM news LEFT JOIN triage_gaps g ON g.news_id=news.id "
            f"WHERE status = 'new'{earlier} AND (g.news_id IS NULL OR g.retry_at<=?) "
            "ORDER BY published_at DESC, id DESC LIMIT ?",
            (*(before or ()), iso(utcnow()), limit),
        )

    def triage_story_members(
        self, story_ids: list[int], lead_ids: list[int], content_limit: int
    ) -> list[dict[str, Any]]:
        """Read complete story membership; only representatives need an article body excerpt."""
        if not story_ids:
            return []
        stories = ",".join("?" * len(story_ids))
        leads = ",".join("?" * len(lead_ids))
        return self.query(
            "SELECT id, source, publisher, tier, title, summary, published_at, symbols, cluster_id, status, "
            "(SELECT MAX(id) FROM news_versions WHERE news_id=news.id) AS version_id, "
            "EXISTS(SELECT 1 FROM triage_gaps WHERE news_id=news.id) AS triage_gap, "
            f"content != '' AS has_content, CASE WHEN id IN ({leads}) "
            "THEN substr(content, 1, ?) ELSE '' END AS content "
            f"FROM news WHERE cluster_id IN ({stories}) OR (cluster_id IS NULL AND id IN ({stories})) "
            "ORDER BY published_at DESC, id DESC",
            (*lead_ids, content_limit, *story_ids, *story_ids),
        )

    def save_triage(self, news_id: int, verdict: dict[str, Any]) -> None:
        self.execute(
            "UPDATE news SET status = ?, importance = ?, sentiment = ?, event_type = ?, summary_zh = ?, "
            "flags = ? WHERE id = ?",
            (
                verdict["status"],
                verdict["importance"],
                verdict["sentiment"],
                verdict["event_type"],
                verdict["summary_zh"],
                json.dumps(verdict.get("flags", []), ensure_ascii=False),
                news_id,
            ),
        )
        self.execute("DELETE FROM triage_gaps WHERE news_id=?", (news_id,))

    def set_news_status(self, news_ids: list[int], status: str) -> None:
        if news_ids:
            marks = ",".join("?" * len(news_ids))
            self.execute(f"UPDATE news SET status = ? WHERE id IN ({marks})", (status, *news_ids))

    def weigh_news(self, news_ids: list[int], note: str) -> None:
        """Mark stories as weighed against the plan and found not to bear on it, with the reason why. One the
        newsroom has yet to judge, or to judge anew, is left to it, and one that an analysis read stays that:
        what an article came to for each of its stocks is kept with its answers (``answers``)."""
        if news_ids:
            marks = ",".join("?" * len(news_ids))
            self.execute(
                "UPDATE news SET status = 'weighed', plan_note = ? "
                f"WHERE id IN ({marks}) AND status NOT IN ('new', 'analyzed')",
                (note[:900], *news_ids),
            )

    def set_news_content(self, news_id: int, content: str) -> None:
        with self.transaction():
            if content.strip() and (row := self.news(news_id)):
                self._refresh_news(row | {"content": content})

    def news(self, news_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM news WHERE id = ?", (news_id,))

    def news_of(self, uid: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM news WHERE uid = ?", (uid,))

    def as_read(self, article: dict[str, Any]) -> bool:
        """Whether an article still says on file what it did when it was read from there."""
        now, said = self.news(article["id"]), ("title", "summary", "content", "summary_zh")
        return bool(now) and all(now[part] == article[part] for part in said)

    def news_by_ids(self, news_ids: list[int]) -> list[dict[str, Any]]:
        if not news_ids:
            return []
        marks = ",".join("?" * len(news_ids))
        return self.query(f"SELECT * FROM news WHERE id IN ({marks}) ORDER BY published_at DESC", news_ids)

    def told_before(self, symbol: str, article: dict[str, Any], since: str) -> list[dict[str, Any]]:
        """Other articles on this stock under the very headline of this one: of the same time or the same
        story, or found by a monitor ``since``. Whether they say as much is for the caller to see."""
        return self.query(
            "SELECT n.* FROM news n JOIN news_symbols s ON s.news_id = n.id AND s.symbol = ? "
            f"WHERE n.title = ? AND n.id != ? AND (n.published_at = ? OR n.cluster_id = ? "
            f"OR (n.source IN {MONITORED} AND n.published_at >= ?)) ORDER BY n.id",
            (
                symbol,
                article["title"],
                article["id"],
                article["published_at"],
                article["cluster_id"] or article["id"],
                since,
            ),
        )

    def story_lead(self, cluster_id: int) -> dict[str, Any] | None:
        """The most credible, most detailed telling of a story."""
        return self.one(
            "SELECT * FROM news WHERE COALESCE(cluster_id, id) = ? ORDER BY tier, length(content) DESC, "
            "length(summary) DESC, published_at, id LIMIT 1",
            (cluster_id,),
        )

    def handled_stories(
        self, symbol: str, since: str, until: str, plan_at: str, limit: int
    ) -> list[dict[str, Any]]:
        """One representative per recently handled root story for this stock, of those the feeds brought."""
        return self.query(
            "WITH handled AS ("
            " SELECT n.id, n.cluster_id, n.title, n.publisher, n.published_at,"
            " CASE a.result WHEN 'none' THEN 'weighed' ELSE 'analyzed' END AS status,"
            " CASE a.result WHEN 'none' THEN a.note ELSE '' END AS plan_note,"
            " n.summary_zh, substr(n.summary, 1, 300) AS summary,"
            " ROW_NUMBER() OVER (PARTITION BY n.cluster_id ORDER BY n.tier,"
            " length(n.content) DESC, length(n.summary) DESC, n.published_at, n.id) AS story_rank"
            " FROM page_answers a JOIN news n ON n.id = a.news_id"
            f" WHERE a.symbol = ? AND n.published_at BETWEEN ? AND ? AND n.source NOT IN {MONITORED}"
            f" AND ({READ} OR (a.result = 'none' AND n.published_at >= ?))"
            " AND NOT EXISTS (SELECT 1 FROM news member JOIN story_links l ON l.news_id = member.id"
            " WHERE member.cluster_id = n.cluster_id AND l.symbol = a.symbol"
            " AND l.relation = 'restatement' AND l.applied = 1)"
            ") SELECT id, cluster_id, title, publisher, published_at, status, plan_note, "
            "summary_zh, summary FROM handled WHERE story_rank = 1"
            " ORDER BY published_at DESC, id DESC LIMIT ?",
            (symbol, since, until, plan_at, limit),
        )

    def answered_for(self, cluster_id: int) -> set[str]:
        """The stocks this story is closed for: it left their plan alone, or an analysis on file read it."""
        rows = self.query(
            "SELECT DISTINCT a.symbol FROM news n JOIN page_answers a ON a.news_id = n.id"
            f" WHERE COALESCE(n.cluster_id, n.id) = ? AND (a.result = 'none' OR {READ})",
            (cluster_id,),
        )
        return {row["symbol"] for row in rows}

    def answers(self, news_ids: list[int], symbol: str = "") -> dict[int, list[dict[str, str]]]:
        """What the story of each of these articles came to for each stock the article is about, or for the
        one that is named (``STATES``), with the reason where there is one. Of several answers, as where it
        was found for two events, the one that goes furthest."""
        rows = self.query(
            "WITH told AS MATERIALIZED (SELECT n.id AS news_id, m.id AS member FROM news n JOIN news m "
            "ON m.id = n.id OR m.cluster_id = n.cluster_id WHERE n.id IN (SELECT value FROM json_each(?))), "
            "said AS (SELECT news_id, symbol, result, note, owed, settled_at FROM page_answers "
            "WHERE news_id IN (SELECT member FROM told) UNION ALL "
            "SELECT o.news_id, m.symbol, o.result, o.note, o.owed, o.settled_at FROM event_observations o "
            "JOIN event_monitors m ON m.id = o.monitor_id "
            "WHERE o.state = 'lead' AND o.news_id IN (SELECT member FROM told)) "
            "SELECT told.news_id, s.symbol, said.note, "
            f"CASE WHEN {READ} THEN 4 WHEN result IN ('rethink','outcome') THEN 3 "
            "WHEN result = 'none' THEN 2 WHEN result = 'checking' THEN 1 ELSE 0 END AS state "
            "FROM told JOIN said ON said.news_id = told.member "
            "JOIN news_symbols s ON s.news_id = told.news_id AND s.symbol = said.symbol "
            "WHERE ? IN ('', s.symbol) ORDER BY state, said.settled_at",
            (json.dumps(news_ids), symbol),
        )
        found: dict[int, dict[str, dict[str, str]]] = {}
        for row in rows:  # the last of them stays
            answer = {"symbol": row["symbol"], "state": STATES[row["state"]], "note": row["note"]}
            found.setdefault(row["news_id"], {})[row["symbol"]] = answer
        return {news_id: [said[name] for name in sorted(said)] for news_id, said in found.items()}

    def restated_story_symbols(self, cluster_id: int) -> set[str]:
        return {
            row["symbol"]
            for row in self.query(
                "SELECT DISTINCT l.symbol FROM news n JOIN story_links l ON l.news_id = n.id"
                " WHERE n.cluster_id = ? AND l.relation = 'restatement' AND l.applied = 1",
                (cluster_id,),
            )
        }

    def story_root(self, news_id: int, symbol: str) -> int | None:
        """Follow only applied retellings; a development brings its own evidence and is a root."""
        seen = set()
        while news_id not in seen:
            seen.add(news_id)
            row = self.one(
                "SELECT l.earlier_id FROM news article JOIN news member"
                " ON member.cluster_id = article.cluster_id"
                " JOIN story_links l ON l.news_id = member.id WHERE article.id = ? AND l.symbol = ?"
                " AND l.relation = 'restatement' AND l.applied = 1"
                " ORDER BY l.at DESC, l.news_id DESC LIMIT 1",
                (news_id, symbol),
            )
            if row is None:
                return news_id
            news_id = row["earlier_id"]
        return None

    def save_story_link(
        self, news_id: int, symbol: str, earlier_id: int, relation: str, applied: bool
    ) -> None:
        self.execute(
            "INSERT INTO story_links (news_id, symbol, earlier_id, relation, applied, at)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (news_id, symbol) DO UPDATE SET"
            " earlier_id = excluded.earlier_id, relation = excluded.relation,"
            " applied = excluded.applied, at = excluded.at"
            " WHERE story_links.applied = 0 OR excluded.applied = 1",
            (news_id, symbol, earlier_id, relation, int(applied), iso(utcnow())),
        )

    def weigh_restatements(self, cluster_id: int, note: str) -> None:
        """A shared article stays open until every watched stock has its own applied retelling."""
        self.execute(
            "WITH restated AS (SELECT l.symbol FROM news n JOIN story_links l ON l.news_id = n.id"
            " WHERE n.cluster_id = ? AND l.relation = 'restatement' AND l.applied = 1)"
            " UPDATE news AS n SET status = 'weighed', plan_note = ? WHERE n.cluster_id = ?"
            " AND n.status != 'analyzed' AND EXISTS (SELECT 1 FROM news_symbols s"
            " JOIN watchlist w ON s.symbol = w.symbol WHERE s.news_id = n.id)"
            " AND NOT EXISTS (SELECT 1 FROM news_symbols s JOIN watchlist w ON s.symbol = w.symbol"
            " WHERE s.news_id = n.id AND s.symbol NOT IN (SELECT symbol FROM restated))",
            (cluster_id, note[:900], cluster_id),
        )

    def cluster(self, cluster_id: int) -> list[dict[str, Any]]:
        return self.query(
            f"SELECT {NEWS_LIST_COLUMNS},v.origin,v.body_hash FROM news n LEFT JOIN news_versions v "
            "ON v.id=(SELECT MAX(id) FROM news_versions WHERE news_id=n.id) "
            "WHERE n.cluster_id = ? ORDER BY n.published_at",
            (cluster_id,),
        )

    @staticmethod
    def _news_matching(
        *,
        symbol: str = "",
        text: str = "",
        publisher: str = "",
        source: str = "",
        min_importance: int = 0,
        sentiment: str = "",
        since: str = "",
        until: str = "",
        include_noise: bool = False,
        monitored: bool = True,
    ) -> tuple[str, list[Any]]:
        """``FROM news n ... WHERE ...`` for the articles a filter asks for, and its parameters.

        ``text`` is looked for in the title, either summary and the publisher's name; ``publisher``
        in the publisher's name alone; ``source`` is the feed an article came through; ``monitored``
        says whether what only a monitor brought in is among them.
        """
        clauses, params = ["1 = 1"], []
        join = ""
        if symbol:
            join = "JOIN news_symbols s ON s.news_id = n.id AND s.symbol = ?"
            params.append(symbol)
        if text:
            clauses.append(
                "(n.title LIKE ? OR n.summary LIKE ? OR n.summary_zh LIKE ? OR n.publisher LIKE ?)"
            )
            params += [f"%{text}%"] * 4
        if publisher:
            clauses.append("n.publisher LIKE ?")
            params.append(f"%{publisher}%")
        if source:
            clauses.append("n.source = ?")
            params.append(source)
        if min_importance > 0:
            clauses.append("n.importance >= ?")
            params.append(min_importance)
        if sentiment == "positive":
            clauses.append("n.sentiment >= 20")
        elif sentiment == "negative":
            clauses.append("n.sentiment <= -20")
        if since:
            clauses.append("n.published_at >= ?")
            params.append(since)
        if until:
            clauses.append("n.published_at <= ?")
            params.append(until)
        if not include_noise:
            clauses.append("n.status != 'noise'")
        if not monitored:
            clauses.append(f"n.source NOT IN {MONITORED}")
        return f"FROM news n {join} WHERE {' AND '.join(clauses)}", params

    def checkpoint_news(self, symbol: str, since: str, until: str) -> list[dict]:
        """Bounded, versioned evidence for a timed question. Never pass links or wire bodies."""
        matching, params = self._news_matching(symbol=symbol, min_importance=40, since=since, until=until)
        return self.query(
            "SELECT n.id, n.published_at, n.publisher, n.title, n.summary_zh, n.source,"
            "CASE WHEN n.source IN ('alpaca','moomoo','sec') THEN substr(n.content,1,1800) END AS excerpt,"
            "(SELECT max(v.id) FROM news_versions v WHERE v.news_id=n.id) AS version "
            f"{matching} ORDER BY n.published_at DESC, n.id DESC LIMIT 10",
            params,
        )

    def search_news(
        self, *, collapse: bool = False, limit: int = 50, offset: int = 0, **asked: Any
    ) -> list[dict[str, Any]]:
        """Filtered news (``_news_matching`` says by what), newest first. ``collapse`` keeps the
        most credible telling of each story and reports how many others covered it in ``coverage``.
        Of one stock's news, ``status`` and ``plan_note`` say what became of it for that stock."""
        matching, params = self._news_matching(**asked)
        order = "ORDER BY n.published_at DESC, n.id DESC"
        if not collapse:
            rows = self.query(
                f"SELECT {NEWS_LIST_COLUMNS} {matching} {order} LIMIT ? OFFSET ?",
                (*params, limit, offset),
            )
            return self._as_for(asked.get("symbol", ""), rows)

        # Preserve tie order from the time index (dated queries) and insertion order otherwise.
        dated = (asked.get("since") or asked.get("until")) and not asked.get("symbol")
        rank = "m.tier, m.published_at, m.id " + ("DESC" if dated else "ASC")
        timeline = f"SELECT n.id, COALESCE(n.cluster_id, n.id) {matching} {order}"
        winners = (
            "SELECT id, coverage FROM (SELECT m.id, COUNT(*) OVER story - 1 AS coverage, "
            f"ROW_NUMBER() OVER (story ORDER BY {rank}) AS story_rank "
            "FROM news m WHERE COALESCE(m.cluster_id, m.id) IN (SELECT value FROM json_each(?)) "
            f"AND EXISTS (SELECT 1 {matching} AND n.id = m.id) "
            "WINDOW story AS (PARTITION BY COALESCE(m.cluster_id, m.id))) WHERE story_rank = 1"
        )

        def leads() -> Iterator[tuple[int, int]]:
            # A more credible copy may be far older. Rank each story once, including matching
            # copies outside this batch, then emit its lead at its own place on the timeline.
            seen, waiting = set(), {}
            cursor = self._conn.execute(timeline, params)
            while batch := cursor.fetchmany(100):
                if stories := {story for _, story in batch} - seen:
                    seen.update(stories)
                    waiting.update(self._conn.execute(winners, (json.dumps(sorted(stories)), *params)))
                for news_id, _ in batch:
                    if news_id in waiting:
                        yield news_id, waiting.pop(news_id)

        with self._lock:
            remaining = islice(leads(), max(0, offset), None)
            page = dict(islice(remaining, limit if limit >= 0 else None))
            rows = self.query(
                f"SELECT {NEWS_LIST_COLUMNS}, p.value AS coverage, 1 AS story_rank "
                f"FROM json_each(?) p JOIN news n ON n.id = p.key {order}",
                (json.dumps(page),),
            )
        return self._as_for(asked.get("symbol", ""), rows)

    def _as_for(self, symbol: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Articles as one of their stocks has them. One that is about no other says so itself."""
        shared = [row for row in rows if len(row["symbols"]) > 1 and row["status"] in ("weighed", "analyzed")]
        if symbol and shared:
            answers = self.answers([row["id"] for row in shared], symbol)
            for row in shared:
                (answer,) = answers.get(row["id"]) or [{"state": "", "note": ""}]
                if answer["state"] == "left":
                    if answer["note"]:  # otherwise nothing more is known (``_backfill_answers``)
                        row["status"], row["plan_note"] = "weighed", answer["note"]
                else:
                    row["status"] = "analyzed" if answer["state"] == "read" else "triaged"
                    row["plan_note"] = ""
        return rows

    def news_tally(self, *, limit: int = 40, **asked: Any) -> dict[str, Any]:
        """The articles a filter asks for (``_news_matching``), counted: all of them, and by
        publisher, those with the most first. Each count says how many were rated good news, bad
        news or neither, how many were not rated at all, and how many were material."""
        matching, params = self._news_matching(**asked)
        counted = (  # the same lines the news page draws: 20 either way leans, 60 is material
            "COUNT(*) AS articles, COALESCE(SUM(n.sentiment >= 20), 0) AS positive, "
            "COALESCE(SUM(n.sentiment <= -20), 0) AS negative, "
            "COALESCE(SUM(n.sentiment > -20 AND n.sentiment < 20), 0) AS neutral, "
            "COALESCE(SUM(n.sentiment IS NULL), 0) AS unrated, "
            "COALESCE(SUM(n.importance >= 60), 0) AS material, "
            "MIN(n.published_at) AS first_at, MAX(n.published_at) AS last_at"
        )
        return {
            "all": self.one(f"SELECT {counted} {matching}", params),
            "publishers": self.query(
                f"SELECT n.publisher, {counted} {matching} GROUP BY n.publisher COLLATE NOCASE "
                "ORDER BY articles DESC, n.publisher LIMIT ?",
                (*params, limit),
            ),
        }

    def news_sources(self) -> list[dict[str, Any]]:
        # A handful of feeds, many articles. Seek to each next feed on news_by_source and
        # count its index range instead of grouping the entire library on each first page.
        return self.query(
            "WITH RECURSIVE feeds(source) AS (SELECT MIN(source) FROM news UNION ALL "
            "SELECT (SELECT MIN(source) FROM news WHERE source > f.source) "
            "FROM feeds f WHERE f.source IS NOT NULL) "
            "SELECT source, (SELECT COUNT(*) FROM news WHERE source = f.source) AS count "
            "FROM feeds f WHERE source IS NOT NULL ORDER BY count DESC, source"
        )

    def news_counts(self, since: str) -> dict[str, int]:
        row = (
            self.one(
                "SELECT COUNT(*) AS total, SUM(status = 'new') AS pending, "
                "SUM(importance >= 60 AND status != 'noise') AS material FROM news WHERE published_at >= ?",
                (since,),
            )
            or {}
        )
        return {key: int(row.get(key) or 0) for key in ("total", "pending", "material")}

    def news_marks(self, symbol: str, since: str, limit: int = 400) -> list[dict[str, Any]]:
        """Material stories with their timestamps, for pinning markers on a chart at any interval."""
        return self.query(
            "SELECT n.published_at AS at, n.importance, n.sentiment FROM news n "
            "JOIN news_symbols s ON s.news_id = n.id AND s.symbol = ? "
            "WHERE n.published_at >= ? AND n.status != 'noise' AND n.importance >= 50 "
            "ORDER BY n.published_at DESC LIMIT ?",
            (symbol, since, limit),
        )

    def has_news(self, symbol: str) -> bool:
        return bool(self.scalar("SELECT 1 FROM news_symbols WHERE symbol = ? LIMIT 1", (symbol,)))

    def purge_symbol_news(self, symbol: str) -> None:
        """Drop articles that only concerned a symbol the user stopped watching. After a restart the number of
        one that is gone may be given to another article, so no finding goes on pointing at it."""
        gone = (
            "SELECT id FROM news WHERE id IN (SELECT news_id FROM news_symbols WHERE symbol = ?) "
            "AND json_array_length(symbols) = 1"
        )
        with self.transaction():
            self._last_news_id = max(self._last_news_id, self.scalar("SELECT max(id) FROM news") or 0)
            self.execute(f"UPDATE event_observations SET news_id = NULL WHERE news_id IN ({gone})", (symbol,))
            self.execute(
                "UPDATE event_observations SET owed = 0 WHERE owed > 0 AND monitor_id IN "
                "(SELECT id FROM event_monitors WHERE symbol = ?)",
                (symbol,),
            )
            self.execute("DELETE FROM page_answers WHERE symbol = ?", (symbol,))
            self.execute(f"DELETE FROM news WHERE id IN ({gone})", (symbol,))
            self.execute("DELETE FROM news_symbols WHERE symbol = ?", (symbol,))

    # --- queued analysis timings -------------------------------------------------------

    def queue_timing(
        self,
        job_id: str,
        symbol: str,
        trigger: str,
        mode: str,
        version: str,
        queued_at: str,
        news_ids: list[int],
    ) -> None:
        self.execute(
            "INSERT INTO analysis_jobs (id, symbol, trigger, data_mode, version, queued_at, state, news_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'queued', "
            "(SELECT MIN(fetched_at) FROM news WHERE id IN (SELECT value FROM json_each(?)))) "
            "ON CONFLICT(id) DO UPDATE SET trigger = excluded.trigger, news_at = CASE "
            "WHEN analysis_jobs.news_at IS NULL THEN excluded.news_at "
            "WHEN excluded.news_at < analysis_jobs.news_at THEN excluded.news_at "
            "ELSE analysis_jobs.news_at END",
            (job_id, symbol, trigger, mode, version, queued_at, json.dumps(news_ids)),
        )

    def close_queued_timing(self, job_id: str, state: str, merged_into: str | None = None) -> None:
        with self.transaction():
            self.execute(
                "UPDATE analysis_jobs SET state = ?, merged_into = ? WHERE id = ?",
                (state, merged_into, job_id),
            )
            if merged_into:
                self.execute(
                    "UPDATE analysis_jobs SET news_at = (SELECT MIN(news_at) FROM analysis_jobs "
                    "WHERE id IN (?, ?)) WHERE id = ?",
                    (job_id, merged_into, merged_into),
                )

    def start_attempt_timing(
        self, job_id: str, attempt_id: str, number: int, started_at: str, queue_seconds: float
    ) -> None:
        with self.transaction():
            self.execute("UPDATE analysis_jobs SET state = 'running' WHERE id = ?", (job_id,))
            self.execute(
                "INSERT INTO analysis_attempts (id, job_id, number, state, started_at, queue_seconds) "
                "VALUES (?, ?, ?, 'running', ?, ?)",
                (attempt_id, job_id, number, started_at, queue_seconds),
            )

    def saved_attempt_timing(
        self, attempt_id: str, advisory_id: int, stages: list[dict[str, Any]], model_seconds: float
    ) -> None:
        with self.transaction():
            self.execute(
                "UPDATE analysis_jobs SET advisory_id = ? WHERE id = "
                "(SELECT job_id FROM analysis_attempts WHERE id = ?)",
                (advisory_id, attempt_id),
            )
            self.execute(
                "UPDATE analysis_attempts SET stages = ?, model_seconds = ? WHERE id = ?",
                (
                    json.dumps([s for s in stages if s["state"] != "running"], separators=(",", ":")),
                    model_seconds,
                    attempt_id,
                ),
            )

    def alert_timing(self, attempt_id: str, alert_at: str) -> None:
        self.execute(
            "UPDATE analysis_jobs SET alert_at = ? WHERE id = "
            "(SELECT job_id FROM analysis_attempts WHERE id = ?) AND alert_at IS NULL",
            (alert_at, attempt_id),
        )

    def finish_attempt_timing(
        self,
        job_id: str,
        attempt_id: str,
        state: str,
        job_state: str,
        seconds: float,
        model_seconds: float,
        stages: list[dict[str, Any]],
        advisory_id: int | None,
        alert_at: str | None,
    ) -> None:
        with self.transaction():
            self.execute(
                "UPDATE analysis_attempts SET state = ?, seconds = ?, model_seconds = ?, stages = ? "
                "WHERE id = ?",
                (state, seconds, model_seconds, json.dumps(stages, separators=(",", ":")), attempt_id),
            )
            self.execute(
                "UPDATE analysis_jobs SET state = ?, advisory_id = COALESCE(?, advisory_id), "
                "alert_at = COALESCE(alert_at, ?) WHERE id = ?",
                (job_state, advisory_id, alert_at, job_id),
            )

    def interrupt_analysis_timings(self) -> None:
        """After a process restart its former in-memory queue and running attempts are gone."""
        with self.transaction():
            self.execute("UPDATE analysis_attempts SET state = 'interrupted' WHERE state = 'running'")
            self.execute(
                "UPDATE analysis_jobs SET state = 'interrupted' WHERE state IN ('running','queued','retry')"
            )

    def advisory_timing(self, advisory_id: int) -> dict[str, Any] | None:
        with self._lock:
            job = self.one(
                "SELECT id AS job_id, queued_at, state, version, data_mode, "
                f"{NEWS_TO_ALERT_SECONDS} AS news_to_alert_seconds FROM analysis_jobs "
                "WHERE advisory_id = ? AND state != 'merged' ORDER BY queued_at DESC, id LIMIT 1",
                (advisory_id,),
            )
            if job is None:
                return None
            job["attempts"] = self.query(
                "SELECT id, number, state, started_at, queue_seconds, seconds, model_seconds, stages "
                "FROM analysis_attempts WHERE job_id = ? ORDER BY number",
                (job["job_id"],),
            )
            return job

    def analysis_timing_summary(self, since: str, data_mode: str, trigger: str = "") -> dict[str, Any]:
        """Count the queue, including jobs without an advisory. Each news-to-alert pair counts once."""
        rows = self.query(
            f"""
            SELECT j.state, {NEWS_TO_ALERT_SECONDS} AS delay,
                   COUNT(a.id) AS attempts, SUM(a.model_seconds) AS model_seconds,
                   COUNT(*) FILTER (WHERE a.state IN ('failed','retry','timeout')) AS failures,
                   COUNT(*) FILTER (WHERE a.state = 'succeeded') AS successes
            FROM analysis_jobs j LEFT JOIN analysis_attempts a ON a.job_id = j.id
            WHERE j.queued_at >= ? AND j.state != 'merged' AND j.data_mode = ? AND (? = '' OR j.trigger = ?)
            GROUP BY j.id
            """,
            # The API supplies UTC at whole seconds; job timestamps additionally carry milliseconds.
            (since.removesuffix("Z"), data_mode, trigger, trigger),
        )
        failures = sum(r["failures"] for r in rows)
        outcomes = failures + sum(r["successes"] for r in rows)
        decided_jobs = sum(bool(r["failures"] or r["successes"]) for r in rows)
        delays = [r["delay"] for r in rows if r["delay"] is not None]
        model_seconds = [r["model_seconds"] for r in rows if r["model_seconds"] is not None]
        latency = {"count": len(delays), "p50": None, "p90": None}
        if data_mode == "live" and len(delays) >= TIMING_BASELINE_JOBS:
            deciles = quantiles(delays, n=10, method="inclusive")
            latency.update(p50=round(deciles[4], 3), p90=round(deciles[8], 3))
        failure_rate = None
        if data_mode == "live" and decided_jobs >= TIMING_BASELINE_JOBS:
            failure_rate = failures / outcomes
        return {
            "job_count": len(rows),
            "unfinished_jobs": sum(r["state"] in ("queued", "running", "retry") for r in rows),
            "attempts": sum(r["attempts"] for r in rows),
            "failed_attempts": failures,
            "attempts_with_outcome": outcomes,
            "failure_rate": failure_rate,
            "model_seconds": round(sum(model_seconds), 6) if model_seconds else None,
            "news_to_alert_seconds": latency,
            "data_mode": data_mode,
            "trigger": trigger,
        }

    # --- advisories -------------------------------------------------------------------

    def price_basis(self, symbol: str) -> dict | None:
        """Only the price and position a plan used, without decoding the entire analysis."""
        return self.one(
            "SELECT id, price, split_at, created_at, json_extract(context, '$.data_mode') AS data_mode, "
            "json_extract(context, '$.share_scope') AS scope, "
            "json_extract(context, '$.share_epoch') AS epoch, "
            "json_extract(context, '$.position.shares') AS shares, "
            "json_extract(context, '$.position.cost_basis') AS cost_basis, "
            "COALESCE(json_extract(context, '$.price_day'), substr(created_at, 1, 10)) AS price_day "
            "FROM advisories WHERE symbol = ? ORDER BY id DESC LIMIT 1",
            (symbol,),
        )

    def has_standing_for(self, ident: int, account: str, paper: bool) -> bool:
        return bool(
            self.scalar(
                "SELECT 1 FROM standing_orders WHERE advisory_id=? AND account_id=? AND paper=? "
                "AND status IN ('armed','firing') LIMIT 1",
                (ident, account, int(paper)),
            )
        )

    def split_hold(self, symbol: str) -> str | None:
        return self.scalar(
            "SELECT split_at FROM advisories WHERE symbol = ? ORDER BY id DESC LIMIT 1", (symbol,)
        )

    def last_split(self, symbol: str) -> int | None:
        """A preview taken before a pause stays invalid after a new plan replaces it."""
        return self.scalar(
            "SELECT max(id) FROM advisories WHERE symbol = ? AND split_at IS NOT NULL", (symbol,)
        )

    def pause_for_split(self, symbol: str, advisory_id: int, evidence: str) -> dict | None:
        """Retire only unsent instructions for this plan, with one durable alert.

        Already claimed writes must recheck the plan. Nothing here touches a
        pending, submitted or unresolved order, even if all shares changed.
        """
        stamp = iso(utcnow())
        with self.transaction():
            changed = self.execute(
                "UPDATE advisories SET split_at = ? WHERE id = ? AND split_at IS NULL "
                "AND id = (SELECT max(id) FROM advisories WHERE symbol = ?)",
                (stamp, advisory_id, symbol),
            )
            if not changed.rowcount:
                return None
            reason = wording.say("疑似拆股或合股，旧价位不能沿用。请核实后重新研判并重新授权。")
            # A unique current claim (before open_order) is still unsent.
            # Once a receipt could exist, keep reconciling it by its own id.
            ended = self.execute(
                "UPDATE standing_orders SET status='void', detail=?, settled_at=? "
                "WHERE advisory_id=? AND (status='armed' OR "
                "(status='firing' AND notice='claimed' AND watch_id IS NULL "
                "AND client_order_id IS NOT NULL AND client_order_id!='' "
                "AND NOT EXISTS (SELECT 1 FROM orders o "
                "WHERE o.client_order_id=standing_orders.client_order_id) "
                "AND NOT EXISTS (SELECT 1 FROM standing_orders s WHERE s.id!=standing_orders.id "
                "AND s.client_order_id=standing_orders.client_order_id)))",
                (reason, stamp, advisory_id),
            ).rowcount
            self._end_event_watches("void", reason, "advisory_id = ?", (advisory_id,))
            note = {
                "level": "urgent",
                "symbol": symbol,
                "advisory_id": advisory_id,
                "title": wording.say("{symbol}｜疑似拆股或合股，已暂停旧计划", symbol=symbol),
                "body": evidence
                + " "
                + wording.say(
                    "旧计划不再判断价位，尚未发单的 {count} 条预授权已失效。"
                    "请立即核对持仓、保护措施和券商挂单。"
                    "已提交的订单未撤销，回执仍会跟踪。核实后请重新研判，按新计划另行授权。",
                    count=ended,
                ),
            }
            ident = self.add_alert(note | {"created_at": stamp})
        self._standing_written += ended
        self._plan_written(symbol)
        return note | {"alert_id": ident}

    def add_advisory(
        self, record: dict[str, Any], standing: dict[int, tuple[str, str] | str] | None = None
    ) -> int:
        """Store an advisory, and in the same breath settle the orders confirmed in advance for the
        plan it replaces.

        ``standing`` says of each what becomes of it: the step and the condition it is filed under
        from now on, by the new plan's ids, or the reason it has no place in the new plan. Whatever
        is not named goes out of service with the old plan, so that nothing confirmed for a plan
        can ever outlive it unexamined.
        """
        symbol, now = record["symbol"], iso(utcnow())
        with self.transaction():
            # Changed units invalidate *all* old prices, even a numerical match.
            if self.split_hold(symbol):
                standing = None
            # A watch never goes on from plan to plan: how many this plan ends is kept with it
            # (``context.watches_voided``), so that the reader can be told at once.
            ended = self._conn.execute(
                "SELECT COUNT(*) FROM event_watches WHERE symbol = ? AND status = 'armed'", (symbol,)
            ).fetchone()[0]
            if ended:
                record = record | {"context": record["context"] | {"watches_voided": ended}}
            cursor = self._conn.execute(
                "INSERT INTO advisories (symbol, created_at, trigger, news_ids, stance, conviction, "
                "importance, headline, price, benchmark_price, analysis, context, model, research_memo, "
                "plan_ways) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    symbol,
                    record["created_at"],
                    record["trigger"],
                    json.dumps(record["news_ids"]),
                    record["stance"],
                    record["conviction"],
                    record["importance"],
                    record["headline"],
                    record.get("price"),
                    record.get("benchmark_price"),
                    json.dumps(record["analysis"], ensure_ascii=False),
                    json.dumps(record["context"], ensure_ascii=False),
                    record.get("model", ""),
                    record.get("research_memo", ""),
                    json.dumps(record.get("plan_ways") or {}, ensure_ascii=False),
                ),
            )
            advisory_id = int(cursor.lastrowid)
            self._conn.executemany(
                "INSERT INTO forecast_locks (advisory_id, event_id, symbol, locked_at, data_mode, model, "
                "position, fact, definition, chances) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        advisory_id,
                        lock["event_id"],
                        symbol,
                        now,  # the clock, never the time the record gives itself
                        record["context"].get("data_mode") or "",
                        record.get("model", ""),
                        lock["position"],
                        lock["fact"],
                        lock["definition"],
                        json.dumps(lock["chances"]),
                    )
                    for lock in forecasts.locks(symbol, record["analysis"])
                ],
            )
            for standing_id, place in (standing or {}).items():
                if isinstance(place, str):
                    self._conn.execute(
                        "UPDATE standing_orders SET status = 'void', detail = ?, settled_at = ? "
                        "WHERE id = ? AND symbol = ? AND status = 'armed'",
                        (place[:500], now, standing_id, symbol),
                    )
                else:
                    self._conn.execute(
                        "UPDATE standing_orders SET advisory_id = ?, step_id = ?, branch = ? "
                        "WHERE id = ? AND symbol = ? AND status = 'armed'",
                        (advisory_id, *place, standing_id, symbol),
                    )
            self._conn.execute(
                "UPDATE standing_orders SET status = 'void', detail = ?, settled_at = ? "
                "WHERE symbol = ? AND status = 'armed' AND advisory_id != ?",
                (wording.say(STANDING_REPLACED), now, symbol, advisory_id),
            )
            self._end_event_watches(
                "void",
                wording.say(STANDING_REPLACED),
                "symbol = ? AND advisory_id != ?",
                (symbol, advisory_id),
            )
        self._plan_written(symbol)
        return advisory_id

    def advisory(self, advisory_id: int) -> dict[str, Any] | None:
        return self.one(f"SELECT {ADVISORY_COLUMNS} FROM advisories WHERE id = ?", (advisory_id,))

    def latest_advisory(self, symbol: str) -> dict[str, Any] | None:
        return self.one(
            f"SELECT {ADVISORY_COLUMNS} FROM advisories WHERE symbol = ? ORDER BY id DESC LIMIT 1", (symbol,)
        )

    def advisory_research_memo(self, advisory_id: int) -> str:
        """The original memo, only for an eligible analysis to consider reusing."""
        return self.scalar("SELECT research_memo FROM advisories WHERE id = ?", (advisory_id,)) or ""

    def filing_clock(self, uid: str) -> dict:
        """Dates only. The notice log may know the SEC acceptance before the story reached the queue."""
        document = hashlib.sha256(uid.removeprefix("sec:").encode()).hexdigest()
        return (
            self.one(
                "SELECT published_at AS accepted_at, detected_at FROM notice_timings "
                "WHERE source='sec' AND document=?",
                (document,),
            )
            or {}
        )

    def research_warnings(self, symbol: str, since: str, used: dict | None = None) -> list[dict]:
        """Locally observed developments since the last thesis. These never settle a checkpoint."""
        return self.query(
            "SELECT n.title,n.importance,n.event_type,n.cluster_id,n.source,n.uid,n.url,"
            "n.published_at,v.revision "
            "FROM news_versions v INDEXED BY intraday_news_receipt "
            "JOIN news n ON n.id=v.news_id JOIN news_symbols s ON s.news_id=n.id "
            "WHERE v.received_at>=? AND v.legacy=0 AND s.symbol=? AND n.status!='noise' "
            "AND v.id=(SELECT max(id) FROM news_versions WHERE news_id=n.id) "
            "AND v.id IS NOT json_extract(?, '$.' || n.id) "
            "ORDER BY v.received_at DESC,v.id DESC LIMIT 120",
            (since, symbol, json.dumps(used or {})),
        )

    def next_advisory_at(self, symbol: str, advisory_id: int) -> str | None:
        return self.scalar(
            "SELECT created_at FROM advisories WHERE symbol=? AND id>? ORDER BY id LIMIT 1",
            (symbol, advisory_id),
        )

    def set_plan_multiplier(
        self,
        symbol: str,
        advisory_id: int,
        multiplier: int,
        anchor: float | None,
        settled: Iterable[str],
        lots: int = 0,
        target_shares: int = 0,
    ) -> None:
        """The current plan's size, in multiples, lots or a target number of shares."""
        cursor = self.execute(
            "UPDATE advisories SET plan_multiplier = ?, plan_starting_shares = ?, plan_starting_settled = ?, "
            "plan_lots = ?, plan_target_shares = ? WHERE symbol = ? AND id = ? AND "
            "id = (SELECT MAX(id) FROM advisories WHERE symbol = ?)",
            (
                multiplier,
                anchor,
                json.dumps(sorted(settled)) if anchor is not None else None,
                lots,
                target_shares,
                symbol,
                advisory_id,
                symbol,
            ),
        )
        if cursor.rowcount != 1:
            raise ValueError(wording.say("操作计划已更新，请刷新后重试。"))

    def set_plan_ways(
        self,
        symbol: str,
        advisory_id: int,
        ways: dict[str, Any],
        void: Iterable[tuple[str, str | None, str]] = (),
    ) -> list[dict[str, Any]]:
        """The reader's own choice of how steps of the current plan are carried out, and in the same
        breath the orders confirmed in advance for the way they chose against.

        ``void`` names those: the step they are filed under, the one condition of it that is left
        in service (None: none of them), and the reason they are told. An order that is being sent
        this moment, or whose fate is not known, cannot be taken back: the choice is then not saved
        at all (``ValueError``), so that a step never has an order on its way one way and another
        offered the other. Returns the orders taken out of service.
        """
        now, taken = iso(utcnow()), []
        with self.transaction():
            cursor = self._conn.execute(
                "UPDATE advisories SET plan_ways = ? WHERE symbol = ? AND id = ? AND "
                "id = (SELECT MAX(id) FROM advisories WHERE symbol = ?)",
                (json.dumps(ways, ensure_ascii=False), symbol, advisory_id, symbol),
            )
            if cursor.rowcount != 1:
                raise ValueError(wording.say("操作计划已更新，请刷新后重试。"))
            for step_id, kept, reason in void:
                rows = [
                    _decode(row)
                    for row in self._conn.execute(
                        "SELECT * FROM standing_orders WHERE symbol = ? AND advisory_id = ? AND step_id = ? "
                        "AND (? IS NULL OR branch != ?) "
                        "AND status IN ('armed', 'firing', 'unknown', 'awaiting_approval')",
                        (symbol, advisory_id, step_id, kept, kept),
                    ).fetchall()
                ]
                if any(row["status"] != "armed" for row in rows):
                    raise ValueError(
                        wording.say("这一步有一笔订单正在提交，或者结果还不清楚：先等它有了结果，再换做法。")
                    )
                for row in rows:
                    self._conn.execute(
                        "UPDATE standing_orders SET status = 'void', detail = ?, settled_at = ? "
                        "WHERE id = ? AND status = 'armed'",
                        (reason[:500], now, row["id"]),
                    )
                taken += rows
        self._plan_written(symbol)
        self._standing_written += len(taken)
        return taken

    def latest_advisories(self) -> dict[str, dict[str, Any]]:
        rows = self.query(
            f"SELECT {ADVISORY_COLUMNS} FROM advisories "
            "JOIN (SELECT symbol, MAX(id) AS id FROM advisories GROUP BY symbol) "
            "latest USING (id, symbol)"
        )
        return {row["symbol"]: row for row in rows}

    def advisories(self, *, symbol: str = "", limit: int = 30, offset: int = 0) -> list[dict[str, Any]]:
        where, params = ("WHERE symbol = ?", [symbol]) if symbol else ("", [])
        return self.query(
            f"SELECT {ADVISORY_COLUMNS} FROM advisories {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )

    def advisory_ledger(self, since: str) -> list[dict[str, Any]]:
        """Slim rows for the track record: what was said, when, and at what price."""
        return self.query(
            "SELECT id, symbol, created_at, stance, conviction, headline, price, benchmark_price, "
            "json_extract(context, '$.data_mode') AS data_mode "
            "FROM advisories WHERE created_at >= ? ORDER BY created_at,id",
            (since,),
        )

    def outlook_ledger(self, since: str) -> list[dict[str, Any]]:
        """Read the forecast originally saved with each report. Older rows have no forecast."""
        return self.query(
            "SELECT id,symbol,created_at,stance,trigger,json_extract(context,'$.data_mode') AS data_mode,"
            "json_extract(analysis,'$.outlook') AS analysis,"
            "json_extract(context,'$.study') AS context,"
            "json_extract(context,'$.wider.sector.symbol') AS sector "
            "FROM advisories WHERE created_at>=? ORDER BY created_at,id",
            (since,),
        )

    def plan_ledger(self, since: str, mode: str) -> list[dict[str, Any]]:
        """Two bulk reads. Even a replacement in a different data mode ends the old plan."""
        with self._lock:
            rows = self.query(
                "WITH versions AS (SELECT id, "
                "lead(created_at) OVER (PARTITION BY symbol ORDER BY id) AS replaced "
                "FROM advisories WHERE created_at >= ?) "
                "SELECT a.id, a.created_at, a.split_at, v.replaced, "
                "json_extract(a.analysis, '$.plan.stop', '$.plan.targets[0]', '$.plan.checkpoints') "
                "AS analysis FROM versions v JOIN advisories a ON a.id=v.id "
                "WHERE json_extract(a.context,'$.data_mode')=?",
                (since, mode),
            )
            states = {row["id"]: {} for row in rows}
            for step in self.query(
                "SELECT p.advisory_id, p.step_id, p.status, p.due_at, p.verdict "
                "FROM json_each(?) ids JOIN advisories a ON a.id=ids.value "
                "JOIN plan_steps p ON p.advisory_id=a.id AND p.symbol=a.symbol "
                "WHERE substr(p.step_id,1,1) IN ('s','t','c')",
                (json.dumps(list(states)),),
            ):
                states[step["advisory_id"]][step["step_id"]] = step
            for row in rows:
                row["states"] = states[row["id"]]
            return rows

    def forecast_ledger(self, mode: str) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
        """Every forecast on file, and of each plan that has one what became of its events: the state of
        each, the text that decided it and the official documents its review read. ``released`` is when any
        official text about an event came out, by all that plan knows, whether or not it decided anything.
        A source is official only by being named here or in ``event_policy.OFFICIAL``. A headline and the
        media are not."""
        with self._lock:
            locks = self.query(
                "SELECT * FROM forecast_locks WHERE data_mode=? ORDER BY advisory_id, position", (mode,)
            )
            for lock in locks:
                if isinstance(lock["chances"], str):
                    lock["chances"] = json.loads(lock["chances"])
            plans = {
                row["id"]: row | {"states": {}, "watches": {}, "released": {}, "originals": {}}
                for row in self.query(
                    "WITH versions AS (SELECT id, "
                    "lead(created_at) OVER (PARTITION BY symbol ORDER BY id) AS replaced FROM advisories) "
                    "SELECT a.id, a.created_at, a.split_at, v.replaced, "
                    "json_extract(a.analysis, '$.plan.checkpoints') AS checkpoints "
                    "FROM versions v JOIN advisories a ON a.id=v.id "
                    "WHERE a.id IN (SELECT advisory_id FROM forecast_locks WHERE data_mode=?)",
                    (mode,),
                )
            }
            for row in plans.values():
                if isinstance(row["checkpoints"], str):
                    row["checkpoints"] = json.loads(row["checkpoints"])
            wanted = (json.dumps(list(plans)),)
            for step in self.query(
                "SELECT advisory_id, step_id, status, due_at, verdict FROM plan_steps "
                "WHERE advisory_id IN (SELECT value FROM json_each(?)) AND substr(step_id,1,1)='c'",
                wanted,
            ):
                plans[step["advisory_id"]]["states"][step["step_id"]] = step
            for watch in self.query(
                "SELECT advisory_id, event_id, status, published_at, judge, doc_id, "
                "json_extract(fast,'$.wire.published_at') AS headline_at FROM event_watches "
                "WHERE advisory_id IN (SELECT value FROM json_each(?)) "
                "AND published_at IS NOT NULL AND (source IN ('sec_filing','sec_event') "
                "OR (source='event_bundle' AND json_extract(spec,'$.form') "
                "IN (SELECT value FROM json_each(?)))) ORDER BY id",
                (*wanted, json.dumps(OFFICIAL)),
            ):
                plan = plans[watch["advisory_id"]]
                # A headline sent out before the filing it announced had made the outcome public already.
                known = plan["released"].setdefault(watch["event_id"], [])
                known += filter(None, (watch["published_at"], watch["headline_at"]))
                if watch["status"] == "decided":
                    plan["watches"][watch["event_id"]] = watch
            for read in self.query(
                "SELECT r.advisory_id, r.step_id, "
                "min(json_extract(d.value,'$.published_at')) AS published_at, "
                "json_group_array(DISTINCT coalesce(json_extract(d.value,'$.accession'), "
                "json_extract(d.value,'$.url') || ' ' || json_extract(d.value,'$.published_at'))) "
                "AS originals "
                "FROM checkpoint_reviews r, json_each(r.review,'$.documents') d "
                "WHERE r.advisory_id IN (SELECT value FROM json_each(?)) AND r.review IS NOT NULL "
                "AND json_extract(d.value,'$.source') "
                "IN ('SEC EDGAR','Investor Relations','BLS','US District Court') "
                "GROUP BY r.advisory_id, r.step_id",
                wanted,
            ):
                plan = plans[read["advisory_id"]]
                if read["published_at"]:
                    plan["released"].setdefault(read["step_id"], []).append(read["published_at"])
                plan["originals"][read["step_id"]] = json.loads(read["originals"])
            return locks, plans

    def split_boundaries(self, mode: str) -> dict[str, str]:
        """Recheck a small partial index after the scorecard has finished its slower reads."""
        return {
            row["symbol"]: row["boundary"]
            for row in self.query(
                "SELECT symbol, MAX(split_at) AS boundary FROM advisories "
                "WHERE split_at IS NOT NULL AND json_extract(context,'$.data_mode')=? GROUP BY symbol",
                (mode,),
            )
        }

    def advisories_since(self, since: str) -> int:
        return int(self.scalar("SELECT COUNT(*) FROM advisories WHERE created_at >= ?", (since,)) or 0)

    def consulted(self, since: str) -> dict[str, Any]:
        """How many of the analyses written since then asked an advisor, and the last that ever did.

        Read off the advisories themselves, which keep what each one asked and was told: a count
        that a restart does not forget.
        """
        counts = self.one(
            "SELECT COUNT(*) AS analyses, "
            "COALESCE(SUM(json_array_length(context, '$.advice') > 0), 0) AS consulted "
            "FROM advisories WHERE created_at >= ?",
            (since,),
        )
        latest = self.one(
            "SELECT id, symbol, created_at AS at, json_extract(context, '$.advice') AS advisors "
            "FROM advisories WHERE json_array_length(context, '$.advice') > 0 ORDER BY id DESC LIMIT 1"
        )
        if latest:
            latest["advisors"] = list(
                dict.fromkeys(said["advisor"] for said in json.loads(latest["advisors"]))
            )
        return {**counts, "latest": latest}  # type: ignore[dict-item]

    # --- model calls ------------------------------------------------------------------

    def add_model_call(self, row: dict[str, Any]) -> int:
        """One call to a model, as ``llm._model_call`` or ``jev.py`` saw it end; its id."""
        columns = (
            "at", "task", "backend", "model", "effort", "kind", "state", "error", "seconds",
            "tokens", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
            "metering", "model_requests", "job_id", "attempt_id",
        )  # fmt: skip
        values = {"at": iso(utcnow()), "backend": "", "effort": "", "kind": "call", "error": ""} | row
        if "attempt_id" not in row:
            values.update(timing.call_ids())
        values["metering"] = json.dumps(metering.metadata(row), separators=(",", ":"))
        parts = metering.model_aggregates(row.get("model_requests"))
        values["model_requests"] = json.dumps(parts, separators=(",", ":")) if parts else None
        with self._lock:
            cursor = self._conn.execute(
                f"INSERT INTO model_calls ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                tuple(values.get(column) for column in columns),
            )
            self._model_calls_written += 1
            self.receipt_revision += 1
            if self._model_calls_written % MODEL_CALLS_PRUNE_EVERY == 0:
                cutoff = iso(utcnow() - timedelta(days=MODEL_CALLS_KEEP_DAYS))
                self._conn.execute("DELETE FROM model_calls WHERE at < ?", (cutoff,))
            return int(cursor.lastrowid or 0)

    def set_model_call_routed(self, called: int, served: dict[str, list[int]]) -> None:
        """What opencodex served an automatic combo's run with, once its log says (``Opencodex.served``)."""
        with self._lock:
            self._conn.execute(
                "UPDATE model_calls SET routed = ? WHERE id = ?",
                (json.dumps(served, separators=(",", ":")), called),
            )
            self.receipt_revision += 1

    def set_model_requests(self, called: int, requests: list[dict[str, Any]]) -> None:
        """One atomic snapshot, including any separately billed unsuccessful attempts."""
        with self._lock:
            self._conn.execute(
                "UPDATE model_calls SET model_requests = ? WHERE id = ?",
                (json.dumps(requests, separators=(",", ":")), called),
            )
            self.receipt_revision += 1

    def advisory_usage_job(self, advisory_id: int) -> str | None:
        return self.scalar(
            "SELECT id FROM analysis_jobs WHERE advisory_id = ? AND state != 'merged' "
            "ORDER BY queued_at DESC, id LIMIT 1",
            (advisory_id,),
        )

    def job_receipts(self, job_id: str) -> list[dict]:
        return self.query(
            "SELECT c.*, a.number FROM model_calls c JOIN analysis_attempts a "
            "ON a.id=c.attempt_id AND a.job_id=c.job_id WHERE c.job_id=? AND c.state!='invalid' "
            "ORDER BY a.number, c.id",
            (job_id,),
        )

    def last_attempt_number(self, job_id: str) -> int | None:
        return self.scalar("SELECT MAX(number) FROM analysis_attempts WHERE job_id=?", (job_id,))

    def budget_recorded(self, day: str) -> bool:
        return bool(self.scalar("SELECT 1 FROM model_budget_days WHERE day=?", (day,)))

    def budget_alert(self, day: str, notice: dict) -> int | None:
        with self.transaction():
            if self.execute("INSERT OR IGNORE INTO model_budget_days VALUES (?)", (day,)).rowcount:
                return self.add_alert(notice | {"created_at": iso(utcnow())})
        return None

    def backup_alert(self, topic: str, what: str, notice: dict) -> int:
        """File a notice about the backups together with what it is about, so that it is given once."""
        with self.transaction():
            self.cache_put(f"backup:{topic}", what)
            return self.add_alert(notice | {"created_at": iso(utcnow())})

    def model_receipts(self, since: str) -> Iterator[dict[str, Any]]:
        """Bound memory and lock time even when the page reads all 90 days of individual receipts."""
        last = self.scalar("SELECT MAX(id) FROM model_calls") or 0
        # Start near the recent window instead of walking the entire ledger for each budget check.
        first = self.scalar(
            "SELECT MIN(id) FROM model_calls INDEXED BY model_calls_by_at WHERE at >= ?", (since,)
        )
        after = first - 1 if first is not None else last
        while after < last:
            rows = self.query(
                "SELECT c.id,at,task,model,backend,kind,effort,c.state,c.seconds,tokens,input_tokens,"
                "output_tokens,cache_read_tokens,cache_write_tokens,routed,metering,model_requests,"
                "c.job_id,c.attempt_id,a.number,j.symbol,j.trigger,j.state AS job_state,j.queued_at "
                "FROM model_calls c LEFT JOIN analysis_attempts a ON a.id=c.attempt_id AND a.job_id=c.job_id "
                "LEFT JOIN analysis_jobs j ON j.id=a.job_id "
                "WHERE c.id > ? AND c.id <= ? AND at >= ? ORDER BY c.id LIMIT 1000",
                (after, last, since),
            )
            if not rows:
                break
            yield from rows
            after = rows[-1]["id"]

    def model_call_totals(self, since: str) -> list[dict[str, Any]]:
        """Calls since ``since`` added up by model, task, kind, state and the UTC hour they ended in."""
        return self.query(
            "SELECT model, task, kind, state, substr(at, 1, 13) AS hour, COUNT(*) AS calls, "
            "SUM(tokens IS NULL) AS unreported, COALESCE(SUM(tokens), 0) AS tokens, "
            "COALESCE(SUM(input_tokens), 0) AS input_tokens, "
            "COALESCE(SUM(output_tokens), 0) AS output_tokens, "
            "SUM(cache_read_tokens) AS cache_read_tokens, "
            "SUM(cache_write_tokens) AS cache_write_tokens, "
            "COALESCE(SUM(CASE WHEN input_tokens IS NULL AND output_tokens IS NULL THEN tokens END), 0) "
            "AS unsplit_tokens, "
            "MIN(at) AS first, MAX(at) AS last "
            "FROM model_calls WHERE at >= ? GROUP BY model, task, kind, state, hour ORDER BY hour",
            (since,),
        )

    def model_calls_routed(self, since: str) -> list[dict[str, Any]]:
        """The runs of automatic combos since ``since`` whose served models are known, one by one."""
        rows = self.query(
            "SELECT model, task, substr(at, 1, 13) AS hour, tokens, input_tokens, output_tokens, "
            "cache_read_tokens, cache_write_tokens, routed FROM model_calls "
            "WHERE at >= ? AND routed IS NOT NULL",
            (since,),
        )
        for row in rows:
            try:
                row["routed"] = json.loads(row["routed"])
            except ValueError:
                row["routed"] = {}
        return rows

    def model_call_errors(
        self, since: str, limit: int = 3, by: str = "model"
    ) -> dict[str, list[dict[str, Any]]]:
        """The latest few errors of each model (or each task) since ``since``, newest first."""
        by = "task" if by == "task" else "model"
        rows = self.query(
            f"SELECT {by} AS key, model, at, task, state, error FROM ("
            f"SELECT *, ROW_NUMBER() OVER (PARTITION BY {by} ORDER BY id DESC) AS rank "
            f"FROM model_calls WHERE at >= ? AND state != 'ok') WHERE rank <= ? ORDER BY key, at DESC",
            (since, limit),
        )
        latest: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            latest.setdefault(row.pop("key"), []).append(row)
        return latest

    # --- historical decision samples ---

    # A revision clears its old score. Only the current version has a corresponding triage result.
    # Never backdate a new body or title to the article's original receipt.
    _CALIBRATION_VERSION = """
        FROM news n JOIN news_versions v ON v.id=(
            SELECT MAX(id) FROM news_versions WHERE news_id=n.id
        )
    """

    def calibration_cluster(self, cluster: int, at: str, *, headline_only: bool = False) -> list[dict]:
        body = "''" if headline_only else "n.content"
        return self.query(
            "SELECT n.id,n.cluster_id,n.title,n.summary,n.summary_zh,n.publisher,n.published_at,n.source,"
            f" {body} AS content,n.tier,n.symbols,n.importance,n.flags,n.status,v.received_at AS at"
            + self._CALIBRATION_VERSION
            + " WHERE n.cluster_id=? AND v.received_at<=? AND n.published_at<=?"
            + (
                " ORDER BY n.published_at,n.id"
                if headline_only
                else " ORDER BY n.tier,length(n.content) DESC,length(n.summary) DESC,n.published_at,n.id"
            ),
            (cluster, at, at),
        )

    def calibration_prior(self, symbol: str, at: str) -> dict | None:
        # Look at the immediately preceding review, even if it has no plan or usable memo.
        return self.one(
            "SELECT id, created_at, json_type(analysis,'$.plan.stop') IS NOT NULL AS has_plan,"
            " CASE WHEN json_type(analysis,'$.plan.checkpoints')='array'"
            " THEN json_array_length(analysis,'$.plan.checkpoints') END AS events"
            " FROM advisories WHERE symbol=? AND created_at<? ORDER BY created_at DESC,id DESC LIMIT 1",
            (symbol, at),
        )

    def calibration_settlements(self, advisory_id: int) -> list[dict]:
        """Match only this plan's own event ids, never a similarly numbered step on another plan."""
        return self.query(
            "SELECT p.step_id, p.status, p.settled_at FROM advisories a"
            " JOIN json_each(a.analysis,'$.plan.checkpoints') e"
            " JOIN plan_steps p ON p.advisory_id=a.id AND p.symbol=a.symbol"
            " AND p.step_id=json_extract(a.analysis,e.fullkey || '.id')"
            " WHERE a.id=? AND json_type(a.analysis,e.fullkey || '.id')='text'",
            (advisory_id,),
        )

    def calibration_memo(self, advisory_id: int) -> dict | None:
        # Keep account, trading, unrelated analysis and model settings out of the snapshot.
        return self.one(
            "SELECT created_at, research_memo, json_object('research',json_extract(context,'$.research'))"
            " AS context, json_object('research',json_extract(analysis,'$.research')) AS analysis"
            " FROM advisories WHERE id=? AND research_memo!=''",
            (advisory_id,),
        )

    def calibration_handled(self, since: str, until: str) -> list[dict]:
        # 'weighed' has no timestamp. Being named as an earlier report in a past comparison
        # proves that it had been handled by then, but says nothing about the correct answer.
        return self.query(
            """WITH receipts AS (
                SELECT a.symbol, j.value AS news_id, a.created_at AS handled, 1 AS reviewed,
                    json_extract(a.context, '$.news_versions.' || j.value) AS version
                FROM advisories a, json_each(a.news_ids) j WHERE a.created_at BETWEEN ? AND ?
                UNION ALL
                SELECT symbol, earlier_id, at, 0, NULL FROM story_links WHERE at BETWEEN ? AND ?
            )
            SELECT r.symbol, n.id, n.cluster_id, n.published_at, n.tier, length(n.content) AS body,
                length(n.summary) AS summary_size, min(r.handled) AS handled,
                min(CASE WHEN reviewed THEN r.handled END) AS reviewed_at,
                (SELECT min(l.at) FROM news m JOIN story_links l ON l.news_id=m.id
                 WHERE m.cluster_id=n.cluster_id AND l.symbol=r.symbol AND l.applied=1
                    AND l.relation='restatement') AS skipped_at
            """
            + self._CALIBRATION_VERSION
            + """
            JOIN receipts r ON r.news_id=n.id
            WHERE (r.version IS NULL OR r.version=v.id) AND v.received_at<=r.handled
                AND n.published_at<=r.handled
            GROUP BY r.symbol,n.id
            ORDER BY n.published_at DESC,n.id DESC""",
            (since, until, since, until),
        )

    def calibration_names(self) -> dict[str, str]:
        return {w["symbol"]: w["name"] for w in self.query("SELECT symbol,name FROM watchlist")}

    def calibration_rules(self) -> dict:
        return {
            row["name"]: row["setting"]
            for row in self.query(
                "SELECT j.key AS name,j.value AS setting FROM settings s, json_each(s.value) j "
                "WHERE (s.section='analysis' AND j.key IN ('deep_threshold','fresh_hours')) "
                "OR (s.section='tuning' AND j.key IN "
                "('reuse_hours','reuse_chain','reuse_memo_chars','reuse_news'))"
            )
        }

    def calibration_roots(self, since: str, until: str, threshold: int) -> list[dict]:
        # Do not count later copies that inherited the original report's triage.
        return self.query(
            "SELECT n.id,n.cluster_id,n.uid,v.received_at AS at"
            + self._CALIBRATION_VERSION
            + " WHERE v.received_at BETWEEN ? AND ? AND n.published_at<=v.received_at"
            " AND n.id=n.cluster_id AND n.status IN ('noise','triaged','analyzed','weighed')"
            " AND n.importance>=?",
            (since, until, threshold),
        )

    # --- News replay. No raw questions, credentials or responses in the job ledger. ---

    @contextmanager
    def calibration_snapshot(self) -> Iterator[Store]:
        """Read all historical inputs at one point in time without holding the live connection."""
        path = self.scalar("SELECT file FROM pragma_database_list WHERE name='main'")
        if not path:
            # In-memory test databases do not have another connection.
            with self._lock:
                yield self
            return
        reader = Store.__new__(Store)
        reader._lock = threading.RLock()
        reader._conn = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)
        try:
            reader._conn.row_factory = sqlite3.Row
            reader.execute("PRAGMA query_only=ON")
            reader.execute("BEGIN")
            yield reader
        finally:
            reader.close()

    def decision_watch_count(self, model: str | None = None) -> int:
        """Status panels only count. Leave expiry, orders and watch details to the watcher."""
        return self.scalar(
            "SELECT COUNT(*) FROM event_watches WHERE status='armed' AND expires_at > ? "
            "AND COALESCE(NULLIF(judge,''),'jev')='jev' "
            "AND (? IS NULL OR COALESCE(NULLIF(decision_model,''),'typesafe/jev-latest')=?)",
            (iso(utcnow()), model, model),
        )

    def decision_skipped(self, model: str, use: str, reason: str) -> None:
        self.execute(
            "INSERT INTO decision_skips VALUES (?,?,?,?,1) "
            "ON CONFLICT(hour,model,use,reason) DO UPDATE SET n=n+1",
            (iso(utcnow())[:13], model, use, reason),
        )

    def decision_reasons(self, model: str, since: str) -> list[dict]:
        return self.query(
            "SELECT use,reason,sum(n) AS n FROM decision_skips WHERE hour>=? AND model=? "
            "GROUP BY use,reason UNION ALL "
            "SELECT use,note,count(*) FROM jev_decisions WHERE model=? AND at>=? "
            "AND note IN ('waiting_event','no_candidates') "
            "GROUP BY use,note ORDER BY n DESC",
            (since[:13], model, model, since),
        )

    # A finished batch stays the evidence it was. Samples of one model, use and policy version add up
    # across batches. Screening has a standard-triage reference for every story and is sampled in
    # fixed proportions, so each of its batches stands alone.
    CALIBRATION_POOLED = ("passed", "rejected", "insufficient", "review", "diagnostic")
    CALIBRATION_SHARED = ("same_story", "research", "expedite")

    def calibration_pool(self, model: str, use: str, version: str) -> list[dict]:
        """Every evaluation finished batches hold under exactly this policy, one per news event.

        A carried copy is the evaluation it was copied from, so only its human answer is merged,
        and "not allowed" wins a disagreement. Two batches that asked about one event independently
        chose their own earlier report, so one whole row is kept: a known error before an answered
        one, a human answer before none, a reply before silence, then the earlier batch.
        """
        if use not in self.CALIBRATION_SHARED:
            return []
        rows = self.query(
            "SELECT c.key,c.story,c.at,c.title,c.detail,c.observed,c.actual,c.expected,c.needs_label,"
            " CASE WHEN c.origin='' THEN c.run_id ELSE c.origin END AS origin, r.rowid AS batch"
            " FROM calibration_cases c JOIN calibration_runs r ON r.id=c.run_id"
            " WHERE r.model=? AND r.use=? AND r.version=?"
            f" AND r.state IN ({','.join('?' for _ in self.CALIBRATION_POOLED)})"
            " ORDER BY r.rowid, c.key",
            (model, use, version, *self.CALIBRATION_POOLED),
        )
        evaluations: dict[tuple[str, str], dict] = {}
        for row in rows:
            first = evaluations.setdefault((row["origin"], row["key"]), row)
            first["story"] = first["story"] or row["story"]
            if row["expected"] is not None and first["expected"] != 0:
                first["expected"] = row["expected"]

        def rank(row: dict) -> tuple:
            return (
                not (not row["observed"] and row["expected"] == 0 and row["actual"] == 1),
                not (row["needs_label"] and row["expected"] is not None),
                row["actual"] is None,
                row["batch"],
                row["key"],
            )

        kept, keys, stories, receipts, unnamed = [], set(), set(), set(), set()
        for row in sorted(evaluations.values(), key=rank):
            receipt = (row["at"], row["title"])
            if (
                row["key"] in keys
                or (row["story"] and (row["story"] in stories or receipt in unnamed))
                or (not row["story"] and receipt in receipts)
            ):
                continue
            keys.add(row["key"])
            receipts.add(receipt)
            (stories if row["story"] else unnamed).add(row["story"] or receipt)
            del row["batch"]
            kept.append(row)
        return sorted(kept, key=lambda r: (r["at"], r["key"]))

    def calibration_latest(self, model: str, use: str, version: str) -> str | None:
        """The newest finished batch under this policy: the one that holds all the others' samples."""
        return self.scalar(
            "SELECT id FROM calibration_runs WHERE model=? AND use=? AND version=?"
            f" AND state IN ({','.join('?' for _ in self.CALIBRATION_POOLED)})"
            " ORDER BY rowid DESC LIMIT 1",
            (model, use, version, *self.CALIBRATION_POOLED),
        )

    def calibration_covers(self, job_id: str, rows: list[dict]) -> bool:
        """Older, standalone reports can predate pooling. Never skip an earlier human answer."""
        held = self.query(
            "SELECT COALESCE(NULLIF(origin,''),run_id) AS origin,key,expected "
            "FROM calibration_cases WHERE run_id=?",
            (job_id,),
        )
        return {(c["origin"], c["key"], c["expected"]) for c in held} == {
            (c["origin"], c["key"], c["expected"]) for c in rows
        }

    def calibration_windows(self, ids: Iterable[str]) -> list[dict]:
        ids = list(ids)
        return self.query(
            "SELECT id,days,started_at FROM calibration_runs"
            f" WHERE id IN ({','.join('?' for _ in ids)}) ORDER BY rowid",
            ids,
        )

    def calibration_sources(self, job_id: str) -> list[dict]:
        """Which batches asked the model about this batch's samples, each with its own window."""
        return self.query(
            "SELECT r.id,r.days,r.started_at,COUNT(*) AS cases FROM calibration_cases c"
            " JOIN calibration_runs r ON r.id=CASE WHEN c.origin='' THEN c.run_id ELSE c.origin END"
            " WHERE c.run_id=? GROUP BY r.id ORDER BY r.rowid",
            (job_id,),
        )

    def calibration_start(self, job: dict, carried: Iterable[dict] = ()) -> None:
        """Open a batch on top of the whole pool of its policy, as the reader was shown it.

        ``total`` and ``observations`` count what this batch will ask. The pool is read again here,
        so an answer given since the preview is carried, and a batch can neither leave out a known
        error nor bring in a row from another policy: where the pool is no longer the one shown,
        nothing is written.
        """
        shown = {(row["origin"], row["key"]): row for row in carried}
        with self.transaction():
            pool = self.calibration_pool(job["model"], job["use"], job["version"])
            if {(row["origin"], row["key"]) for row in pool} != shown.keys():
                raise ValueError("calibration pool changed")
            self.execute(
                "INSERT INTO calibration_runs(id,model,use,days,started_at,version,total,observations) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    *(job[k] for k in ("id", "model", "use", "days", "started_at", "version")),
                    job["total"] + len(pool),
                    job["observations"] + sum(bool(row["observed"]) for row in pool),
                ),
            )
            with self._lock:
                self._conn.executemany(
                    "INSERT INTO calibration_cases(run_id,key,at,title,detail,observed,actual,expected,"
                    "needs_label,story,origin) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            job["id"],
                            *(
                                row[k]
                                for k in (
                                    "key",
                                    "at",
                                    "title",
                                    "detail",
                                    "observed",
                                    "actual",
                                    "expected",
                                    "needs_label",
                                )
                            ),
                            row["story"] or shown[row["origin"], row["key"]].get("story", ""),
                            row["origin"],
                        )
                        for row in pool
                    ],
                )

    def calibration_usage(self, job_id: str, calls: int, tokens: int) -> None:
        self.execute("UPDATE calibration_runs SET calls=?, used_tokens=? WHERE id=?", (calls, tokens, job_id))

    def calibration_result(self, job_id: str, case: dict, calls: int, tokens: int) -> None:
        with self.transaction():
            self.execute(
                "INSERT INTO calibration_cases(run_id,key,at,title,detail,observed,"
                "actual,expected,needs_label,story) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    job_id,
                    *(
                        case[k]
                        for k in (
                            "key",
                            "at",
                            "title",
                            "detail",
                            "observed",
                            "actual",
                            "expected",
                            "needs_label",
                        )
                    ),
                    case.get("story", ""),
                ),
            )
            self.calibration_usage(job_id, calls, tokens)

    def interrupt_calibrations(self) -> None:
        self.execute("UPDATE calibration_runs SET state='interrupted' WHERE state='running'")

    def calibration_state(self, job_id: str, state: str) -> None:
        self.execute("UPDATE calibration_runs SET state=? WHERE id=?", (state, job_id))

    def calibration_releases(self) -> list[dict]:
        return self.query("SELECT id,model,use,version FROM calibration_runs WHERE released=1")

    def calibration_release(self, model: str, use: str, version: str) -> str | None:
        return self.scalar(
            "SELECT id FROM calibration_runs WHERE model=? AND use=? AND released=1 "
            "AND version=? AND state='passed'",
            (model, use, version),
        )

    def calibration_issue(self, run: dict, release: bool) -> None:
        """Called in the transaction that also changes this one use's mode."""
        stamp = iso(utcnow())
        if release:
            self.execute(
                "UPDATE calibration_runs SET released=0 WHERE model=? AND use=? AND released=1",
                (run["model"], run["use"]),
            )
            # Record a reverified legacy panel's pass in the same transaction as activation.
            if run["mode"] == "auto" and run["state"] == "passed":
                self.execute(
                    "UPDATE calibration_runs SET state='passed' WHERE id=? AND state='diagnostic'",
                    (run["id"],),
                )
            self.execute("UPDATE calibration_runs SET issued_at=?, released=1 WHERE id=?", (stamp, run["id"]))
        else:
            self.execute("UPDATE calibration_runs SET released=0 WHERE id=?", (run["id"],))
        self.execute(
            "INSERT INTO calibration_changes(run_id,at,action) VALUES(?,?,?)",
            (run["id"], stamp, "activate" if release else "rollback"),
        )

    def review_mode(self, run_id: str, mode: str, diagnose: bool = False, inherited_labels: int = 0) -> None:
        self.execute(
            "INSERT INTO calibration_reviews(run_id,mode,diagnose,inherited_labels) VALUES (?,?,?,?) "
            "ON CONFLICT(run_id) DO UPDATE SET mode=excluded.mode, "
            "diagnose=max(diagnose,excluded.diagnose)",
            (run_id, mode, diagnose, inherited_labels),
        )

    def review_plan(self, run_id: str) -> dict:
        row = self.one("SELECT * FROM calibration_reviews WHERE run_id=?", (run_id,))
        if not row:
            return dict(
                mode="mixed",
                diagnose=False,
                state="idle",
                models=[],
                stamp="",
                protocol=0,
                attempts=0,
                ceiling=0,
                tokens=0,
                inherited_labels=0,
            )
        row["models"] = json.loads(row["models"])
        return row

    def review_cases(self, run_id: str, *, detail: bool = False) -> list[dict]:
        # Human labels are immutable. An AI result remains separate even in a mixed release.
        fields = ",c.at,c.title,c.detail,v.reason AS reason_a,w.reason AS reason_b" if detail else ""
        return self.query(
            "SELECT c.key,c.actual,c.expected,v.allow AS a,w.allow AS b, "
            "v.error AS error_a,w.error AS error_b " + fields + " FROM calibration_cases c "
            "LEFT JOIN calibration_reviews p ON p.run_id=c.run_id "
            "LEFT JOIN calibration_votes v ON v.run_id=c.run_id AND v.key=c.key AND v.slot=0 "
            "AND p.generation=v.generation AND v.model=json_extract(p.models,'$[0]') "
            "LEFT JOIN calibration_votes w ON w.run_id=c.run_id AND w.key=c.key AND w.slot=1 "
            "AND p.generation=w.generation AND w.model=json_extract(p.models,'$[1]') "
            "WHERE c.run_id=? AND c.needs_label AND NOT c.observed ORDER BY c.key",
            (run_id,),
        )

    def review_start(
        self, run_id: str, mode: str, models: list[str], stamp: str, protocol: int, calls: int, cached: dict
    ) -> None:
        with self.transaction():
            self.review_mode(run_id, mode)
            # Retain even failed attempts for audit. Only this generation participates in grading.
            self.execute("UPDATE calibration_reviews SET generation=generation+1 WHERE run_id=?", (run_id,))
            for (key, slot), vote in cached.items():
                self.execute(
                    "INSERT INTO calibration_votes(run_id,key,slot,model,allow,reason,error,"
                    "tokens,generation) "
                    "SELECT ?,?,?,?,?,?,?,0,generation FROM calibration_reviews WHERE run_id=?",
                    (run_id, key, slot, vote["model"], vote["allow"], vote["reason"], vote["error"], run_id),
                )
            self.execute(
                "UPDATE calibration_reviews SET state='running',models=?,stamp=?,protocol=?,"
                "ceiling=attempts+? WHERE run_id=?",
                (json.dumps(models), stamp, protocol, calls, run_id),
            )

    def review_attempt(self, run_id: str) -> None:
        if not self.execute(
            "UPDATE calibration_reviews SET attempts=attempts+1 WHERE run_id=? AND state='running' "
            "AND attempts<ceiling",
            (run_id,),
        ).rowcount:
            raise ValueError("review budget exhausted")

    def review_vote(self, run_id: str, key: str, slot: int, vote: dict) -> None:
        with self.transaction():
            self.execute(
                "INSERT INTO calibration_votes(run_id,key,slot,model,allow,reason,error,tokens,generation)"
                " SELECT ?,?,?,?,?,?,?,?,generation FROM calibration_reviews WHERE run_id=?",
                (
                    run_id,
                    key,
                    slot,
                    vote["model"],
                    vote["allow"],
                    vote["reason"][:600],
                    vote["error"][:50],
                    vote["tokens"],
                    run_id,
                ),
            )
            self.execute(
                "UPDATE calibration_reviews SET tokens=tokens+? WHERE run_id=?", (vote["tokens"], run_id)
            )

    def review_end(self, run_id: str, state: str) -> None:
        self.execute("UPDATE calibration_reviews SET state=? WHERE run_id=?", (state, run_id))

    def interrupt_reviews(self) -> None:
        self.execute("UPDATE calibration_reviews SET state='interrupted' WHERE state='running'")

    def review_cached(self, run_id: str, stamp: str, protocol: int) -> dict[tuple[str, int], dict]:
        """A prior opinion is usable only for exactly these inputs, policy and panel."""
        rows = self.query(
            "SELECT v.* FROM calibration_runs r JOIN calibration_cases c ON r.id=c.run_id "
            "JOIN calibration_cases old ON c.key=old.key AND old.detail=c.detail AND old.title=c.title "
            "AND old.actual=c.actual JOIN calibration_runs source ON source.id=old.run_id "
            "AND source.model=r.model AND source.use=r.use AND source.version=r.version "
            "JOIN calibration_reviews p ON p.run_id=source.id AND p.protocol=? AND p.stamp=? "
            "JOIN calibration_votes v ON v.run_id=source.id AND v.key=c.key AND v.generation=p.generation "
            "WHERE r.id=? AND c.needs_label AND NOT c.observed AND v.error='' "
            "ORDER BY source.rowid",
            (protocol, stamp, run_id),
        )
        return {(v["key"], v["slot"]): v for v in rows}

    def calibration_history(self) -> list[str]:
        return [
            r["id"]
            for r in self.query(
                "SELECT id FROM calibration_runs WHERE released=1 OR id IN "
                "(SELECT id FROM calibration_runs ORDER BY rowid DESC LIMIT 30) ORDER BY rowid DESC"
            )
        ]

    def calibration_report(self, job_id: str) -> dict | None:
        row = self.one("SELECT * FROM calibration_runs WHERE id=?", (job_id,))
        if row is None:
            return None
        counts = self.one(
            "SELECT COUNT(*) done,COUNT(*) FILTER(WHERE actual IS NULL) unavailable, "
            "COUNT(*) FILTER(WHERE NOT observed AND actual IS NOT NULL) valid, "
            "COUNT(*) FILTER(WHERE observed AND actual=1) observed_actions, "
            "COUNT(*) FILTER(WHERE NOT observed AND actual=1) actions, "
            "COUNT(*) FILTER(WHERE NOT observed AND actual IS NOT NULL AND expected=0) protected, "
            "COUNT(*) FILTER(WHERE NOT observed AND expected=0 AND actual=1) wrong, "
            "COUNT(*) FILTER(WHERE needs_label AND expected IS NULL) pending_count, "
            "COUNT(*) FILTER(WHERE needs_label) required, "
            "COUNT(*) FILTER(WHERE origin!='') carried, "
            "COUNT(*) FILTER(WHERE NOT observed AND actual IS NOT NULL AND expected IS NOT NULL) labeled "
            "FROM calibration_cases WHERE run_id=?",
            (job_id,),
        )
        return row | (counts or {})

    def calibration_examples(self, job_id: str, *, pending: bool) -> list[dict]:
        if pending:
            return self.query(
                "SELECT key,at,title,detail FROM calibration_cases WHERE run_id=? AND needs_label "
                "AND expected IS NULL ORDER BY key LIMIT 20",
                (job_id,),
            )
        return self.query(
            "SELECT key,at,title,detail,actual,expected FROM calibration_cases WHERE run_id=? "
            "AND NOT observed AND expected=0 AND actual=1 ORDER BY key LIMIT 50",
            (job_id,),
        )

    def calibration_label(self, job_id: str, key: str, allow: bool) -> bool:
        return (
            self.execute(
                "UPDATE calibration_cases SET expected=? WHERE run_id=? AND key=? "
                "AND needs_label AND expected IS NULL",
                (allow, job_id, key),
            ).rowcount
            == 1
        )

    # --- Jev judgments ----------------------------------------------------------------

    def add_jev_decision(
        self,
        use: str,
        outcome: str,
        *,
        news_id: int | None = None,
        symbol: str = "",
        millis: int | None = None,
        answers: str = "{}",
        note: str = "",
        model: str = "",
    ) -> None:
        with self.transaction():
            self.execute(
                "INSERT INTO jev_decisions (at, use, outcome, news_id, symbol, millis, answers, note, model) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (iso(utcnow()), use, outcome, news_id, symbol, millis, answers, note, model),
            )
            self.execute(
                "DELETE FROM jev_decisions WHERE id < "
                "(SELECT id FROM jev_decisions ORDER BY id DESC LIMIT 1 OFFSET ?)",
                (JEV_DECISIONS_KEEP - 1,),
            )

    def jev_stats(self, since: str, model: str | None = None) -> list[dict[str, Any]]:
        """A use's answers since ``since``; with ``model``, only that model's (``provider/model``)."""
        rows = self.query(
            "SELECT use, outcome, millis, at FROM jev_decisions WHERE at >= ? "
            "AND (? IS NULL OR COALESCE(NULLIF(model, ''), 'typesafe/jev-latest') = ?) ORDER BY use, id DESC",
            (since, model, model),
        )
        stats: dict[str, dict[str, Any]] = {}
        durations: dict[str, list[int]] = {}
        for row in rows:
            use, outcome = row["use"], row["outcome"]
            counts = stats.setdefault(
                use,
                {
                    "use": use,
                    "total": 0,
                    "applied": 0,
                    "shadow": 0,
                    "passed": 0,
                    "unavailable": 0,
                    "latest": row["at"],
                    "median_ms": None,
                },
            )
            counts["total"] += 1
            if outcome in ("applied", "shadow", "passed", "unavailable"):
                counts[outcome] += 1
            counts["latest"] = max(counts["latest"], row["at"])
            if row["millis"] is not None:
                durations.setdefault(use, []).append(row["millis"])
        for use, millis in durations.items():
            stats[use]["median_ms"] = median(millis)
        return list(stats.values())

    def team_audit(self, since: str) -> dict[str, Any]:
        """What each part of the team did since ``since``, counted off what is on file: the news
        and what became of it, the analyses by what asked for them and how long news took to reach
        the reader, the watched texts and how their two readings agreed, and the orders confirmed
        in advance and how they ended. Numbers only: no text of a story, an answer or an account."""
        news = {
            row["status"]: row["n"]
            for row in self.query(
                "SELECT status, COUNT(*) AS n FROM news WHERE fetched_at >= ? GROUP BY status", (since,)
            )
        }
        jobs: dict[str, dict[str, Any]] = {}
        delays: dict[str, list[float]] = {}
        for row in self.query(
            "SELECT trigger, advisory_id, state, "
            f"{NEWS_TO_ALERT_SECONDS} AS news_to_alert FROM analysis_jobs "
            "WHERE queued_at >= ? AND merged_into IS NULL",
            (since,),
        ):
            entry = jobs.setdefault(row["trigger"], {"trigger": row["trigger"], "asked": 0, "written": 0})
            entry["asked"] += 1
            entry["written"] += row["advisory_id"] is not None
            if row["news_to_alert"] is not None:
                delays.setdefault(row["trigger"], []).append(float(row["news_to_alert"]))
        for trigger, seconds in delays.items():
            jobs[trigger]["median_news_to_alert_seconds"] = round(median(seconds), 1)
        watches = {
            "by_status": {},
            "by_judge": {},
            "disagreements": 0,
            "shadowed": 0,
            "shadow_agreed": 0,
        }
        for row in self.query(
            "SELECT status, judge, disagreement, fast, shadow FROM event_watches WHERE armed_at >= ?",
            (since,),
        ):
            watches["by_status"][row["status"]] = watches["by_status"].get(row["status"], 0) + 1
            watches["by_judge"][row["judge"]] = watches["by_judge"].get(row["judge"], 0) + 1
            watches["disagreements"] += bool(row["disagreement"])
            if row["shadow"] and row["fast"]:
                fast, shadow = json.loads(row["fast"]), json.loads(row["shadow"])
                watches["shadowed"] += 1
                watches["shadow_agreed"] += fast.get("outcome") == shadow.get("outcome")
        standing = {
            row["status"]: row["n"]
            for row in self.query(
                "SELECT status, COUNT(*) AS n FROM standing_orders WHERE created_at >= ? GROUP BY status",
                (since,),
            )
        }
        alerts = {
            row["level"]: row["n"]
            for row in self.query(
                "SELECT level, COUNT(*) AS n FROM alerts WHERE created_at >= ? GROUP BY level", (since,)
            )
        }
        return {
            "since": since,
            "news": news,
            "analyses": sorted(jobs.values(), key=lambda row: -row["asked"]),
            "watches": watches,
            "standing": standing,
            "portfolios": {
                row["state"]: row["n"]
                for row in self.query(
                    "SELECT state, COUNT(*) AS n FROM portfolio_positions WHERE updated_at>=? GROUP BY state",
                    (since,),
                )
            },
            "intraday": {
                row["state"]: row["n"]
                for row in self.query(
                    "SELECT state, COUNT(*) AS n FROM intraday_live WHERE updated_at>=? GROUP BY state",
                    (since,),
                )
            },
            "alerts": alerts,
            "jev": self.jev_stats(since),
        }

    # --- alerts -----------------------------------------------------------------------

    def add_alert(self, record: dict[str, Any]) -> int:
        """Commit the decision and its exact channels with the alert, including inside an order receipt."""
        with self._lock, nullcontext() if self._conn.in_transaction else self.transaction():
            targets: dict[str, str] = {}
            if self.alert_targets and "deliveries" not in record:
                held, targets = self.alert_targets(record)
                record = record | {
                    "deliveries": {"held": held}
                    if held
                    else {key: wording.say("等待推送") for key in targets}
                }
            alert_id = self._insert_alert(record)
            for channel, destination in targets.items():
                self.execute(
                    "INSERT INTO alert_outbox "
                    "(alert_id, channel, destination, obey_mute, trade_result, due_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        alert_id,
                        channel,
                        destination,
                        record.get("obey_mute", record["level"] != "urgent"),
                        record.get("trade_result", False),
                        record["created_at"],
                    ),
                )
            return alert_id

    def _insert_alert(self, record: dict[str, Any]) -> int:
        cursor = self.execute(
            "INSERT INTO alerts (created_at, level, symbol, advisory_id, plan_step, portfolio_id, "
            "event_group, title, body, deliveries) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["created_at"],
                record["level"],
                record.get("symbol"),
                record.get("advisory_id"),
                record.get("plan_step"),
                record.get("portfolio_id"),
                record.get("event_group"),
                record["title"],
                record["body"],
                json.dumps(record.get("deliveries", {}), ensure_ascii=False),
            ),
        )
        return int(cursor.lastrowid)

    def set_alert_deliveries(self, alert_id: int, deliveries: dict[str, str]) -> None:
        self.execute(
            "UPDATE alerts SET deliveries = ? WHERE id = ?",
            (json.dumps(deliveries, ensure_ascii=False), alert_id),
        )

    def due_deliveries(self, now: str, alert_id: int | None = None) -> list[dict[str, Any]]:
        return self.query(
            "SELECT * FROM alert_outbox WHERE due_at <= ? "
            + ("AND alert_id = ? " if alert_id is not None else "")
            + "ORDER BY due_at, alert_id LIMIT 32",
            (now, alert_id) if alert_id is not None else (now,),
        )

    def delivery_problems(self) -> list[dict[str, Any]]:
        return self.query(
            "SELECT alert_id, channel, status, attempts, title, level, "
            "json_extract(deliveries, '$.' || channel) AS reason "
            "FROM alert_outbox JOIN alerts ON alerts.id = alert_id "
            "WHERE status IN ('retry','unknown','refused','failed','blocked') "
            "ORDER BY level = 'urgent' DESC, alert_id DESC LIMIT 20"
        )

    def claim_delivery(self, alert_id: int, channel: str, attempts: int, now: str, *, manual: bool) -> bool:
        eligible = "status IN ('unknown','refused','failed','blocked')" if manual else "due_at <= ?"
        return bool(
            self.execute(
                "UPDATE alert_outbox SET status = 'sending', attempts = attempts + 1, due_at = NULL "
                "WHERE alert_id = ? AND channel = ? AND attempts = ? AND " + eligible,
                (alert_id, channel, attempts) if manual else (alert_id, channel, attempts, now),
            ).rowcount
        )

    def finish_delivery(
        self, alert_id: int, channel: str, attempts: int, status: str, reason: str, due: str | None = None
    ) -> bool:
        with self.transaction():
            if not self.execute(
                "UPDATE alert_outbox SET status = ?, due_at = ? "
                "WHERE alert_id = ? AND channel = ? AND attempts = ? AND status = 'sending'",
                (status, due, alert_id, channel, attempts),
            ).rowcount:
                return False
            self.execute(
                "UPDATE alerts SET deliveries = json_set(deliveries, ?, ?) WHERE id = ?",
                ("$." + channel, reason, alert_id),
            )
            return True

    def interrupted_deliveries(self) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM alert_outbox WHERE status = 'sending'")

    def delivery(self, alert_id: int, channel: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM alert_outbox WHERE alert_id = ? AND channel = ?", (alert_id, channel))

    def dismiss_delivery(self, alert_id: int, channel: str, attempts: int) -> bool:
        return bool(
            self.execute(
                "UPDATE alert_outbox SET status = 'dismissed' WHERE alert_id = ? AND channel = ? "
                "AND attempts = ? AND status IN ('unknown','refused','failed','blocked')",
                (alert_id, channel, attempts),
            ).rowcount
        )

    def alerts(self, *, limit: int = 50, offset: int = 0, unread_only: bool = False) -> list[dict[str, Any]]:
        where = "WHERE read_at IS NULL" if unread_only else ""
        return self.query(f"SELECT * FROM alerts {where} ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))

    def alert(self, alert_id: int) -> dict[str, Any] | None:
        """An alert opened from its notification, even after it has left the first page."""
        return self.one("SELECT * FROM alerts WHERE id = ?", (alert_id,))

    def unread_alerts(self) -> int:
        return int(self.scalar("SELECT COUNT(*) FROM alerts WHERE read_at IS NULL") or 0)

    def mark_alerts_read(self, alert_ids: list[int] | None = None, symbol: str = "") -> None:
        """Mark alerts as read: the ones named, or every unread one - about ``symbol`` only, if given."""
        now = iso(utcnow())
        if alert_ids is None:
            self.execute(
                "UPDATE alerts SET read_at = ? WHERE read_at IS NULL AND (? = '' OR symbol = ?)",
                (now, symbol, symbol),
            )
        elif alert_ids:
            marks = ",".join("?" * len(alert_ids))
            self.execute(
                f"UPDATE alerts SET read_at = ? WHERE read_at IS NULL AND id IN ({marks})", (now, *alert_ids)
            )

    def last_pushed_alert(self, symbol: str) -> dict[str, Any] | None:
        """Most recent alert for a symbol that actually left the building on some channel."""
        return self.one(
            # Both legacy dispatch and finish_delivery store the same exact success code.
            "SELECT * FROM alerts WHERE symbol = ? AND EXISTS ("
            "SELECT 1 FROM json_each(alerts.deliveries) WHERE key != 'held' AND value = 'ok') "
            "ORDER BY id DESC LIMIT 1",
            (symbol,),
        )

    # --- option history and activity log --------------------------------------------------

    def save_options_day(self, symbol: str, day: str, metrics: dict[str, Any], *, source: str = "") -> None:
        # Keep the old interface and its unlabelled rows separate for rollback.
        insert = (
            "INSERT INTO options_by_feed (source, symbol, day, atm_iv, expected_move_pct, "
            "put_call_volume, put_call_oi, skew) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (source, symbol, day) DO UPDATE SET "
            if source
            else "INSERT INTO options_history (symbol, day, atm_iv, expected_move_pct, put_call_volume, "
            "put_call_oi, skew) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (symbol, day) DO UPDATE SET "
        )
        self.execute(
            insert + "atm_iv = excluded.atm_iv, expected_move_pct = excluded.expected_move_pct, "
            "put_call_volume = excluded.put_call_volume, put_call_oi = excluded.put_call_oi, "
            "skew = excluded.skew",
            (
                *((source,) if source else ()),
                symbol,
                day,
                metrics.get("atm_iv"),
                metrics.get("expected_move_pct"),
                metrics.get("put_call_volume"),
                metrics.get("put_call_oi"),
                metrics.get("skew"),
            ),
        )

    def options_history(self, symbol: str, limit: int = 260, *, source: str = "") -> list[dict[str, Any]]:
        if source:
            rows = self.query(
                "SELECT * FROM options_by_feed WHERE source = ? AND symbol = ? ORDER BY day DESC LIMIT ?",
                (source, symbol, limit),
            )
            return rows[::-1]
        rows = self.query(
            "SELECT * FROM options_history WHERE symbol = ? ORDER BY day DESC LIMIT ?", (symbol, limit)
        )
        return rows[::-1]

    # --- background -------------------------------------------------------------------

    def background(self, symbol: str) -> dict[str, Any]:
        """The standing brief and the notes still in play, oldest first."""
        row = self.one("SELECT brief, updated_at FROM background WHERE symbol = ?", (symbol,))
        return {
            "brief": row["brief"] if row else "",
            "updated_at": row["updated_at"] if row else None,
            "notes": self.query(
                "SELECT id, created_at, date, kind, text, advisory_id FROM background_notes "
                "WHERE symbol = ? AND archived_at IS NULL ORDER BY id",
                (symbol,),
            ),
        }

    def archived_background_notes(self, symbol: str, limit: int = 200) -> list[dict[str, Any]]:
        """Notes a consolidation retired, newest first; they stay on file and can be restored."""
        return self.query(
            "SELECT id, created_at, date, kind, text, archived_at FROM background_notes "
            "WHERE symbol = ? AND archived_at IS NOT NULL ORDER BY archived_at DESC, id DESC LIMIT ?",
            (symbol, limit),
        )

    def consolidate_background(
        self, symbol: str, brief: str, retired: list[int], notes: list[dict[str, Any]]
    ) -> None:
        """Replace ``retired`` notes by their consolidation in one step. Nothing is deleted."""
        now = iso(utcnow())
        with self.transaction():
            self.execute(
                f"UPDATE background_notes SET archived_at = ? WHERE symbol = ? "
                f"AND id IN ({','.join('?' * len(retired))})",
                (now, symbol, *retired),
            )
            for note in notes:
                self.execute(
                    "INSERT INTO background_notes (symbol, created_at, date, kind, text) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (symbol, now, str(note.get("date") or "")[:10], note["kind"], note["text"]),
                )
            if brief.strip():
                self.set_background_brief(symbol, brief)

    def restore_background_note(self, symbol: str, note_id: int) -> None:
        self.execute(
            "UPDATE background_notes SET archived_at = NULL WHERE symbol = ? AND id = ?", (symbol, note_id)
        )

    def set_background_brief(self, symbol: str, brief: str) -> None:
        self.execute(
            "INSERT INTO background (symbol, brief, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(symbol) DO UPDATE SET brief = excluded.brief, updated_at = excluded.updated_at",
            (symbol, brief.strip(), iso(utcnow())),
        )

    def add_background_notes(
        self, symbol: str, notes: list[dict[str, Any]], advisory_id: int | None = None
    ) -> int:
        """Append notes, skipping any whose text is already on file; returns how many were new."""
        known = {
            row["text"] for row in self.query("SELECT text FROM background_notes WHERE symbol = ?", (symbol,))
        }
        added = 0
        for note in notes:
            text = " ".join(str(note.get("text") or "").split())
            if not text or text in known:
                continue
            known.add(text)
            added += 1
            self.execute(
                "INSERT INTO background_notes (symbol, created_at, date, kind, text, advisory_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (symbol, iso(utcnow()), str(note.get("date") or "")[:10], note["kind"], text, advisory_id),
            )
        return added

    def remove_background_note(self, symbol: str, note_id: int) -> None:
        self.execute("DELETE FROM background_notes WHERE symbol = ? AND id = ?", (symbol, note_id))

    # --- the plan's steps -------------------------------------------------------------

    def schedule_review(
        self,
        advisory_id: int,
        step_id: str,
        *,
        issuer: str,
        fiscal_period: str,
        review_at: datetime,
        requested: bool = False,
    ) -> bool:
        """Insert a durable, idempotent research request. A pin can take over an unstarted timer."""
        row = self.advisory(advisory_id)
        plan = ((row or {}).get("analysis") or {}).get("plan") or {}
        if not row or not any(e["id"] == step_id for e in plan.get("checkpoints", [])):
            raise ValueError("unknown review event")
        if review_at.tzinfo is None or not issuer:
            raise ValueError("review requires an issuer and a zoned time")
        due = iso(review_at)
        return bool(
            self.execute(
                "INSERT INTO checkpoint_reviews(advisory_id,step_id,symbol,issuer,fiscal_period,requested,"
                "review_at,next_check) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(advisory_id,step_id) DO UPDATE SET "
                "issuer=excluded.issuer,fiscal_period=excluded.fiscal_period,requested=1,review_at=excluded.review_at,"
                "next_check=excluded.next_check WHERE excluded.requested=1 "
                "AND requested=0 AND started_at IS NULL",
                (advisory_id, step_id, row["symbol"], issuer, fiscal_period, int(requested), due, due),
            ).rowcount
        )

    def later_disclosure(self, row: dict, published: datetime, due: datetime) -> bool:
        """Start a new window for a distinct disclosure. Preserve every prior reading."""
        if due < published:
            return False
        return bool(
            self.execute(
                "UPDATE checkpoint_reviews SET review_at=?,next_check=?,started_at=NULL,checked_at=NULL,"
                "status='waiting',attempts=0,failures=0,fingerprint='',review=NULL "
                "WHERE advisory_id=? AND step_id=? AND requested=0 AND next_check IS NULL "
                "AND status IN ('complete','expired','failed') AND checked_at=? AND checked_at<? "
                "AND (coalesce(json_extract(review,'$.verdict.answer'),'unclear')='unclear' "
                "OR (json_extract(review,'$.readings.quarter_checks') IS NOT NULL "
                "AND json_extract(review,'$.declined_at') IS NOT NULL))",
                (iso(due), iso(due), row["advisory_id"], row["step_id"], row["checked_at"], iso(published)),
            ).rowcount
        )

    def event_reviews(self, advisory_id: int) -> dict[str, dict]:
        return {
            r["step_id"]: r
            for r in self.query("SELECT * FROM checkpoint_reviews WHERE advisory_id=?", (advisory_id,))
        }

    def first_reading(self, row: dict) -> dict | None:
        """Evidence on file at the original check, excluding a pre-release lookup."""
        return self.one(
            "SELECT checked_at, review FROM checkpoint_readings WHERE advisory_id=? AND step_id=? "
            "AND checked_at>=? ORDER BY id LIMIT 1",
            (row["advisory_id"], row["step_id"], row["review_at"]),
        )

    def requested_reviews(self, symbol: str, target: int) -> list[dict]:
        return self.query(
            "SELECT * FROM checkpoint_reviews WHERE symbol=? AND requested=1 AND advisory_id!=? "
            "AND (next_check IS NOT NULL OR json_extract(review,'$.advisory_id')=?)",
            (symbol, target, target),
        )

    def next_reviews(self, through: datetime) -> list[dict]:
        return self.query(
            "SELECT * FROM checkpoint_reviews WHERE next_check<=? "
            "ORDER BY requested DESC,next_check,advisory_id,step_id",
            (iso(through),),
        )

    def wake_reviews(self, issuer: str, now: datetime) -> int:
        """A new publication can shorten a wait for evidence, never a release clock or lease."""
        at = iso(now)
        return self.execute(
            "UPDATE checkpoint_reviews SET next_check=? WHERE issuer=? AND status='waiting_evidence' "
            "AND review_at<=? AND next_check>? AND checked_at<=?",
            (at, issuer, at, at, iso(now - timedelta(seconds=5))),
        ).rowcount

    def keep_plan(self, row: dict, now: datetime, again: datetime | None) -> bool:
        """The reader declined this evidence. Keep the immutable reading and all orders intact."""
        changed = self.execute(
            "UPDATE checkpoint_reviews SET review=json_set(review,'$.declined_at',?),status=?,next_check=? "
            "WHERE advisory_id=? AND step_id=? AND status='complete' AND fingerprint=? "
            "AND json_extract(review,'$.applied')=0 AND json_extract(review,'$.declined_at') IS NULL",
            (
                iso(now),
                "waiting_evidence" if again else "complete",
                iso(again) if again else None,
                row["advisory_id"],
                row["step_id"],
                row["fingerprint"],
            ),
        ).rowcount
        if changed:
            self._plan_written(row["symbol"])
        return bool(changed)

    def recheck_correction(self, row: dict, now: datetime) -> bool:
        """Invalidate one unapproved finding. Its old evidence remains in checkpoint_readings."""
        return bool(
            self.execute(
                "UPDATE checkpoint_reviews SET status='retry',next_check=?,fingerprint='',review=NULL "
                "WHERE advisory_id=? AND step_id=? AND status='complete' AND fingerprint=? "
                "AND json_extract(review,'$.applied')=0 AND json_extract(review,'$.declined_at') IS NULL",
                (iso(now), row["advisory_id"], row["step_id"], row["fingerprint"]),
            ).rowcount
        )

    def claim_review(self, row: dict, now: datetime) -> bool:
        # One service process. An interrupted attempt recovers on the next lease, including after restart.
        return bool(
            self.execute(
                "UPDATE checkpoint_reviews SET started_at=coalesce(started_at,?),"
                "next_check=?,status='reading' "
                "WHERE advisory_id=? AND step_id=? AND next_check=? AND next_check<=?",
                (
                    iso(now),
                    iso(now + timedelta(minutes=5)),
                    row["advisory_id"],
                    row["step_id"],
                    row["next_check"],
                    iso(now),
                ),
            ).rowcount
        )

    def fail_review(self, row: dict, now: datetime, again: datetime | None) -> bool:
        """Only the holder of the active lease can fail a reading. Notification errors cannot undo it."""
        failed = self.execute(
            "UPDATE checkpoint_reviews SET checked_at=?,status=?,next_check=?,failures=failures+1 "
            "WHERE advisory_id=? AND step_id=? AND status='reading' AND next_check=?",
            (
                iso(now),
                "retry" if again else "failed",
                iso(again) if again else None,
                row["advisory_id"],
                row["step_id"],
                row["lease"],
            ),
        )
        self._plan_written(row["symbol"])
        return failed.rowcount == 1

    def record_review(
        self,
        row: dict,
        now: datetime,
        *,
        status: str,
        again: datetime | None = None,
        result: dict | None = None,
        fingerprint: str = "",
        observation: bool = False,
    ) -> bool:
        """A poll with no material change leaves the previous verdict and attempt count intact."""
        identity = (row["advisory_id"], row["step_id"])
        receipt = json.dumps(result, ensure_ascii=False) if result is not None else None
        with self.transaction():
            if observation:
                # The exact trade or exchange close has already arrived. Persist the new
                # timer and immutable evidence together. Do not replace an existing pin.
                if (
                    not result
                    or result.get("applied")
                    or not self.execute(
                        "INSERT OR IGNORE INTO checkpoint_reviews"
                        "(advisory_id,step_id,symbol,issuer,fiscal_period,requested,review_at,started_at)"
                        " VALUES(?,?,?,?,'',0,?,?)",
                        (*identity, row["symbol"], row["symbol"], iso(now), iso(now)),
                    ).rowcount
                ):
                    return False
            saved = self.execute(
                "UPDATE checkpoint_reviews SET checked_at=?,status=?,next_check=?,"
                "attempts=attempts+?,failures=0,"
                "fingerprint=coalesce(?,fingerprint),review=coalesce(?,review) "
                "WHERE advisory_id=? AND step_id=? AND (? IS NULL OR (status='reading' AND next_check=?))",
                (
                    iso(now),
                    status,
                    iso(again) if again else None,
                    int(receipt is not None and not (result or {}).get("awaiting_source")),
                    fingerprint or None,
                    receipt,
                    *identity,
                    row.get("lease"),
                    row.get("lease"),
                ),
            )
            if not saved.rowcount:
                return False
            if result and result.get("applied"):
                self._mark_step(
                    result["advisory_id"],
                    row["symbol"],
                    result["step_id"],
                    status="due",
                    due_at=row["review_at"],
                    told_at=iso(now),
                    verdict=result["verdict"],
                )
            if receipt:
                self.execute(
                    "INSERT INTO checkpoint_readings(advisory_id,step_id,checked_at,fingerprint,review) "
                    "VALUES(?,?,?,?,?)",
                    (*identity, iso(now), fingerprint, receipt),
                )
        self._plan_written(row["symbol"])
        return True

    def review_has_order(self, advisory_id: int, step_id: str | None = None) -> bool:
        return bool(
            self.scalar(
                "SELECT 1 FROM standing_orders WHERE advisory_id=? AND (? IS NULL OR step_id=?) AND "
                "((status='armed' AND expires_at>?) OR status IN "
                "('firing','unknown','awaiting_approval')) LIMIT 1",
                (advisory_id, step_id, step_id, iso(utcnow())),
            )
        )

    def armed_orders(self, symbol: str) -> int:
        """How many orders confirmed in advance for this stock are in service."""
        return self.scalar(
            "SELECT count(*) FROM standing_orders WHERE symbol=? AND status='armed' AND expires_at>?",
            (symbol, iso(utcnow())),
        )

    def remember_execution(
        self,
        advisory: dict,
        step_id: str,
        due_at: str,
        qty: float | None,
        event_ref: str | None,
        client: str | None,
    ) -> None:
        """A historical observation only. The planner and desk never act on these rows. A step an outcome
        calls for is observed once for as long as that outcome stands, however often it is said."""
        self.execute(
            "INSERT INTO execution_triggers(advisory_id,step_id,due_at,trigger_qty,plan_multiplier,"
            "plan_lots,event_ref,done_by) SELECT ?1,?2,?3,?4,?5,?6,?7,?8 WHERE NOT EXISTS ("
            "SELECT 1 FROM execution_triggers WHERE advisory_id=?1 AND step_id=?2 AND event_ref=?7 "
            "AND withdrawn_at IS NULL)",
            (
                advisory["id"],
                step_id,
                due_at,
                qty,
                advisory.get("plan_multiplier"),
                advisory.get("plan_lots"),
                event_ref,
                client,
            ),
        )

    def withdraw_executions(self, advisory_id: int, event_id: str, outcome: str | None) -> None:
        """The reader takes back how an event turned out, or names another outcome (``outcome``, None: it
        is open again). What the other outcomes called for was no trigger of the plan, unless an order
        went out for it or the reader has marked it done. The rows stay on file, so that the record of
        the step is not taken for one from before there were any."""
        self.execute(
            "UPDATE execution_triggers SET withdrawn_at=?1 WHERE advisory_id=?2 AND withdrawn_at IS NULL "
            "AND done_by IS NULL AND event_ref GLOB ?3||'.*' AND event_ref IS NOT ?3||'.'||?4 "
            "AND NOT EXISTS (SELECT 1 FROM plan_steps p WHERE p.advisory_id=?2 "
            "AND p.step_id=execution_triggers.step_id AND p.status='done')",
            (iso(utcnow()), advisory_id, event_id, outcome),
        )

    def execution_ledger(
        self, start: str, end: str, mode: str, account: dict, scope: str
    ) -> tuple[list[dict], list[dict]]:
        """Each observed trigger, plus retained pre-upgrade dates without inferred sizes."""
        triggers = self.query(
            "WITH observed AS ("
            "SELECT id,advisory_id,step_id,due_at,trigger_qty,plan_multiplier,plan_lots,event_ref,done_by "
            "FROM execution_triggers WHERE due_at>=? AND due_at<? AND withdrawn_at IS NULL UNION ALL "
            "SELECT NULL,p.advisory_id,p.step_id,p.due_at,NULL,NULL,NULL,NULL,p.done_by FROM plan_steps p "
            "WHERE p.due_at>=? AND p.due_at<? AND NOT EXISTS (SELECT 1 FROM execution_triggers e "
            "WHERE e.advisory_id=p.advisory_id AND e.step_id=p.step_id "
            "AND (e.due_at=p.due_at OR e.event_ref IS NOT NULL))) "
            "SELECT x.*,p.symbol,p.status,a.split_at,json_extract(a.analysis,'$.plan') AS analysis,"
            "EXISTS (SELECT 1 FROM standing_orders s WHERE s.symbol=p.symbol AND s.advisory_id=a.id "
            "AND s.account_id=? AND s.paper=? AND s.status='firing' AND "
            "(s.step_id=x.step_id OR s.step_id||'.'||s.branch=x.event_ref)) AS blocked,"
            "json_extract(a.context,'$.ticket') AS ticket "
            "FROM observed x JOIN plan_steps p USING(advisory_id,step_id) "
            "JOIN advisories a ON p.advisory_id=a.id AND p.symbol=a.symbol "
            "WHERE x.due_at>=a.created_at AND p.step_id GLOB '[bstr][0-9]*' "
            "AND json_extract(a.context,'$.data_mode')=? "
            "AND coalesce(json_extract(a.context,'$.share_scope'),'')=? "
            "ORDER BY x.due_at,x.advisory_id,x.step_id,x.id",
            (start, end, start, end, account.get("id"), account.get("paper"), mode, scope),
        )
        if not account.get("id") or account.get("paper") is None:
            return triggers, []
        params = (account["id"], int(account["paper"]), start, end)
        orders = self.query(
            "SELECT o.id,o.created_at,o.symbol,o.client_order_id,o.broker_order_id,o.status,o.request,"
            "s.advisory_id AS origin,s.step_id AS linked,s.branch,s.status AS standing_status,s.settled_at "
            "FROM orders o LEFT JOIN standing_orders s ON s.client_order_id=o.client_order_id "
            "AND s.account_id=o.account_id AND s.paper=o.paper AND s.symbol=o.symbol "
            "WHERE o.account_id=? AND o.paper=? AND o.created_at>=? AND o.created_at<? "
            "AND o.step_kind IS NULL AND o.client_order_id NOT GLOB 'day-*' "
            "AND NOT EXISTS (SELECT 1 FROM portfolio_children c "
            "WHERE c.client_order_id=o.client_order_id) ORDER BY o.id",
            params,
        )
        # A refusal can precede the desk's submission record. Keep the original standing ID distinct.
        orders.extend(
            self.query(
                "SELECT 'S'||s.id AS id,s.settled_at AS created_at,s.symbol,s.client_order_id,"
                "NULL AS broker_order_id,s.status,json_object('symbol',s.symbol,'side',json_extract(s.ticket,"
                "'$.side'),'qty',json_extract(s.ticket,'$.shares')) AS request,s.advisory_id AS origin,"
                "s.step_id AS linked,s.branch,s.status AS standing_status,s.settled_at "
                "FROM standing_orders s WHERE s.account_id=? AND s.paper=? "
                "AND s.settled_at>=? AND s.settled_at<? "
                "AND s.status IN ('failed','unknown','unfilled','awaiting_approval') "
                "AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.client_order_id=s.client_order_id)",
                params,
            )
        )
        return triggers, orders

    def plan_states(self, advisory_id: int) -> dict[str, dict[str, Any]]:
        """What has become of each step of one advisory's plan, by step id."""
        rows = self.query("SELECT * FROM plan_steps WHERE advisory_id = ?", (advisory_id,))
        return {row["step_id"]: row for row in rows}

    def open_position_checks(self, symbol: str | None = None) -> list[dict]:
        return self.query(
            "SELECT p.symbol, p.advisory_id, p.verdict FROM plan_steps p "
            "JOIN watchlist w ON w.symbol=p.symbol WHERE p.step_id GLOB 'v[0-9]*' AND p.status='due' "
            "AND p.verdict IS NOT NULL AND (? IS NULL OR p.symbol=?) "
            "AND p.advisory_id=(SELECT max(id) FROM advisories WHERE symbol=p.symbol)",
            (symbol, symbol),
        )

    def plan_stamp(self, symbol: str) -> int:
        """A number that moves on whenever the stock's plan may read differently: an advisory was
        written, a step marked, the stock put on the watchlist or taken off it - or an order
        confirmed in advance was put on file or taken off, anybody's, since which lines one waits
        for is part of the reading. It is kept in memory and costs nothing to ask for, so whoever
        holds a reading of the plan can tell that it is still good without reading the plan again."""
        return self._plan_stamps.get(symbol, 0) + self._standing_written

    def _plan_written(self, symbol: str) -> None:
        self._plan_stamps[symbol] = self._plan_stamps.get(symbol, 0) + 1

    @contextmanager
    def plan_changes(self, symbol: str) -> Iterator[Callable[..., None]]:
        """The source verdict and its steps commit together, also during startup recovery."""
        with self._lock:
            if self._conn.in_transaction:
                yield self._mark_step
            else:
                with self.transaction():
                    yield self._mark_step
            self._plan_written(symbol)

    def mark_step(self, advisory_id: int, symbol: str, step_id: str, **fields: Any) -> None:
        """Record something about a step; a field left out keeps what it had."""
        with self._lock:
            if self._conn.in_transaction:
                # An event verdict and all the plan steps it activates commit together.
                self._mark_step(advisory_id, symbol, step_id, **fields)
            else:
                with self.transaction():
                    self._mark_step(advisory_id, symbol, step_id, **fields)
        self._plan_written(symbol)

    def _mark_step(self, advisory_id: int, symbol: str, step_id: str, **fields: Any) -> None:
        columns = ("status", "due_at", "reminded_at", "told_at", "verdict", "settled_at", "done_by")
        given = {name: fields[name] for name in columns if name in fields}
        if "status" in given:
            given.setdefault("done_by", None)  # a reader's mark, even done again, takes precedence
        if isinstance(given.get("verdict"), dict):
            given["verdict"] = json.dumps(given["verdict"], ensure_ascii=False)
        self._conn.execute(
            "INSERT OR IGNORE INTO plan_steps (advisory_id, step_id, symbol, status) "
            "VALUES (?, ?, ?, 'waiting')",
            (advisory_id, step_id, symbol),
        )
        if given:
            self._conn.execute(
                f"UPDATE plan_steps SET {', '.join(f'{name} = ?' for name in given)} "
                "WHERE advisory_id = ? AND step_id = ?",
                (*given.values(), advisory_id, step_id),
            )

    def carry_plan_states(self, advisory_id: int, symbol: str, states: dict[str, dict[str, Any]]) -> None:
        """Give the steps of a new plan what had become of the same steps of the plan before it."""
        for step_id, state in states.items():
            self.mark_step(advisory_id, symbol, step_id, **state)

    # --- the reader's discussion with the analyst --------------------------------------

    def add_discussion(self, record: dict[str, Any]) -> int:
        cursor = self.execute(
            "INSERT INTO discussion (symbol, thread, advisory_id, created_at, role, kind, quote, text, "
            "status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["symbol"],
                record.get("thread", 1),
                record.get("advisory_id"),
                iso(utcnow()),
                record["role"],
                record["kind"],
                record.get("quote", ""),
                record.get("text", ""),
                record.get("status", "done"),
            ),
        )
        return int(cursor.lastrowid)

    def settle_discussion(
        self,
        message_id: int,
        *,
        status: str,
        text: str,
        verdict: dict[str, Any] | None = None,
        model: str = "",
    ) -> None:
        self.execute(
            "UPDATE discussion SET status = ?, text = ?, verdict = ?, model = ? WHERE id = ?",
            (status, text, json.dumps(verdict, ensure_ascii=False) if verdict else None, model, message_id),
        )

    def discussion(self, symbol: str, thread: int, limit: int = 60) -> list[dict[str, Any]]:
        """One conversation about a stock, oldest first."""
        rows = self.query(
            "SELECT * FROM discussion WHERE symbol = ? AND thread = ? ORDER BY id DESC LIMIT ?",
            (symbol, thread, limit),
        )
        return rows[::-1]

    def discussion_message(self, message_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM discussion WHERE id = ?", (message_id,))

    def discussion_threads(self, symbol: str) -> list[dict[str, Any]]:
        """The conversations there have been about a stock, newest first: when each began, and how."""
        return self.query(
            "SELECT d.thread, d.created_at, d.kind, d.quote, d.text, "
            "(SELECT COUNT(*) FROM discussion r WHERE r.symbol = d.symbol AND r.thread = d.thread "
            "AND r.role = 'reader') AS turns "
            "FROM discussion d "
            "WHERE d.id IN (SELECT MIN(id) FROM discussion WHERE symbol = ? GROUP BY thread) "
            "ORDER BY d.thread DESC",
            (symbol,),
        )

    def latest_discussion_thread(self, symbol: str) -> int:
        """The conversation about a stock that was last spoken in; 0 when there is none."""
        return int(
            self.scalar("SELECT thread FROM discussion WHERE symbol = ? ORDER BY id DESC LIMIT 1", (symbol,))
            or 0
        )

    def new_discussion_thread(self, symbol: str) -> int:
        """The number a conversation begun now about a stock goes by."""
        return int(
            self.scalar("SELECT COALESCE(MAX(thread), 0) + 1 FROM discussion WHERE symbol = ?", (symbol,))
        )

    def drop_discussion_thread(self, symbol: str, thread: int) -> None:
        self.execute("DELETE FROM discussion WHERE symbol = ? AND thread = ?", (symbol, thread))

    def drop_discussion_messages(self, message_ids: Iterable[int]) -> None:
        """Take some turns out of a conversation: what is still waiting its turn, and its answers."""
        for message_id in message_ids:
            self.execute("DELETE FROM discussion WHERE id = ?", (message_id,))

    def orphan_pending_discussion(self) -> None:
        """At start-up nobody is still thinking: an answer that was pending will never come."""
        self.execute(
            "UPDATE discussion SET status = 'failed', text = ? WHERE status = 'pending'",
            (wording.say("服务重启时这次回答被打断了，请再问一次。"),),
        )
        self.execute(
            "UPDATE discussion SET status = 'failed', text = ? WHERE status = 'queued'",
            (wording.say("服务重启时这条消息还在排队，没有回答，请再问一次。"),),
        )

    # --- the reader's conversations with the assistant ----------------------------------

    def add_assistant(
        self,
        thread: int,
        role: str,
        text: str = "",
        status: str = "done",
        work: dict[str, Any] | None = None,
    ) -> int:
        """One side's turn in a conversation. ``work`` is what came with it: for the reader, what
        they pinned to the question."""
        cursor = self.execute(
            "INSERT INTO assistant (thread, created_at, role, text, status, work) VALUES (?, ?, ?, ?, ?, ?)",
            (thread, iso(utcnow()), role, text, status, json.dumps(work or {}, ensure_ascii=False)),
        )
        return int(cursor.lastrowid)

    def settle_assistant(
        self, message_id: int, *, status: str, text: str, work: dict[str, Any] | None = None
    ) -> None:
        self.execute(
            "UPDATE assistant SET status = ?, text = ?, work = COALESCE(?, work) WHERE id = ?",
            (status, text, json.dumps(work, ensure_ascii=False) if work is not None else None, message_id),
        )

    def assistant_message(self, message_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM assistant WHERE id = ?", (message_id,))

    def assistant_question(self, answer_id: int) -> dict | None:
        """Questions in different threads can arrive interleaved."""
        return self.one(
            "SELECT q.role,q.text FROM assistant q JOIN assistant a ON a.thread=q.thread "
            "WHERE a.id=? AND q.id<a.id ORDER BY q.id DESC LIMIT 1",
            (answer_id,),
        )

    def assistant_thread(self, thread: int) -> list[dict[str, Any]]:
        """One conversation, oldest first."""
        return self.query("SELECT * FROM assistant WHERE thread = ? ORDER BY id", (thread,))

    def intraday_drafts(self) -> list[dict]:
        """Read the existing proposals; never promote a discussion, failed answer or replay to a watch."""
        rows = self.query(
            "SELECT thread, work FROM assistant WHERE role='assistant' AND status='done' "
            "AND json_array_length(work,'$.proposals') > 0 ORDER BY id DESC LIMIT 80"
        )
        return [
            {k: p[k] for k in ("id", "title", "reason", "study", "archive") if k in p}
            | {"thread": row["thread"]}
            for row in rows
            for p in row["work"]["proposals"]
            if p["kind"] in ("intraday", "intraday_history") and p["status"] == "open"
        ][:12]

    def assistant_threads(self, limit: int = 30) -> list[dict[str, Any]]:
        """The conversations there have been, newest first: when each began, and with what words."""
        return self.query(
            "SELECT a.thread, a.created_at, a.text, "
            "(SELECT COUNT(*) FROM assistant r WHERE r.thread = a.thread AND r.role = 'reader') AS turns "
            "FROM assistant a WHERE a.id IN (SELECT MIN(id) FROM assistant GROUP BY thread) "
            "ORDER BY a.thread DESC LIMIT ?",
            (limit,),
        )

    def latest_assistant_thread(self) -> int:
        return int(self.scalar("SELECT COALESCE(MAX(thread), 0) FROM assistant") or 0)

    def drop_assistant_thread(self, thread: int) -> None:
        self.execute("DELETE FROM assistant WHERE thread = ?", (thread,))

    def drop_assistant_messages(self, message_ids: Iterable[int]) -> None:
        """Take some turns out of a conversation: questions still waiting their turn, and their answers."""
        for message_id in message_ids:
            self.execute("DELETE FROM assistant WHERE id = ?", (message_id,))

    def orphan_pending_assistant(self) -> None:
        """At start-up nobody is still working on an answer: one that was pending will never come."""
        self.execute(
            "UPDATE assistant SET status = 'failed', text = ? WHERE status = 'pending'",
            (wording.say("服务重启时这次回答被打断了，请再问一次。"),),
        )
        self.execute(
            "UPDATE assistant SET status = 'failed', text = ? WHERE status = 'queued'",
            (wording.say("服务重启时这条消息还在排队，没有回答，请再问一次。"),),
        )

    # --- orders submitted by the reader -----------------------------------------------

    def _insert_order(self, record: dict[str, Any]) -> None:
        step = record.get("step") or {}  # an option order sent for a step of the plan
        self._conn.execute(
            "INSERT INTO orders (created_at, symbol, client_order_id, paper, account_id, request, "
            "status, step_kind, step_price) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            (
                iso(utcnow()),
                record["symbol"],
                record["client_order_id"],
                int(record["paper"]),
                record["account_id"],
                json.dumps(record["request"], ensure_ascii=False),
                step.get("kind"),
                step.get("price"),
            ),
        )

    def open_order(self, record: dict[str, Any]) -> bool:
        """Write an order down as ``pending`` before it is sent. False if this id is already on file.

        This one row is flushed to disk before the call returns: the order that follows it must be
        traceable even if the machine loses power a moment later.
        """
        with self._lock:
            self._conn.execute("PRAGMA synchronous=FULL")
            try:
                if self.portfolio_owner(record["symbol"]):
                    return False
                if ref := record.get("position_review"):
                    # Consume this one proposal together with the pending order. A second
                    # preview, even under a different confirmation id, cannot write another.
                    aid, sid, symbol = ref["advisory_id"], ref["step_id"], record["symbol"]
                    with self.transaction():
                        state = self.plan_states(aid).get(sid, {})
                        prev = state.get("verdict") or {}
                        if (
                            not self.watch(symbol)
                            or (self.latest_advisory(symbol) or {}).get("id") != aid
                            or state.get("status") != "due"
                            or state.get("symbol") != symbol
                            or prev.get("phase") != "ready"
                            or prev.get("token") != ref["token"]
                            or prev.get("client_order_id")
                        ):
                            return False
                        self._insert_order(record)
                        self._mark_step(
                            aid,
                            symbol,
                            sid,
                            verdict=prev
                            | {
                                "phase": "submitted",
                                "client_order_id": record["client_order_id"],
                            },
                        )
                    self._plan_written(symbol)
                else:
                    with self.transaction():
                        self._insert_order(record)
                        # Both sides of the send barrier survive together. A missing order
                        # after this transition is an inconsistent record, never proof of failure.
                        self.execute(
                            "UPDATE standing_orders SET notice='recorded' WHERE client_order_id=? "
                            "AND status='firing' AND notice='claimed'",
                            (record["client_order_id"],),
                        )
            except sqlite3.IntegrityError:
                return False
            finally:
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._standing_written += bool(
                record.get("step")
            )  # an option order now stands for a step of the plan
        return True

    def settle_order(
        self,
        client_order_id: str,
        status: str,
        *,
        broker_order_id: str | None = None,
        approval_id: str | None = None,
        detail: str = "",
        expected: str = "pending",
        summary: str = "",
    ) -> bool:
        """Record an answer only while the order is still in the state that was looked up."""
        with self._lock:
            alert = None
            approval = approval_id is not None or expected == "awaiting_approval"
            if approval:
                self._conn.execute("PRAGMA synchronous=FULL")
            try:
                with self.transaction():
                    cursor = self.execute(
                        "UPDATE orders SET status = ?, broker_order_id = COALESCE(?, broker_order_id), "
                        "approval_id = COALESCE(?, approval_id), detail = ?, updated_at = ? "
                        "WHERE client_order_id = ? AND status = ?",
                        (
                            status,
                            broker_order_id,
                            approval_id,
                            detail[:500],
                            iso(utcnow()),
                            client_order_id,
                            expected,
                        ),
                    )
                    if cursor.rowcount != 1:
                        return False
                    # What stands for a step may read differently now (an option order sent for one).
                    self._standing_written += 1
                    if status == "awaiting_approval" or expected in ("unknown", "awaiting_approval"):
                        order = self.order(client_order_id)
                        standing = self._sole_claim(client_order_id)
                        if standing and order and self._matches(standing, order):
                            if status == "awaiting_approval":
                                self.execute(
                                    "UPDATE standing_orders SET status=?, detail=?, settled_at=? "
                                    "WHERE id=? AND status IN ('firing','unknown')",
                                    (status, detail[:500], order["updated_at"], standing["id"]),
                                )
                            elif status in ("submitted", "rejected", "dismissed"):
                                placed = status == "submitted"
                                self.settle_standing_found(
                                    client_order_id,
                                    "fired" if placed else "failed",
                                    summary if placed else detail,
                                )
                            # A normal dispatch has its own richer plan alert. A later receipt
                            # gets its own stage even if it was found by opening the orders page.
                            if standing["status"] in ("unknown", "awaiting_approval"):
                                alert = self._standing_update(standing["id"], summary)
            finally:
                if approval:
                    self._conn.execute("PRAGMA synchronous=NORMAL")

        if alert and self.on_standing_alert:
            self.on_standing_alert(alert)
        return True

    def order(self, client_order_id: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM orders WHERE client_order_id = ?", (client_order_id,))

    def unresolved_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """Orders whose fate at the broker is not known: sent without an answer, or cut off mid-send."""
        return self.query(
            "SELECT * FROM orders WHERE status IN ('pending', 'unknown', 'awaiting_approval') "
            "AND (? IS NULL OR symbol = ?) ORDER BY id",
            (symbol, symbol),
        )

    def orphan_pending_orders(self) -> int:
        """At start-up nothing is in flight: an order still ``pending`` was cut off, its fate unknown."""
        cursor = self.execute(
            "UPDATE orders SET status = 'unknown', detail = ?, updated_at = ? WHERE status = 'pending'",
            (wording.say("服务在发送这笔订单时中断"), iso(utcnow())),
        )
        return cursor.rowcount

    def order_history(self, symbol: str = "", limit: int = 20) -> list[dict[str, Any]]:
        """What was sent from here, newest first: for one stock, or (no symbol) for all of them."""
        return self.query(
            "SELECT * FROM orders WHERE (? = '' OR symbol = ?) ORDER BY id DESC LIMIT ?",
            (symbol, symbol, limit),
        )

    def recent_submissions(self, symbol: str, account: dict, since: str) -> list[dict]:
        """All recent receipts for this account, independent of the history display limit."""
        return self.query(
            "SELECT client_order_id, broker_order_id, request FROM orders "
            "WHERE symbol=? AND account_id=? AND paper=? AND status='submitted' AND created_at>=?",
            (symbol, account["id"], int(account["paper"]), since),
        )

    def sold_since(self, symbol: str, account: dict, since: str) -> bool:
        """Whether a sale of the stock's shares was sent to this account from then on. One that was
        turned down was not, nor one the reader found never to have arrived."""
        return bool(
            self.query(
                "SELECT id FROM orders WHERE symbol=? AND account_id=? AND paper=? AND created_at>=? "
                "AND status NOT IN ('rejected','dismissed') AND json_extract(request,'$.side')='sell' "
                "AND json_extract(request,'$.legs') IS NULL LIMIT 1",
                (symbol, account["id"], int(account["paper"]), since),
            )
        )

    def receipt_candidates(self, advisory: dict, account: dict, limit: int) -> list[dict]:
        """Possible receipts, still to be matched to an exact step and verified at the broker."""
        return self.query(
            "SELECT o.*, s.step_id AS linked, s.advisory_id AS origin, s.exit_epoch AS epoch "
            "FROM orders o LEFT JOIN standing_orders s ON o.client_order_id=s.client_order_id "
            "WHERE o.symbol=? AND o.account_id=? AND o.paper=? AND o.created_at>=? "
            "AND o.status='submitted' AND (s.advisory_id=? OR s.id IS NULL) ORDER BY o.id DESC LIMIT ?",
            (
                advisory["symbol"],
                account["id"],
                int(account["paper"]),
                advisory["created_at"],
                advisory["id"],
                limit,
            ),
        )

    def orders_of(self, confirmation: str) -> list[dict[str, Any]]:
        """The orders one confirmation covered when it covered several: ``<confirmation>-1``, ``-2``, ..."""
        return self.query(
            "SELECT * FROM orders WHERE client_order_id LIKE ? ESCAPE '\\' ORDER BY id",
            (confirmation.replace("_", "\\_").replace("%", "\\%") + "-%",),
        )

    def option_uses(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """The option orders sent for a step of a plan that may still stand for it, oldest first:
        every one whose end is not on record (``end_option_use``). What each has come to is for
        ``uses.py`` to say, from the order's own state and the account as last read."""
        return self.query(
            "SELECT * FROM orders WHERE step_kind IS NOT NULL AND over_at IS NULL "
            "AND (? IS NULL OR symbol = ?) ORDER BY id",
            (symbol, symbol),
        )

    def hold_option_use(self, client_order_id: str) -> None:
        """The account was seen to hold what this order opened: from now on it stands for its step
        for as long as that is held, and no longer."""
        cursor = self.execute(
            "UPDATE orders SET held_at = ? WHERE client_order_id = ? AND held_at IS NULL",
            (iso(utcnow()), client_order_id),
        )
        self._standing_written += cursor.rowcount

    def option_activities_due(self, account: str, paper: bool, at: str) -> list[dict]:
        """Only expiries being followed, and only on their original account and mode.

        The cache holds a UTC retry time. The contract stays in the original order.
        """
        return self.query(
            "SELECT o.* FROM cache AS c JOIN orders AS o "
            "ON o.id = CAST(substr(c.key, length('expiry-follow:') + 1) AS INTEGER) "
            "WHERE c.key GLOB 'expiry-follow:*' AND c.value <= ? "
            "AND o.account_id = ? AND o.paper = ? AND o.over_at IS NOT NULL "
            "AND o.held_at IS NOT NULL AND o.status = 'submitted' ORDER BY c.fetched_at LIMIT 12",
            (json.dumps(at), account, paper),
        )

    def end_option_use(self, client_order_id: str) -> bool:
        """This order stands for its step no longer. False when that was on record already: each
        end is told once, whoever looked."""
        cursor = self.execute(
            "UPDATE orders SET over_at = ? WHERE client_order_id = ? AND step_kind IS NOT NULL "
            "AND over_at IS NULL",
            (iso(utcnow()), client_order_id),
        )
        self._standing_written += cursor.rowcount
        return cursor.rowcount == 1

    # --- orders confirmed in advance ---------------------------------------------------

    @staticmethod
    def equity_exit(row: dict[str, Any]) -> bool:
        ticket = row["ticket"]
        return ticket.get("side") == "sell" and "legs" not in ticket

    @staticmethod
    def exit_ended() -> str:
        return wording.say("券商持仓已确认没有这只股票的多头仓位，旧卖出预授权已失效。重新持有后须重新授权。")

    def exit_epoch(self, account_id: str, paper: bool, symbol: str) -> int:
        return int(
            self.scalar(
                "SELECT epoch FROM equity_lifetimes WHERE account_id = ? AND paper = ? AND symbol = ?",
                (account_id, int(paper), symbol),
            )
            or 0
        )

    def exit_current(self, row: dict[str, Any]) -> bool:
        if not self.equity_exit(row):
            return True
        life = self.one(
            "SELECT epoch, saw_flat FROM equity_lifetimes WHERE account_id = ? AND paper = ? AND symbol = ?",
            (row["account_id"], row["paper"], row["symbol"]),
        ) or {"epoch": 0, "saw_flat": False}
        # Existing confirmations carry no proof of having been given for a future entry.
        bound = row.get("exit_epoch")
        return not life["saw_flat"] if bound is None else bound == life["epoch"]

    def _retire_due_sales(self, symbol: str, account_id: str, paper: bool) -> None:
        """Inside the close transaction: price lines can be reached anew, an event that already
        happened cannot. The post-submit refresh can see a flat position before the planner
        records the receipt. Leave that exact step for the receipt, never infer its fill."""
        updated = self.execute(
            "UPDATE plan_steps SET done_by=NULL, "
            "status = CASE WHEN step_id LIKE 'r%' THEN 'skipped' ELSE 'waiting' END, "
            "settled_at = CASE WHEN step_id LIKE 'r%' THEN ? ELSE NULL END, due_at=NULL, told_at=NULL, "
            "verdict = CASE WHEN step_id LIKE 's%' THEN json_object('spoke',json('true')) "
            "WHEN step_id LIKE 'r%' THEN json_object('flat',json('true')) ELSE NULL END "
            "WHERE advisory_id=(SELECT max(id) FROM advisories WHERE symbol=?) AND status='due' "
            "AND substr(step_id,1,1) IN ('s','t','r') "
            "AND NOT EXISTS (SELECT 1 FROM standing_orders s JOIN orders o USING(client_order_id) "
            "WHERE s.advisory_id=plan_steps.advisory_id AND s.step_id=plan_steps.step_id "
            "AND s.account_id=? AND s.paper=? AND s.status='firing' AND s.branch='due' "
            "AND s.symbol=o.symbol AND s.account_id=o.account_id AND s.paper=o.paper "
            "AND o.status='submitted' AND o.broker_order_id IS NOT NULL)",
            (iso(utcnow()), symbol, account_id, int(paper)),
        )
        if updated.rowcount:
            self._plan_written(symbol)

    def observe_equities(self, account_id: str, paper: bool, longs: set[str]) -> list[dict[str, Any]]:
        """One complete, successful broker snapshot. Only local, unsent equity sale confirmations
        end here. Already claimed ones keep their status and are checked by their owner before dispatch."""
        key = (account_id, int(paper))
        alerts = []
        with self.transaction():
            lives = {
                r["symbol"]: r
                for r in self.query("SELECT * FROM equity_lifetimes WHERE account_id = ? AND paper = ?", key)
            }
            active = self.query(
                "SELECT * FROM standing_orders WHERE account_id = ? AND paper = ? "
                "AND status IN ('armed','firing') AND json_extract(ticket, '$.side') = 'sell' "
                "AND json_type(ticket, '$.legs') IS NULL",
                key,
            )
            legacy = {r["symbol"] for r in active if r["exit_epoch"] is None}
            # On the first complete reading a pre-upgrade plan can already owe a sale, even if
            # none was authorized. Make that first known-flat snapshot a boundary for its tasks.
            new_watches = {r["symbol"] for r in self.query("SELECT symbol FROM watchlist")} - lives.keys()
            candidates = (
                longs
                | new_watches
                | {r["symbol"] for r in active}
                | {s for s, r in lives.items() if r["held"]}
            )
            for symbol in candidates:
                life = lives.get(symbol)
                held = symbol in longs
                if life and bool(life["held"]) == held:
                    continue
                epoch = (life["epoch"] if life else 0) + int(
                    not held and (bool(life and life["held"]) or (not life and symbol in legacy))
                )
                if not held:
                    self._retire_due_sales(symbol, account_id, paper)
                saw_flat = not held or bool(life and life["saw_flat"])
                self.execute(
                    "INSERT INTO equity_lifetimes (account_id,paper,symbol,held,epoch,saw_flat) "
                    "VALUES (?,?,?,?,?,?) ON CONFLICT(account_id,paper,symbol) DO UPDATE SET "
                    "held=excluded.held, epoch=excluded.epoch, saw_flat=excluded.saw_flat",
                    (*key, symbol, int(held), epoch, int(saw_flat)),
                )
            for row in active:
                if row["status"] != "armed" or self.exit_current(row):
                    continue
                reason = self.exit_ended()
                self.settle_standing(row["id"], "void", reason, exit_reason="position_closed")
                note = dict(
                    level="urgent",
                    symbol=row["symbol"],
                    advisory_id=row["advisory_id"],
                    title=wording.say("{symbol}｜旧仓位的卖出预授权已失效", symbol=row["symbol"]),
                    body=row["condition"] + "：" + reason,
                )
                alert_id = self.add_alert(note | {"created_at": iso(utcnow())})
                alerts.append(note | {"alert_id": alert_id})
        return alerts

    def add_standing(self, record: dict[str, Any]) -> int:
        cursor = self.execute(
            "INSERT INTO standing_orders (created_at, symbol, advisory_id, step_id, branch, account_id, "
            "paper, ticket, condition, expires_at, exit_epoch, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'armed')",
            (
                iso(utcnow()),
                record["symbol"],
                record["advisory_id"],
                record["step_id"],
                record["branch"],
                record["account_id"],
                int(record["paper"]),
                json.dumps(record["ticket"], ensure_ascii=False),
                record["condition"],
                record["expires_at"],
                record.get("exit_epoch"),
            ),
        )
        self._standing_written += 1
        return int(cursor.lastrowid)

    def committed_plan_buys(self, advisory_id: int) -> list[dict[str, Any]]:
        """The live standing buy confirmations, independent of the dashboard history limit."""
        return self.query(
            "SELECT step_id, branch, json_extract(ticket, '$.shares') AS shares "
            "FROM standing_orders WHERE advisory_id = ? "
            "AND json_extract(ticket, '$.side') = 'buy' AND ((status = 'armed' AND expires_at > ?) "
            "OR status IN ('firing', 'awaiting_approval', 'unknown'))",
            (advisory_id, iso(utcnow())),
        )

    def standing(self, symbol: str, limit: int = 30) -> list[dict[str, Any]]:
        """Standing orders for one stock, newest first; those past their date are marked expired first.

        The latest ``limit`` of them, and every one still in service however old: an order that goes
        on from plan to plan may have been confirmed more than a page of history ago.
        """
        expired = self.execute(
            "UPDATE standing_orders SET status = 'expired', detail = ?, settled_at = ? "
            "WHERE status = 'armed' AND expires_at <= ?",
            (wording.say("到期未触发"), iso(utcnow()), iso(utcnow())),
        )
        self._standing_written += expired.rowcount
        return self.query(
            "SELECT * FROM standing_orders WHERE symbol = ? AND "
            "(status IN ('armed','unknown','awaiting_approval','firing') OR id IN "
            "(SELECT id FROM standing_orders WHERE symbol = ? ORDER BY id DESC LIMIT ?)) ORDER BY id DESC",
            (symbol, symbol, limit),
        )

    def lapse_checkpoint_orders(
        self, advisory: dict, point: dict, due: datetime, *, late: bool = False
    ) -> bool:
        """Report unclaimed event orders that missed their clock together, once. An ordinary
        read of standing() may already have marked a confirmation expired during downtime."""
        aid, step, symbol = advisory["id"], point["id"], advisory["symbol"]
        now = iso(utcnow())
        expired = wording.say("到期未触发")
        missed = wording.say("已超过事件判断时间，预授权作废。")
        with self.transaction():
            count = self._conn.execute(
                "UPDATE standing_orders SET "
                "status=CASE WHEN expires_at<=:now THEN 'expired' ELSE 'void' END, "
                "detail=CASE WHEN expires_at<=:now THEN :expired ELSE :missed END, "
                "settled_at=COALESCE(settled_at,:now), "
                "notice=CASE WHEN expires_at<=:now THEN 'expired' ELSE 'void' END "
                "WHERE symbol=:symbol AND advisory_id=:aid AND step_id=:step AND watch_id IS NULL "
                "AND client_order_id IS NULL AND notice IS NULL AND ((status='armed' AND :late) "
                "OR (status IN ('armed','expired') AND expires_at BETWEEN :due AND :now))",
                dict(
                    now=now,
                    expired=expired,
                    missed=missed,
                    aid=aid,
                    step=step,
                    late=late,
                    due=iso(due),
                    symbol=symbol,
                ),
            ).rowcount
            if not count:
                return False
            if late:
                self._mark_step(aid, symbol, step, status="due", due_at=now, told_at=now, verdict={})
            alert = dict(
                symbol=symbol,
                advisory_id=aid,
                plan_step=step,
                level="urgent",
                title=wording.say("{symbol}｜“{what}”的预授权已失效", symbol=symbol, what=point["what"]),
                body=wording.say(
                    "已超过事件判断时间，{count} 笔预授权订单没有提交。请核实事件结果，如需下单请另行确认。",
                    count=count,
                )
                if late
                else wording.say(
                    "有 {count} 笔预授权已到期，订单没有提交。如需下单请另行确认。", count=count
                ),
            )
            ident = self.add_alert(alert | {"created_at": now})
        self._standing_written += count
        if late:
            self._plan_written(symbol)
        if self.on_standing_alert:
            self.on_standing_alert(alert | {"alert_id": ident})
        return True

    def last_submission_status(self, symbol: str, advisory_id: int, step_id: str) -> str | None:
        row = self.one(
            "SELECT status FROM standing_orders WHERE advisory_id=? AND step_id=? "
            "AND symbol=? AND client_order_id IS NOT NULL ORDER BY id DESC LIMIT 1",
            (advisory_id, step_id, symbol),
        )
        return row["status"] if row else None

    def standing_order(self, standing_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM standing_orders WHERE id = ?", (standing_id,))

    def claim_standing(self, standing_id: int, client_order_id: str | None = None) -> bool:
        """Take an armed standing order and bind its sole attempt before any send."""
        cursor = self.execute(
            "UPDATE standing_orders SET status = 'firing', notice = 'claimed', client_order_id = ? "
            "WHERE id = ? AND status = 'armed'",
            (client_order_id, standing_id),
        )
        self._standing_written += cursor.rowcount
        return cursor.rowcount == 1

    def release_standing(self, standing_id: int, client_order_id: str) -> bool:
        """Put a standing order back in service as it was: it was claimed, and it turned out not to be
        its moment before anything was written down or sent for it."""
        cursor = self.execute(
            "UPDATE standing_orders SET status = 'armed', notice = NULL, client_order_id = NULL "
            "WHERE id = ? AND status = 'firing' AND client_order_id = ?",
            (standing_id, client_order_id),
        )
        self._standing_written += cursor.rowcount
        return cursor.rowcount == 1

    def settle_standing(
        self,
        standing_id: int,
        status: str,
        detail: str = "",
        client_order_id: str | None = None,
        *,
        exit_reason: str | None = None,
    ) -> None:
        self.execute(
            "UPDATE standing_orders SET status = ?, detail = ?, exit_reason = ?, "
            "client_order_id = COALESCE(?, client_order_id), settled_at = ? WHERE id = ? "
            "AND (status='armed' OR (status='firing' AND (? IS NULL OR client_order_id = ?)))",
            (
                status,
                detail[:500],
                exit_reason,
                client_order_id,
                iso(utcnow()),
                standing_id,
                client_order_id,
                client_order_id,
            ),
        )
        self._standing_written += 1

    def _sole_claim(self, key: str) -> dict | None:
        rows = self.query("SELECT * FROM standing_orders WHERE client_order_id=?", (key,))
        return rows[0] if key and len(rows) == 1 else None

    @staticmethod
    def _matches(row: dict, order: dict) -> bool:
        request = order["request"]
        return (
            isinstance(request, dict)
            and all(row[k] == order[k] for k in ("client_order_id", "account_id", "paper", "symbol"))
            and request.get("client_order_id") == row["client_order_id"]
            and request.get("symbol", request.get("underlying")) == row["symbol"]
            and ("legs" in request) == ("legs" in row["ticket"])
            and request.get("side") == row["ticket"].get("side")
        )

    def standing_blocked(self, symbol: str) -> bool:
        """Includes legacy claims that cannot be traced to any order, even in another account."""
        return bool(
            self.scalar(
                "SELECT 1 FROM standing_orders WHERE symbol=? "
                "AND status IN ('unknown','awaiting_approval') LIMIT 1",
                (symbol,),
            )
        )

    def unpaired_standing(self, symbol: str) -> list[dict]:
        """A missing or ambiguous receipt cannot be handled by the ordinary orders list."""
        return [
            row
            for row in self.query(
                "SELECT * FROM standing_orders WHERE symbol=? "
                "AND status IN ('unknown','awaiting_approval') ORDER BY id",
                (symbol,),
            )
            if not self.original_order(row)
        ]

    def isolated_attempt(self, row: dict) -> bool:
        key = row["client_order_id"]
        return bool(
            key
            and self._sole_claim(key) == row
            and not self.portfolio_child(key)
            and not self.scalar(
                "SELECT 1 FROM orders WHERE ? IN (client_order_id,approval_id,broker_order_id) LIMIT 1",
                (key,),
            )
            and not self.scalar("SELECT 1 FROM standing_orders WHERE correction_id=? LIMIT 1", (key,))
        )

    def record_missing_receipt(self, row: dict, *, found: bool, detail: str) -> bool:
        """Bind the reader's decision to the exact row checked. A positive lookup rules out
        non-delivery permanently, even if the broker later drops it from order history."""
        with self.transaction():
            if (
                row["status"] != "unknown"
                or row["notice"] not in (None, "unknown")
                or not self.isolated_attempt(row)
            ):
                return False
            if found:
                self.execute(
                    "UPDATE standing_orders SET notice='lookup_found', detail=? WHERE id=?",
                    (detail, row["id"]),
                )
                return True
            self.execute(
                "UPDATE standing_orders SET status='failed', detail=?, settled_at=? WHERE id=?",
                (detail, iso(utcnow()), row["id"]),
            )
            alert = self._standing_update(row["id"], "")
        self._standing_written += 1
        if alert and self.on_standing_alert:
            self.on_standing_alert(alert)
        return True

    def sent_standing(self, key: str | None = None) -> list[dict]:
        """All unfinished attempts, including an approval's alternative stream identity."""
        return self.query(
            "SELECT s.*, o.approval_id, o.broker_order_id FROM standing_orders s "
            "JOIN orders o ON o.client_order_id=s.client_order_id "
            "WHERE s.status IN ('fired','unknown','awaiting_approval') "
            "AND (? IS NULL OR ? IN (s.client_order_id, o.approval_id, o.broker_order_id)) ORDER BY s.id",
            (key, key),
        )

    def original_order(self, row: dict) -> dict | None:
        key = row["client_order_id"]
        order = self.order(key)
        if order and self._sole_claim(key) and self._matches(row, order):
            if order["status"] == ("submitted" if row["status"] == "fired" else row["status"]):
                return order
        return None

    def conclude_standing(self, end: dict, detail: str) -> bool:
        """Persist the original summary, submission time and exact quantities with the terminal state."""
        sent = end["standing"]
        receipt = {k: v for k, v in end.items() if k != "standing"}
        receipt.update(summary=sent["detail"], sent_at=sent["settled_at"])
        cursor = self.execute(
            "UPDATE standing_orders SET status=?, detail=?, settled_at=?, pending_end=? "
            "WHERE id=? AND status='fired' AND client_order_id=?",
            (
                end["outcome"],
                detail[:500],
                iso(utcnow()),
                json.dumps(receipt, ensure_ascii=False),
                sent["id"],
                sent["client_order_id"],
            ),
        )
        self._standing_written += cursor.rowcount
        return cursor.rowcount == 1

    def standing_ends(self) -> list[dict]:
        return self.query("SELECT * FROM standing_orders WHERE pending_end IS NOT NULL ORDER BY id")

    @contextmanager
    def applying_end(self, row: dict) -> Iterator[bool]:
        """Take this receipt once. A failure rolls back the step, option use and alert together."""
        with self.transaction():
            taken = self.execute(
                "UPDATE standing_orders SET pending_end=NULL WHERE id=? AND client_order_id=? "
                "AND status=? AND pending_end IS NOT NULL",
                (row["id"], row["client_order_id"], row["status"]),
            ).rowcount
            yield bool(taken)
        if taken:
            self._plan_written(row["symbol"])

    def settle_standing_found(self, client_order_id: str, status: str, detail: str) -> bool:
        """What became of the order sent for a standing order is known after all. Nobody had
        answered when it went out; it has since been found at the broker (``fired``: from here on
        it is followed to its end like any other) or was never placed there (``failed``). False
        where no standing order was waiting to hear of this order."""
        cursor = self.execute(
            "UPDATE standing_orders SET status = ?, detail = ?, settled_at = ? "
            "WHERE client_order_id = ? AND status IN ('unknown','awaiting_approval')",
            (status, detail[:500], iso(utcnow()), client_order_id),
        )
        self._standing_written += cursor.rowcount
        return cursor.rowcount == 1

    def end_standing(
        self,
        symbol: str | None,
        status: str,
        detail: str,
        *,
        advisory_id: int | None = None,
        step_id: str = "",
    ) -> int:
        """Take armed standing orders out of service: for one step, one stock, or (``symbol`` None) all."""
        cursor = self.execute(
            "UPDATE standing_orders SET status = ?, detail = ?, settled_at = ? WHERE status = 'armed' "
            "AND (? IS NULL OR symbol = ?) AND (? IS NULL OR advisory_id = ?) AND (? = '' OR step_id = ?)",
            (status, detail, iso(utcnow()), symbol, symbol, advisory_id, advisory_id, step_id, step_id),
        )
        self._standing_written += cursor.rowcount
        return cursor.rowcount

    def add_standing_alert(self, standing_id: int, record: dict) -> int:
        """The regular plan alert and its acknowledgement are a single write."""
        with self.transaction():
            self.execute("UPDATE standing_orders SET notice=status WHERE id=?", (standing_id,))
            return self.add_alert(record)

    def _standing_update(self, standing_id: int, summary: str) -> dict | None:
        """Inside the receipt transaction. A claim never repeats, its stages only move forward."""
        row = self.standing_order(standing_id)
        if not row or row["notice"] == row["status"]:
            return None
        status, symbol = row["status"], row["symbol"]
        if status == "fired":
            message = wording.say("已核实原订单已提交，成交情况请看券商回执。请勿重复下单。")
        elif status == "failed":
            message = wording.say(
                "原订单未提交，预授权已用掉。仍需下单请重新确认。{reason}", reason=row["detail"]
            )
        elif status == "awaiting_approval":
            message = wording.say("请在券商 App 核对原审批。同一股票的新订单已暂停，请勿重复提交。")
        elif status == "unknown":
            message = wording.say(
                "原订单结果未知，同一股票的新订单已暂停。请到原券商账户核实，切勿重复下单。"
            )
        else:
            return None
        if not summary and not row["watch_id"]:
            with suppress(KeyError, TypeError, ValueError):
                summary = describe_standing(row["ticket"], stop=row["step_id"].startswith("s"))
        alert = dict(
            level="urgent",
            symbol=symbol,
            advisory_id=row["advisory_id"],
            plan_step=row["step_id"],
            title=wording.say("{symbol}｜预授权订单核对结果", symbol=symbol),
            body=wording.say(
                "预授权 #{number} · {condition}。{order}。{result}",
                number=standing_id,
                condition=row["condition"],
                order=summary or row["step_id"],
                result=message,
            ),
        )
        if row["watch_id"]:
            alert["body"] += "\n" + wording.say("请对照原公告核实当前计划中的事件结果。")
        self.execute("UPDATE standing_orders SET notice=status WHERE id=?", (standing_id,))
        return alert | {"alert_id": self.add_alert(alert | {"created_at": iso(utcnow())})}

    def orphan_firing_standing(self, describe: Callable[[dict], str] | None = None) -> int:
        """Startup only. A current, unique claim predates the FULL pending write. An absent
        row proves nothing for legacy claims. Never infer a fill, release a claim or send."""
        alerts = []
        with self.transaction():
            count = self.orphan_pending_orders()
            for row in self.query(
                "SELECT * FROM standing_orders WHERE status IN ('firing','unknown','awaiting_approval') "
                "OR (notice IN ('claimed','recorded') AND status IN ('fired','failed')) ORDER BY id"
            ):
                key = row["client_order_id"]
                unique = bool(key and key.strip() and self._sole_claim(key))
                order = self.order(key) if unique else None
                status, detail, when = row["status"], row["detail"], row["settled_at"]
                summary = ""
                if status == "firing":
                    count += 1
                if status == "unknown" and row["notice"] == "awaiting_approval":
                    status = "awaiting_approval"
                if status in ("firing", "fired"):
                    status, detail, when = "unknown", wording.say("服务在提交这笔订单时中断"), iso(utcnow())
                if unique and not order and row["notice"] == "claimed" and row["status"] == "firing":
                    status, detail = "failed", wording.say("服务在提交这笔订单前中断，订单没有发出")
                if order and not self._matches(row, order):
                    order = None
                if order and describe:
                    try:
                        summary = describe(order["request"])
                    except (KeyError, TypeError, ValueError):
                        order = None  # incomplete records cannot establish the original terms
                if order:
                    if order["status"] == "submitted" and order["broker_order_id"]:
                        status, detail = "fired", summary or order["detail"]
                    elif order["status"] in ("rejected", "dismissed"):
                        status, detail = "failed", order["detail"]
                    elif order["status"] == "awaiting_approval" and order["approval_id"]:
                        status, detail = "awaiting_approval", order["detail"]
                    when = order["updated_at"] or order["created_at"]
                if status != row["status"]:
                    self.execute(
                        "UPDATE standing_orders SET status=?, detail=?, settled_at=? "
                        "WHERE id=? AND status=? AND client_order_id IS ?",
                        (status, detail, when, row["id"], row["status"], key),
                    )
                    self._standing_written += 1
                if (
                    row["watch_id"]
                    and order
                    and (
                        row["notice"] in ("claimed", "recorded")
                        or (row["notice"] is None and row["status"] == "firing")
                    )
                ):
                    self._recover_handoff(row, order)
                if status == "unknown" and row["notice"] == "lookup_found":
                    continue
                if alert := self._standing_update(row["id"], summary):
                    alerts.append(alert)
        if self.on_standing_alert:
            for alert in alerts:
                self.on_standing_alert(alert)
        return count

    def settle_watch_orders(self) -> int:
        """Only the exact original document order can release its correction."""
        changed = 0
        for row in self.query(
            "SELECT * FROM standing_orders WHERE status='unknown' AND watch_id IS NOT NULL"
        ):
            key = row["client_order_id"]
            order = self.order(key)
            if (
                order
                and order["status"] == "submitted"
                and self._sole_claim(key)
                and self._matches(row, order)
            ):
                changed += self.settle_standing_found(key, "fired", order["detail"])
        return changed

    # Discovery is independent of every order table. A stopped plan monitor is a tombstone:
    # an automatic scan cannot recreate what the reader already declined.
    def monitors(self, *, include_paused=False) -> list[dict]:
        return self.query(
            "SELECT * FROM event_monitors WHERE (status='active' OR (? AND status='paused')) "
            "AND expires_at>? ORDER BY id",
            (include_paused, iso(utcnow())),
        )

    def monitor(self, ident: str) -> dict | None:
        return self.one("SELECT * FROM event_monitors WHERE id=?", (ident,))

    def save_monitor(self, ident: str, spec: dict, revision: int, *, automatic=False) -> bool:
        at = iso(utcnow())
        params = (
            spec["symbol"],
            spec["advisory_id"],
            spec["event_id"],
            at,
            spec["expires_at"],
            json.dumps(spec, ensure_ascii=False),
            int(automatic),
        )
        if revision:
            return (
                self.execute(
                    "UPDATE event_monitors SET symbol=?,advisory_id=?,event_id=?,changed_at=?,expires_at=?,"
                    "spec=?,automatic=?,status='active',revision=revision+1,health='{}' "
                    "WHERE id=? AND revision=? "
                    "AND status IN ('active','paused')",
                    (*params, ident, revision),
                ).rowcount
                == 1
            )
        return (
            self.execute(
                "INSERT OR IGNORE INTO event_monitors(symbol,advisory_id,event_id,changed_at,expires_at,"
                "spec,automatic,id,created_at,revision,status) VALUES(?,?,?,?,?,?,?,?,?,1,'active')",
                (*params, ident, at),
            ).rowcount
            == 1
        )

    def reword_monitor(self, row: dict, query: str, feed_query: str) -> None:
        """Give an automatic monitor a better query, and keep the words that feeds are held against. What
        it has found is on file under its revision and read from ``changed_at`` on, so both stay as they
        are."""
        spec = row["spec"]
        before = spec["recipe"]["query"]
        if (before, spec.get("feed_query") or before) == (query, feed_query):
            return
        self.execute(
            "UPDATE event_monitors SET spec=json_set(spec,'$.recipe.query',?,'$.feed_query',?) "
            "WHERE id=? AND revision=? AND automatic=1 AND status='active'",
            (query, feed_query, row["id"], row["revision"]),
        )

    def monitor_status(self, ident: str, revision: int, status: str) -> bool:
        if status not in {"active", "paused", "ended"}:
            raise ValueError(status)
        return (
            self.execute(
                "UPDATE event_monitors SET status=?,revision=revision+1,changed_at=?,health='{}' "
                "WHERE id=? AND revision=? AND status!='ended' AND expires_at>?",
                (status, iso(utcnow()), ident, revision, iso(utcnow())),
            ).rowcount
            == 1
        )

    def monitor_health(self, row: dict, source: str, health: dict) -> None:
        self.execute(
            "UPDATE event_monitors SET health=json_set(health,?,json(?)) "
            "WHERE id=? AND revision=? AND status='active'",
            ("$." + source, json.dumps(health), row["id"], row["revision"]),
        )

    def notice_seen(self, source, key, published, detected, judged=None, *, symbols=()):
        # An observer must never interrupt a signed check. A missing timestamp stays missing.
        if source not in notice_timing.SOURCES or not key:
            return
        try:
            at = notice_timing.timestamp(published)
            seen = notice_timing.timestamp(detected)
            if not seen:
                return
            document = hashlib.sha256(key.encode()).hexdigest()
            if judged:
                # A late judgment alone cannot reconstruct when this installation saw a notice.
                self.execute(
                    "UPDATE notice_timings SET judged_at=? WHERE source=? AND document=? "
                    "AND judged_at IS NULL AND detected_at<=?",
                    (judged, source, document, judged),
                )
                return
            published = iso(at) if at and at <= seen else None
            backlog = bool(published and published < self._opened_at)
            # A document counts once. One stock already watched at publication suffices.
            # Market-wide monitors have no watchlist membership to check.
            names = set(filter(None, symbols))
            missing = False
            if published and (
                names or source in ("sec", "ir", "exhibit", "sec_filing", "sec_event", "rtpr_wire")
            ):
                added = [notice_timing.timestamp((self.watch(name) or {}).get("added_at")) for name in names]
                known = [stamp for stamp in added if stamp]
                if not known or min(known) > at:
                    backlog = True
                    missing = not known or len(known) != len(names)
            self.execute(
                "INSERT OR IGNORE INTO notice_timings "
                "(source,document,published_at,detected_at,judged_at,backlog,missing_added) "
                "VALUES(?,?,?,?,NULL,?,?)",
                (source, document, published, iso(seen), int(backlog), int(missing)),
            )
        except Exception:
            log.warning("Notice timing unavailable")

    def notice_report(self, now: datetime) -> dict:
        # Current New York week and seven preceding weeks.
        since = notice_timing.monday(now) - timedelta(weeks=7)
        rows = self.query(
            "SELECT source,published_at,detected_at,judged_at,backlog,missing_added "
            "FROM notice_timings WHERE detected_at>=?",
            (iso(datetime.combine(since, datetime.min.time(), notice_timing.MARKET_TZ)),),
        )
        return notice_timing.weekly(rows, now)

    def observe_event(
        self,
        row: dict,
        source: str,
        key: str,
        title: str,
        state: str,
        *,
        published_at: str | None = None,
        url: str = "",
        news_id: int | None = None,
        result: str = "",
    ) -> bool:
        now = iso(utcnow())
        return (
            self.execute(
                "INSERT OR IGNORE INTO event_observations(monitor_id,revision,source,doc_key,at,published_at,"
                "title,url,state,news_id,result,what) SELECT id,revision,?,?,?,?,?,?,?,?,?,"
                "coalesce(json_extract(spec,'$.what'),'') FROM event_monitors "
                "WHERE id=? AND revision=? AND status='active' AND expires_at>?",
                (
                    source,
                    key,
                    now,
                    published_at,
                    title[:500],
                    url[:1024],
                    state,
                    news_id,
                    result,
                    row["id"],
                    row["revision"],
                    now,
                ),
            ).rowcount
            == 1
        )

    def observations(self, row: dict, limit=5) -> list[dict]:
        return self.query(
            "SELECT source,at,published_at,title,url,state FROM event_observations WHERE monitor_id=? "
            "AND revision=? AND state='lead' ORDER BY id DESC LIMIT ?",
            (row["id"], row["revision"], limit),
        )

    def observed(
        self,
        row: dict,
        source: str,
        key: str,
        news_id: int | None = None,
        title: str = "",
        at: str = "",
        more: bool = False,
    ) -> bool:
        """Whether this finding is on file, or the news it was filed as when a search came upon it, or
        one with this very headline and time. One that nothing came of does not count if a search had it,
        which does not know what company it is about, or if a feed had the headline alone and there is
        ``more`` to read now."""
        return bool(
            self.one(
                "SELECT 1 AS found FROM event_observations o WHERE monitor_id=? AND revision=? "
                "AND ((source=? AND doc_key=?) OR news_id=? "
                "OR (title=? AND published_at=? AND (result!='' OR (source NOT IN ('search','deep') "
                "AND NOT (? AND EXISTS (SELECT 1 FROM news WHERE id=o.news_id AND summary=''))))))",
                (row["id"], row["revision"], source, key, news_id, title[:500], at, more),
            )
        )

    def seen_event(self, symbol: str, source: str, key: str) -> bool:
        """Whether any monitor of this stock, a former plan's included, has a finding on file whose
        key begins like this."""
        return bool(
            self.scalar(
                "SELECT 1 FROM event_observations WHERE source=? AND substr(doc_key,1,?)=? AND monitor_id IN "
                "(SELECT id FROM event_monitors WHERE symbol=?) LIMIT 1",
                (source, len(key), key, symbol),
            )
        )

    def still_followed(
        self, symbol: str, news_id: int, automatic: bool, result: str = "checking"
    ) -> frozenset[str]:
        """The monitors that found this article, with this result so far: they still wait for what it means
        for the plan, unless another is asked for. Those stopped since are left out. ``automatic``: whether
        the monitors the reader did not add themselves are on."""
        rows = self.query(
            f"SELECT DISTINCT monitor_id FROM event_observations WHERE result=? AND {OF_ARTICLES} "
            "AND monitor_id IN (SELECT id FROM event_monitors WHERE symbol=? AND status!='paused' "
            "AND (? OR NOT automatic))",
            (result, *self._filed([news_id]), symbol, automatic),
        )
        return frozenset(row["monitor_id"] for row in rows)

    def reopen_finding(self, news_id: int) -> list[str]:
        """What was found and got no answer waits for one again. The stocks it was found for."""
        self.execute(
            "UPDATE event_observations SET result='checking' WHERE news_id=? AND state='lead' "
            "AND result='' AND settled_at IS NOT NULL",
            (news_id,),
        )
        rows = self.query(
            "SELECT DISTINCT m.symbol FROM event_observations o JOIN event_monitors m ON m.id=o.monitor_id "
            "WHERE o.news_id=? AND o.result='checking'",
            (news_id,),
        )
        return [row["symbol"] for row in rows]

    def read_for(self, symbol: str, news_id: int) -> bool:
        """Whether an analysis of this stock that is on file has read this article."""
        return bool(
            self.one(
                f"SELECT 1 AS found FROM event_observations WHERE {READ} AND state='lead' AND {OF_ARTICLES} "
                "AND monitor_id IN (SELECT id FROM event_monitors WHERE symbol=?) UNION ALL "
                f"SELECT 1 FROM page_answers WHERE {READ} AND symbol=? AND news_id=? LIMIT 1",
                (*self._filed([news_id]), symbol, symbol, news_id),
            )
        )

    def handed_on(self, symbol: str, news_id: int) -> bool:
        """Whether this article was found for an event of this stock, whatever that came to since, or has an
        answer of its own for it."""
        found = self.one(
            "SELECT 1 AS found FROM event_observations WHERE state='lead' "
            f"AND (result!='' OR settled_at IS NOT NULL) AND {OF_ARTICLES} "
            "AND monitor_id IN (SELECT id FROM event_monitors WHERE symbol=?) LIMIT 1",
            (*self._filed([news_id]), symbol),
        )
        return bool(
            found or self.one("SELECT 1 FROM page_answers WHERE symbol=? AND news_id=?", (symbol, news_id))
        )

    def unread_pages(self, since: str) -> list[dict[str, Any]]:
        """What the monitors filed and the newsroom has judged. One on several stocks may have been read for
        some of them only."""
        return self.query(
            f"SELECT * FROM news WHERE source IN {MONITORED} AND published_at>=? "
            "AND status IN ('triaged','weighed','analyzed')",
            (since,),
        )

    def pages_owed(self, since: str) -> list[dict[str, Any]]:
        """The articles that called for an analysis, by stock, where it is still to be written."""
        return self.query(
            "SELECT a.*, n.source FROM page_answers a JOIN news n ON n.id=a.news_id "
            "WHERE a.owed>0 AND n.published_at>=? ORDER BY a.settled_at",
            (since,),
        )

    def ask_again(self, since: str) -> None:
        """At start-up: where a feed's article called for an analysis that was never written, and something
        came after that answer, the question is open again. A newer plan is not the one it was about. A
        later telling that left the plan alone has the last word, except on how an event turned out."""
        self.execute(
            "UPDATE page_answers AS a SET result='checking', note='', owed=0 WHERE owed>0 AND EXISTS "
            f"(SELECT 1 FROM news n WHERE n.id=a.news_id AND n.source NOT IN {MONITORED} "
            "AND n.published_at>=? AND (EXISTS "
            "(SELECT 1 FROM advisories p WHERE p.symbol=a.symbol AND p.created_at>a.settled_at) "
            "OR (a.owed=1 AND EXISTS (SELECT 1 FROM news m JOIN page_answers b ON b.news_id=m.id "
            "WHERE m.cluster_id=n.cluster_id AND b.symbol=a.symbol AND b.result='none' "
            "AND b.settled_at>=a.settled_at))))",
            (since,),
        )

    def await_answers(self, symbol: str, news_ids: list[int]) -> None:
        """What a feed brought is to be held against this stock's plan. An answer it has already stays."""
        self.execute(
            "UPDATE page_answers SET result='checking', note='' WHERE result='' AND symbol=? "
            "AND news_id IN (SELECT value FROM json_each(?))",
            (symbol, json.dumps(news_ids)),
        )
        self._answer(symbol, news_ids, ("checking", "", iso(utcnow()), 0), f"n.source NOT IN {MONITORED}")

    def unasked(self) -> list[dict[str, Any]]:
        """The articles, by stock, that still wait to be held against the plan."""
        return self.query("SELECT symbol, news_id FROM page_answers WHERE result='checking'")

    def forgo_question(self, symbol: str, news_id: int) -> None:
        """This article has no bearing on the stock any more, so nobody is going to ask about it."""
        self.execute(
            "DELETE FROM page_answers WHERE symbol=? AND news_id=? AND result='checking'", (symbol, news_id)
        )

    def _answer(self, symbol: str, news_ids: list[int], answer: tuple, which: str) -> None:
        """Put an answer on file for those of these articles on this stock that have none, where ``which``
        holds of the article."""
        self.execute(
            "INSERT OR IGNORE INTO page_answers (symbol, news_id, result, note, settled_at, owed) "
            "SELECT s.symbol, n.id, ?, ?, ?, ? FROM news_symbols s JOIN news n ON n.id=s.news_id "
            f"WHERE s.symbol=? AND n.id IN (SELECT value FROM json_each(?)) AND {which}",
            (*answer, symbol, json.dumps(news_ids)),
        )

    def told_of(self, row: dict) -> bool:
        """Whether the reader has been told that a topic of their own came true."""
        return bool(
            self.one(
                "SELECT 1 AS found FROM event_observations WHERE monitor_id=? AND revision=? "
                "AND result='told'",
                (row["id"], row["revision"]),
            )
        )

    def settle_finding(
        self,
        symbol: str,
        news_ids: list[int],
        result: str,
        note: str = "",
        *,
        over: tuple[str, ...] = (),
        event: str = "",
        uncapped: bool = False,
    ) -> int:
        """What these articles meant for one stock's plan, kept with every finding filed as one of them.
        ``over``: the results this one may replace, where those are not simply the lesser ones.
        ``event``: only what was found for the event of this name. ``uncapped``: the analysis it calls for
        is written whatever the day's ceiling, as it always is once the plan has moved on. One that has been
        read already is owed none again because of what else was in the question."""
        given_up = not result and not over
        if not over:
            rank = CAME_TO.index(result) if result in CAME_TO else 0
            over = CAME_TO[: max(rank, CAME_TO.index("checking")) + 1]
        owed = 2 if result == "outcome" or (result == "rethink" and uncapped) else int(result == "rethink")
        answer = result, note[:500], iso(utcnow()), owed
        with self.transaction():
            kept = self.execute(
                "UPDATE event_observations SET result=?, note=?, settled_at=?, owed=? WHERE state='lead' "
                f"AND result IN (SELECT value FROM json_each(?)) AND {UNREAD} AND {OF_ARTICLES} "
                "AND ? IN ('', what) AND monitor_id IN (SELECT id FROM event_monitors WHERE symbol=?)",
                (*answer, json.dumps(over), result, *self._filed(news_ids), event, symbol),
            ).rowcount
            if result in ("outcome", "rethink", "none") and kept:
                for obs in self.query(
                    "SELECT source,doc_key,published_at,at FROM event_observations WHERE "
                    "news_id IN (SELECT value FROM json_each(?)) AND settled_at=? AND result=?",
                    (json.dumps(news_ids), answer[2], result),
                ):
                    self.notice_seen(obs["source"], obs["doc_key"], obs["published_at"], obs["at"], answer[2])
            if not given_up:  # by the monitors, while what a feed brought still has its own question
                self._settle_pages(symbol, news_ids, answer, over)
        return kept

    def _settle_pages(self, symbol: str, news_ids: list[int], answer: tuple, over: tuple[str, ...]) -> None:
        """The same with the article itself: where a feed brought it and its question was asked for, and where
        it is a page that was found for no event of this stock. One nobody has given an answer on has none
        here."""
        self.execute(
            "UPDATE page_answers SET result=?, note=?, settled_at=?, owed=? WHERE symbol=? "
            "AND news_id IN (SELECT value FROM json_each(?)) AND result IN (SELECT value FROM json_each(?)) "
            f"AND {UNREAD}",
            (*answer, symbol, json.dumps(news_ids), json.dumps(over), answer[0]),
        )
        if answer[0] in ("outcome", "rethink", "none"):
            for row in self.query(
                "SELECT uid,published_at,fetched_at FROM news WHERE source='sec' "
                "AND id IN (SELECT value FROM json_each(?))",
                (json.dumps(news_ids),),
            ):
                self.notice_seen(
                    "sec", row["uid"].removeprefix("sec:"), row["published_at"], row["fetched_at"], answer[2]
                )
        if answer[0]:
            self._answer(symbol, news_ids, answer, f"n.source IN {MONITORED} AND {FOUND_FOR_NO_EVENT}")

    def findings_read(self, symbol: str, news_ids: list[int]) -> None:
        """An analysis of this stock that read these articles, and so their stories, has been written."""
        stories = self.query(
            "SELECT id FROM news WHERE COALESCE(cluster_id, id) IN (SELECT COALESCE(cluster_id, id) "
            "FROM news WHERE id IN (SELECT value FROM json_each(?)))",
            (json.dumps(news_ids),),
        )
        ids = [row["id"] for row in stories]
        with self.transaction():
            self.execute(
                f"UPDATE event_observations SET owed=0 WHERE owed>0 AND {OF_ARTICLES} "
                "AND monitor_id IN (SELECT id FROM event_monitors WHERE symbol=?)",
                (*self._filed(ids), symbol),
            )
            self.execute(
                "UPDATE page_answers SET owed=0 WHERE owed>0 AND symbol=? "
                "AND news_id IN (SELECT value FROM json_each(?))",
                (symbol, json.dumps(ids)),
            )
            # Whatever else was said of them, or nobody had asked about yet, has been answered with that.
            read = ("rethink", "", iso(utcnow()), 0)
            self._settle_pages(symbol, ids, read, ("", "checking", "none"))
            self._answer(symbol, ids, read, f"n.source NOT IN {MONITORED}")

    def _filed(self, news_ids: list[int]) -> tuple[str, str]:
        """These articles, by id and by the name each is collected under."""
        ids = json.dumps(news_ids)
        rows = self.query("SELECT uid FROM news WHERE id IN (SELECT value FROM json_each(?))", (ids,))
        return ids, json.dumps([row["uid"] for row in rows])

    def forgo_checks(self, before: str, note: str) -> int:
        """Findings that have waited since before this for an answer nobody is going to give."""
        return self.execute(
            "UPDATE event_observations SET result='', note=?, settled_at=? WHERE result='checking' AND at<?",
            (note, iso(utcnow()), before),
        ).rowcount

    def forgo_lookups(self, note: str) -> None:
        """At start-up no web check is under way: those that were have ended without an answer."""
        self.execute(
            "UPDATE event_observations SET result='', note=?, settled_at=? WHERE result='looking'",
            (note, iso(utcnow())),
        )

    def settle_move(self, symbol: str, source: str, key: str, note: str) -> None:
        """The web check a move or a halt called for is over."""
        self.execute(
            "UPDATE event_observations SET result='', note=?, settled_at=? WHERE source=? AND doc_key=? "
            "AND result='looking' AND monitor_id IN (SELECT id FROM event_monitors WHERE symbol=?)",
            (note[:500], iso(utcnow()), source, key, symbol),
        )

    def finding_result(self, symbol: str, news_ids: list[int]) -> dict | None:
        """What any of these articles already meant for this stock's plan. One that is only known to have
        left some plan alone, for no reason on file (``_backfill_answers``), says nothing of this one."""
        answered = "(result IN ('outcome','rethink') OR (result='none' AND note!=''))"
        return self.one(
            f"SELECT result, note, settled_at FROM event_observations WHERE {answered} "
            f"AND {OF_ARTICLES} AND monitor_id IN (SELECT id FROM event_monitors WHERE symbol=? "
            "AND status='active') UNION ALL SELECT result, note, settled_at FROM page_answers "
            f"WHERE {answered} AND symbol=? AND news_id IN (SELECT value FROM json_each(?)) "
            "ORDER BY settled_at DESC LIMIT 1",
            (*self._filed(news_ids), symbol, symbol, json.dumps(news_ids)),
        )

    def findings(self, since: str, limit: int = 600) -> list[dict]:
        """What was found for the monitors, newest first, each with the news it was filed as."""
        return self.query(
            "SELECT o.id, o.source, o.doc_key, o.at, o.published_at, o.title, o.url, o.result, o.note, "
            "o.settled_at, o.owed, m.symbol, m.advisory_id, m.event_id, m.status, "
            "coalesce(nullif(o.what,''), json_extract(m.spec,'$.what')) AS what, "
            "n.id AS news_id, n.cluster_id, n.title AS headline, n.publisher, n.source AS desk "
            "FROM event_observations o "
            "JOIN event_monitors m ON m.id=o.monitor_id "
            "LEFT JOIN news n ON n.id=coalesce(o.news_id, "
            "CASE WHEN o.source IN ('sec','exhibit') THEN "
            "(SELECT id FROM news WHERE uid='sec:'||substr(o.doc_key,1,20)) END) "
            "WHERE o.state='lead' AND o.at>=? ORDER BY o.id DESC LIMIT ?",
            (since, limit),
        )

    def filtered_findings(self, since: str, limit: int = 200) -> list[dict]:
        """Headlines set aside as unrelated. One that several events turned down is listed once."""
        rows = self.query(
            "SELECT max(o.id) AS id, max(o.at) AS at, max(o.published_at) AS published_at, o.title, "
            "max(o.url) AS url, max(o.source) AS source, json_group_array(DISTINCT m.symbol) AS symbols, "
            "json_group_array(DISTINCT coalesce(nullif(o.what,''), json_extract(m.spec,'$.what'))) AS events "
            "FROM event_observations o JOIN event_monitors m ON m.id=o.monitor_id WHERE o.at>=? "
            "GROUP BY o.title HAVING sum(o.state='filtered')>0 AND sum(o.state='lead')=0 "
            "ORDER BY id DESC LIMIT ?",
            (since, limit),
        )
        for row in rows:
            row["symbols"] = [s for s in _listed(row["symbols"]) if s]
            row["events"] = _listed(row["events"])
        return rows

    def filtered_headlines(self, since: str) -> int:
        """Headlines set aside as unrelated. One that several events turned down counts once."""
        return self.one(
            "SELECT count(*) AS n FROM (SELECT title FROM event_observations WHERE at>=? "
            "GROUP BY title HAVING sum(state='filtered')>0 AND sum(state='lead')=0)",
            (since,),
        )["n"]

    def reserve_event(
        self,
        receipt: str,
        day: str,
        ident: str,
        category: str,
        source: str,
        amount: int,
        *,
        total: int,
        individual: int,
        ceiling: int,
        max_calls: int = 0,
        symbol: str = "",
        stock_calls: int = 0,
    ) -> bool:
        """All amounts are nanodollars. A missing final receipt holds the entire reservation."""
        numbers = (amount, total, individual, ceiling, max_calls, stock_calls)
        if any(type(v) is not int or v < 0 for v in numbers):
            return False
        with self._durable_watch():
            # A single guarded statement also serializes concurrent writers across connections.
            return (
                self.execute(
                    "INSERT OR IGNORE INTO event_costs(receipt,day,monitor_id,category,"
                    "source,at,reserved,state) "
                    "SELECT ?,?,?,?,?,?,?,'held' FROM (SELECT "
                    "coalesce(sum(coalesce(charged,reserved)),0) total, "
                    "coalesce(sum(coalesce(charged,reserved)) FILTER (WHERE monitor_id=?),0) individual, "
                    "coalesce(sum(coalesce(charged,reserved)) FILTER (WHERE category=?),0) used, "
                    "count(*) FILTER (WHERE source=?) calls, count(*) FILTER (WHERE source=? AND "
                    "monitor_id IN (SELECT id FROM event_monitors WHERE symbol=?)) here "
                    "FROM event_costs WHERE day=?) "
                    "WHERE total+?<=? AND individual+?<=? AND used+?<=? AND (?=0 OR calls<?) "
                    "AND (?=0 OR here<?)",
                    (
                        receipt,
                        day,
                        ident,
                        category,
                        source,
                        iso(utcnow()),
                        amount,
                        ident,
                        category,
                        source,
                        source,
                        symbol,
                        day,
                        amount,
                        total,
                        amount,
                        individual,
                        amount,
                        ceiling,
                        max_calls,
                        max_calls,
                        stock_calls,
                        stock_calls,
                    ),
                ).rowcount
                == 1
            )

    def event_calls(self, day: str, source: str, symbol: str) -> int:
        return self.scalar(
            "SELECT count(*) FROM event_costs WHERE day=? AND source=? AND monitor_id IN "
            "(SELECT id FROM event_monitors WHERE symbol=?)",
            (day, source, symbol),
        )

    def event_receipt(self, receipt: str) -> bool:
        return bool(self.one("SELECT 1 AS found FROM event_costs WHERE receipt=?", (receipt,)))

    def settle_event(self, receipt: str, amount: int, tokens: int | None = None) -> bool:
        if type(amount) is not int or amount < 0:
            return False
        return (
            self.execute(
                "UPDATE event_costs SET state='settled',charged=?,tokens=? "
                "WHERE receipt=? AND state='held' AND reserved>=?",
                (amount, tokens, receipt, amount),
            ).rowcount
            == 1
        )

    def event_spending(self, day: str) -> list[dict]:
        return self.query(
            "SELECT monitor_id,category,source,count(*) AS calls,sum(coalesce(charged,0)) AS spent,"
            "sum(CASE WHEN charged IS NULL THEN reserved ELSE 0 END) AS held,"
            "sum(tokens) AS tokens,sum(charged IS NULL) AS missing FROM event_costs WHERE day=? "
            "GROUP BY monitor_id,category,source ORDER BY monitor_id,category,source",
            (day,),
        )

    def cleanup_events(self, before: str) -> None:
        with self.transaction():
            self.execute("DELETE FROM event_observations WHERE at<?", (before,))
            # Set-aside headlines are kept only while a search can return them again.
            self.execute(
                "DELETE FROM event_observations WHERE state='filtered' AND at<?",
                (iso(utcnow() - timedelta(days=3)),),
            )
            self.execute(
                "DELETE FROM notice_timings WHERE detected_at<?", (iso(utcnow() - timedelta(days=63)),)
            )
            self.execute("DELETE FROM event_costs WHERE at<?", (before,))
            self.execute("DELETE FROM event_monitors WHERE expires_at<?", (before,))

    def event_volume(self, since: str) -> dict:
        """First-version, as-received sample for estimating a shared classifier pass."""
        rows = self.query(
            "SELECT n.source,v.asof_symbols AS symbols FROM news_versions v JOIN news n ON n.id=v.news_id "
            "WHERE v.received_at>=? AND v.legacy=0 AND v.title!='' AND v.revision='initial' "
            "AND n.source!='rtpr' ORDER BY v.received_at DESC LIMIT 100000",
            (since,),
        )
        counts: dict[str, int] = {}
        for row in rows:
            for symbol in row["symbols"] or []:
                counts[symbol] = counts.get(symbol, 0) + 1
        return {"articles": len(rows), "symbols": counts}

    def event_headlines(self, since: str) -> list[dict]:
        # Always read the first version as it was received. Never derive two confirmations
        # from rewordings, a backfill or an article whose body has changed.
        return self.query(
            "SELECT n.id,n.source,n.title,n.content,n.publisher,n.url,v.asof_symbols as symbols,"
            "v.origin,v.body_hash,v.published_at,v.received_at,v.revision FROM news_versions v "
            "JOIN news n ON n.id=v.news_id WHERE v.received_at>=? AND v.legacy=0 "
            "AND n.source IN ('alpaca','moomoo','finnhub') AND length(n.content) BETWEEN 160 AND 120000 "
            "AND NOT EXISTS(SELECT 1 FROM news_versions p WHERE p.news_id=v.news_id AND p.id<>v.id) "
            "ORDER BY v.received_at DESC,v.id DESC LIMIT 160",
            (since,),
        )

    def claim_event_attempts(self, watches: list[int], doc: str) -> bool:
        """Persist the entire ordered set before taking the first reading. Never replay a partial set."""
        if not watches or len(set(watches)) != len(watches):
            return False
        with self._durable_watch():
            if any(
                self.one("SELECT 1 FROM event_attempts WHERE watch_id=? AND document=?", (watch, doc))
                for watch in watches
            ):
                return False
            for watch in watches:
                self.execute(
                    "INSERT INTO event_attempts (watch_id,document,started_at,status) "
                    "VALUES(?,?,?,'reading')",
                    (watch, doc, iso(utcnow())),
                )
        return True

    def event_attempt(self, watch: int, doc: str, status: str, reason: str = "") -> bool:
        return (
            self.execute(
                "UPDATE event_attempts SET status=?,reason=?,completed_at=? WHERE watch_id=? AND document=?",
                (status, reason[:400], iso(utcnow()), watch, doc),
            ).rowcount
            == 1
        )

    def end_interrupted_readings(self, reason: str) -> list[dict[str, Any]]:
        """At start-up: the watches signed to wait for both readings whose readings the last run left
        unfinished. Whatever one of the two had said, nothing is sent for that text any more: the watch
        and its orders go out of service, and the caller tells the reader."""
        with self.transaction():
            ids = [
                row[0]
                for row in self._conn.execute(
                    "SELECT DISTINCT w.id FROM event_watches w JOIN event_attempts a ON a.watch_id = w.id "
                    "WHERE w.wait_review = 1 AND w.status = 'armed' AND a.status = 'reading'"
                )
            ]
            for watch_id in ids:
                self._end_event_watches("void", reason, "id = ?", (watch_id,))
            self._conn.execute(
                "UPDATE event_attempts SET status = 'interrupted', reason = ?, completed_at = ? "
                "WHERE status = 'reading' "
                "AND watch_id IN (SELECT id FROM event_watches WHERE wait_review = 1)",
                (reason[:400], iso(utcnow())),
            )
        return [row for watch_id in ids if (row := self.event_watch(watch_id))]

    def last_event_attempt(self, watch: int) -> dict | None:
        return self.one(
            "SELECT started_at,completed_at,status,reason FROM event_attempts "
            "WHERE watch_id=? ORDER BY started_at DESC,rowid DESC LIMIT 1",
            (watch,),
        )

    # --- events whose outcome is read off a first-hand text --------------------------------

    def _end_event_watches(self, status: str, detail: str, where: str, params: tuple[Any, ...]) -> int:
        """Take armed watches, and the orders on file under them, out of service."""
        now = iso(utcnow())
        with self._lock:  # each statement is its own write, or part of the caller's transaction
            ids = [
                row[0]
                for row in self._conn.execute(
                    f"SELECT id FROM event_watches WHERE status = 'armed' AND {where}", params
                )
            ]
            for watch_id in ids:
                # The orders first: a watch that reads as out of service has none left armed.
                self._conn.execute(
                    "UPDATE standing_orders SET status = ?, detail = ?, settled_at = ? "
                    "WHERE watch_id = ? AND status = 'armed'",
                    (status, detail[:500], now, watch_id),
                )
                self._conn.execute(
                    "UPDATE event_watches SET status = ?, detail = ? WHERE id = ? AND status = 'armed'",
                    (status, detail[:500], watch_id),
                )
        self._standing_written += len(ids)
        return len(ids)

    def _with_orders(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for row in rows:
            row["paper"], row["disagreement"] = bool(row["paper"]), bool(row["disagreement"])
            row["wait_review"] = bool(row["wait_review"])
            row["orders"] = self.query(
                "SELECT * FROM standing_orders WHERE watch_id = ? ORDER BY id", (row["id"],)
            )
        return rows

    def watch_conflicts(self, record: dict[str, Any]) -> list[dict[str, Any]]:
        """All live orders for this event, or for a watch on this same original in this account.

        A new disclosure and a pushed headline are two channels for what one company says once:
        a watch for either stands in the way of a watch for the other on the same stock in the
        same account, whichever events of the plan they are for, or the one announcement would
        send two orders."""
        current = record["source"] in CURRENT_WATCHES
        return self.query(
            "SELECT s.*, w.status AS watch_status, w.fast IS NOT NULL OR w.review IS NOT NULL AS seen "
            "FROM standing_orders s LEFT JOIN event_watches w ON s.watch_id = w.id WHERE "
            "((s.symbol = ? AND s.advisory_id = ? AND s.step_id = ?) OR "
            "(w.source = ? AND json_remove(w.spec_key, '$.due') = json_remove(?, '$.due') "
            "AND w.account_id = ? AND w.paper = ? AND w.status = 'armed') OR "
            f"(? AND w.source IN ({', '.join('?' * len(CURRENT_WATCHES))}) AND w.symbol = ? "
            "AND w.account_id = ? AND w.paper = ? AND (w.status = 'armed' "
            "OR s.status IN ('firing','unknown','awaiting_approval')))) "
            "AND (s.status IN ('armed','firing','awaiting_approval','unknown') OR w.status = 'armed') "
            "ORDER BY s.id",
            (
                record["symbol"],
                record["advisory_id"],
                record["event_id"],
                record["source"],
                record["spec_key"],
                record["account_id"],
                int(record["paper"]),
                int(current),
                *CURRENT_WATCHES,
                record["symbol"],
                record["account_id"],
                int(record["paper"]),
            ),
        )

    def add_event_watch(
        self,
        record: dict[str, Any],
        orders: dict[str, dict[str, Any]],
        *,
        replace: list[dict[str, Any]] | None = None,
    ) -> int:
        """Put a watch on file and, in the same transaction, the order confirmed for each outcome
        that has one (``orders``: outcome key -> ticket), each a standing order that names the
        watch. Raises ``sqlite3.IntegrityError`` where one is already armed for the same event of
        the same plan, or for the same text in the same account."""
        now = iso(utcnow())
        with self.transaction():
            old = self.watch_conflicts(record)
            if old != (replace or []) or any(
                r["status"] != "armed"
                or r["expires_at"] <= now
                or r["seen"]
                or r["account_id"] != record["account_id"]
                or r["paper"] != int(record["paper"])
                for r in old
            ):
                raise ValueError(wording.say("冲突授权已有变化，请重新核对；未替换任何授权。"))
            reason = wording.say("确认新的事件狙击授权时一并撤销")
            for r in old:
                self._conn.execute(
                    "UPDATE standing_orders SET status='revoked', detail=?, settled_at=? WHERE id=?",
                    (reason, now, r["id"]),
                )
            for wid in {r["watch_id"] for r in old if r["watch_id"] is not None}:
                self._conn.execute(
                    "UPDATE event_watches SET status='revoked', detail=? WHERE id=?", (reason, wid)
                )
            cursor = self._conn.execute(
                "INSERT INTO event_watches (armed_at, symbol, advisory_id, event_id, account_id, paper, "
                "source, spec, spec_key, question, what, outcomes, checks, expires_at, sessions, "
                "fresh_seconds, judge, decision_model, wait_review, "
                "status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'armed')",
                (
                    now,
                    record["symbol"],
                    record["advisory_id"],
                    record["event_id"],
                    record["account_id"],
                    int(record["paper"]),
                    record["source"],
                    json.dumps(record["spec"], ensure_ascii=False, sort_keys=True),
                    record["spec_key"],
                    record.get("question", ""),
                    record.get("what", ""),
                    json.dumps(record["outcomes"], ensure_ascii=False),
                    json.dumps(record.get("checks"), ensure_ascii=False),
                    record["expires_at"],
                    record["sessions"],
                    int(record["fresh_seconds"]),
                    record.get("judge") or "jev",
                    record.get("decision_model") or "",
                    int(record.get("wait_review") is True),
                ),
            )
            watch_id = int(cursor.lastrowid)
            if record.get("wait_review") is True and _version(self._conn) < WAITING_SCHEMA:
                self._conn.execute(f"PRAGMA user_version={WAITING_SCHEMA}")
            for branch, order in orders.items():
                self._conn.execute(
                    "INSERT INTO standing_orders (created_at, symbol, advisory_id, step_id, branch, "
                    "account_id, paper, ticket, condition, expires_at, exit_epoch, watch_id, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'armed')",
                    (
                        now,
                        record["symbol"],
                        record["advisory_id"],
                        record["event_id"],
                        branch,
                        record["account_id"],
                        int(record["paper"]),
                        json.dumps(order["ticket"], ensure_ascii=False),
                        order["condition"],
                        record["expires_at"],
                        # A sale is for the holding there was when it was confirmed, and no later one.
                        record.get("exit_epoch") if order["ticket"]["side"] == "sell" else None,
                        watch_id,
                    ),
                )
        self._standing_written += 1
        return watch_id

    def _expire_event_watches(self) -> None:
        self._end_event_watches("expired", wording.say("到期未触发"), "expires_at <= ?", (iso(utcnow()),))

    def monitored_authorizations(self) -> dict[tuple[int, str], int]:
        """Annotate the discovery page without sweeping expiring orders or reading account data."""
        rows = self.query(
            "SELECT id,advisory_id,event_id FROM event_watches WHERE status='armed' AND expires_at>?",
            (iso(utcnow()),),
        )
        return {(r["advisory_id"], r["event_id"]): r["id"] for r in rows}

    def event_watches(self, symbol: str | None = None, *, live: bool = True) -> list[dict[str, Any]]:
        """The watches on file, newest first, each with its ``orders``; those past their date are
        marked expired first. ``live``: only those still armed - what a watcher has to watch for."""
        self._expire_event_watches()
        return self._with_orders(
            self.query(
                "SELECT * FROM event_watches WHERE (? IS NULL OR symbol = ?) "
                "AND (? = 0 OR status = 'armed') ORDER BY id DESC LIMIT 200",
                (symbol, symbol, int(live)),
            )
        )

    def event_watch(self, watch_id: int) -> dict[str, Any] | None:
        rows = self._with_orders(self.query("SELECT * FROM event_watches WHERE id = ?", (watch_id,)))
        return rows[0] if rows else None

    def event_watch_on(self, advisory_id: int, event_id: str) -> dict[str, Any] | None:
        """The watch that speaks for an event of a plan - armed, or decided already - so that
        nothing else settles the same event; None where there is none. One past its date speaks
        for nothing: it is marked expired here too, whoever asks first, and the event is judged
        again as it was before."""
        self._expire_event_watches()
        rows = self._with_orders(
            self.query(
                "SELECT * FROM event_watches WHERE advisory_id = ? AND event_id = ? "
                "AND status IN ('armed', 'decided') ORDER BY id DESC LIMIT 1",
                (advisory_id, event_id),
            )
        )
        return rows[0] if rows else None

    def wire_headlines(self, symbol: str, limit: int = 12) -> list[dict[str, Any]]:
        """Titled RTPR releases on file, newest first, to rehearse a headline checklist on: this
        stock's or, where it has none yet, other stocks' (``symbol`` empty on those)."""
        newest = "WHERE n.source = 'rtpr' AND n.title != '' ORDER BY n.published_at DESC, n.id DESC LIMIT ?"
        return self.query(
            "SELECT n.uid, n.title, n.published_at, s.symbol FROM news n "
            f"JOIN news_symbols s ON s.news_id = n.id AND s.symbol = ? {newest}",
            (symbol, limit),
        ) or self.query(f"SELECT n.uid, n.title, n.published_at, '' AS symbol FROM news n {newest}", (limit,))

    def event_watch_for(
        self, account_id: str, paper: bool, source: str, spec_key: str
    ) -> dict[str, Any] | None:
        """The watch that waits for this text in this account, or has decided on it; else None."""
        self._expire_event_watches()
        return self.one(
            "SELECT * FROM event_watches WHERE account_id = ? AND paper = ? AND source = ? "
            "AND json_remove(spec_key, '$.due') = json_remove(?, '$.due') "
            f"AND (status = 'armed' OR (source NOT IN ({', '.join('?' * len(CURRENT_WATCHES))}) "
            "AND status = 'decided')) ORDER BY id DESC LIMIT 1",
            (account_id, int(paper), source, spec_key, *CURRENT_WATCHES),
        )

    def event_reviews_due(self) -> list[dict[str, Any]]:
        """The watches whose order went out, or may have, on a quick finding the independent
        review has not yet spoken on, newest first: after a restart the review is taken up again
        for these. Nothing here sends anything, and nothing that reads it sends the order again."""
        return self._with_orders(
            self.query(
                "SELECT * FROM event_watches m WHERE m.fast IS NOT NULL AND m.review IS NULL AND EXISTS ("
                "SELECT 1 FROM standing_orders l WHERE l.watch_id = m.id AND (l.status IN "
                "('firing', 'fired', 'unknown', 'awaiting_approval', 'filled', 'unfilled', 'replaced') "
                "OR EXISTS (SELECT 1 FROM orders o WHERE o.client_order_id = l.client_order_id))) "
                "ORDER BY m.id DESC"
            )
        )

    def record_event_verdict(self, watch_id: int, stage: str, receipt: dict[str, Any]) -> str:
        """Write down one finding about one text, in one transaction. The first finding of a stage
        stands, and the first text named is the only one the watch hears of from then on.

        Returns ``recorded``, or why not: ``repeat`` (this stage has spoken), ``other`` (about
        another text than the one on record), ``gone`` (no such watch, or one out of service
        before any text was named)."""
        if stage not in ("fast", "review"):
            raise ValueError(stage)
        with self.transaction():
            row = self._conn.execute("SELECT * FROM event_watches WHERE id = ?", (watch_id,)).fetchone()
            if row is None or (row["status"] != "armed" and row["doc_id"] is None):
                return "gone"
            if row["doc_id"] is not None and row["doc_id"] != receipt["doc_id"]:
                return "other"
            if row[stage] is not None:
                return "repeat"
            self._conn.execute(
                f"UPDATE event_watches SET {stage} = ?, doc_id = ?, url = COALESCE(url, ?), "
                "published_at = COALESCE(published_at,?), sha256 = COALESCE(sha256, ?) WHERE id = ?",
                (
                    json.dumps(receipt, ensure_ascii=False),
                    receipt["doc_id"],
                    receipt.get("url"),
                    receipt.get("published_at"),
                    receipt.get("sha256") or None,
                    watch_id,
                ),
            )
        return "recorded"

    def claim_event_watch(self, watch_id: int, outcome: str, client_order_id: str) -> dict[str, Any] | None:
        """The text has been found to say ``outcome``: in one transaction the watch is decided, the
        order confirmed for that outcome is claimed for its one attempt, and whatever was confirmed
        for another outcome is void. Returns the order claimed, ``{}`` where none was confirmed for
        this outcome (the watch is decided all the same), or None where the watch was not armed -
        nothing is claimed twice, by whoever asks."""
        now = iso(utcnow())
        with self.transaction():
            cursor = self._conn.execute(
                "UPDATE event_watches SET status = 'decided', decided = ?, decided_at = ? "
                "WHERE id = ? AND status = 'armed' AND expires_at > ?",
                (outcome, now, watch_id, now),
            )
            if cursor.rowcount != 1:
                return None
            self._conn.execute("INSERT INTO event_handoffs(watch_id,claimed_at) VALUES(?,?)", (watch_id, now))
            self._conn.execute(
                "UPDATE standing_orders SET status = 'void', detail = ?, settled_at = ? "
                "WHERE watch_id = ? AND branch != ? AND status = 'armed'",
                (wording.say("公告判定为另一种走向，本走向的订单未提交"), now, watch_id, outcome),
            )
            self._conn.execute(
                "UPDATE standing_orders SET status = 'firing', notice = 'claimed', client_order_id = ? "
                "WHERE watch_id = ? AND branch = ? AND status = 'armed' AND expires_at > ?",
                (client_order_id, watch_id, outcome, now),
            )
            row = self._conn.execute(
                "SELECT * FROM standing_orders WHERE watch_id = ? AND branch = ? AND status = 'firing' "
                "AND client_order_id = ?",
                (watch_id, outcome, client_order_id),
            ).fetchone()
        self._standing_written += 1
        return _decode(row) if row is not None else {}

    def pending_event_handoffs(self) -> list[dict]:
        """Signed claims still awaiting a receipt or the matching plan update."""
        return self._with_orders(
            self.query(
                "SELECT w.*,h.recovered FROM event_handoffs h JOIN event_watches w "
                "ON w.id=h.watch_id ORDER BY h.claimed_at,w.id"
            )
        )

    def _recover_handoff(self, leg: dict, order: dict) -> None:
        """Only an interrupted, unreported attempt predating the journal can need this."""
        watch = self.one("SELECT * FROM event_watches WHERE id=?", (leg["watch_id"],))
        if (
            watch
            and watch["status"] == "decided"
            and watch["decided_at"]
            and self.matches_handoff(watch, leg, order)
            and self.may_restore_event(watch)
        ):
            self.execute(
                "INSERT OR IGNORE INTO event_handoffs(watch_id,claimed_at,recovered) VALUES(?,?,1)",
                (watch["id"], watch["decided_at"]),
            )

    def may_restore_event(self, watch: dict) -> bool:
        """No reader action to overwrite, or other authorization to activate indirectly."""
        return watch["event_id"] not in self.plan_states(watch["advisory_id"]) and not self.scalar(
            "SELECT 1 FROM standing_orders WHERE advisory_id=? AND status='armed' LIMIT 1",
            (watch["advisory_id"],),
        )

    def matches_handoff(self, watch: dict, leg: dict, order: dict) -> bool:
        """Only the single attempt tied to this account, watch, plan and branch."""
        claim = self._sole_claim(leg["client_order_id"])
        return bool(
            claim
            and claim["id"] == leg["id"]
            and all(leg[k] == watch[k] for k in ("symbol", "advisory_id", "account_id", "paper"))
            and leg["step_id"] == watch["event_id"]
            and leg["branch"] == watch["decided"]
            and self._matches(leg, order)
        )

    def end_event_handoff(self, watch_id: int) -> None:
        self.execute("DELETE FROM event_handoffs WHERE watch_id=?", (watch_id,))

    def invalidate_unsubmitted(self, watch_id: int, reason: str) -> bool:
        """An in-flight reading lost its evidence before a request left. Preserve both receipts."""
        with self._durable_watch():
            cursor = self.execute(
                "UPDATE event_watches SET status='void',detail=?,decided=NULL,decided_at=NULL "
                "WHERE id=? AND status='decided' AND id IN (SELECT watch_id FROM event_handoffs) "
                "AND NOT EXISTS ("
                "SELECT 1 FROM standing_orders s JOIN orders o ON o.client_order_id=s.client_order_id "
                "WHERE s.watch_id=event_watches.id)",
                (reason[:500], watch_id),
            )
        self._standing_written += cursor.rowcount
        return cursor.rowcount == 1

    def unmatched_event_batch(self, account: str, paper: bool, fact: str) -> bool:
        return bool(
            self.one(
                "SELECT 1 FROM event_watches w JOIN standing_orders s ON w.id=s.watch_id "
                "WHERE w.account_id=? AND w.paper=? AND w.source='event_bundle' "
                "AND json_extract(w.spec,'$.fact')=? AND "
                "s.status IN ('unknown','firing','awaiting_approval') LIMIT 1",
                (account, int(paper), fact),
            )
        )

    def stop_event_watch(self, watch_id: int, status: str, detail: str) -> bool:
        """Take one armed watch out of service (``revoked`` by the reader, ``void`` by a rule)."""
        return self._end_event_watches(status, detail, "id = ?", (watch_id,)) == 1

    def void_event_watches(
        self,
        symbol: str | None = None,
        *,
        advisory_id: int | None = None,
        event_id: str | None = None,
        judged_otherwise: str | None = None,
        model_otherwise: str | None = None,
        form: str | None = None,
        source: str | None = None,
        reason: str,
    ) -> list[dict[str, Any]]:
        """Take armed watches out of service for good - of one event, one plan, one stock, or all;
        with ``judged_otherwise``, only those signed for another reader than that one; with
        ``model_otherwise``, only those read by a decision model and signed for another one - with the
        orders on file under them, and return them as they then read, so that the reader can be
        told of each."""
        with self.transaction():
            where = (
                "(? IS NULL OR symbol = ?) AND (? IS NULL OR advisory_id = ?) "
                "AND (? IS NULL OR event_id = ?) AND (? IS NULL OR judge != ?) "
                "AND (? IS NULL OR (judge = 'jev' "
                "AND COALESCE(NULLIF(decision_model, ''), 'typesafe/jev-latest') != ?)) "
                "AND (? IS NULL OR json_extract(spec, '$.form') = ?) AND (? IS NULL OR source=?)"
            )
            params = (
                symbol,
                symbol,
                advisory_id,
                advisory_id,
                event_id,
                event_id,
                judged_otherwise,
                judged_otherwise,
                model_otherwise,
                model_otherwise,
                form,
                form,
                source,
                source,
            )
            ids = [
                row[0]
                for row in self._conn.execute(
                    f"SELECT id FROM event_watches WHERE status = 'armed' AND {where}", params
                )
            ]
            self._end_event_watches("void", reason, where, params)
            # One claimed for its attempt but not yet written down as an order is stopped as well:
            # the desk looks at it once more just before that write, and sends nothing.
            cursor = self._conn.execute(
                "UPDATE standing_orders SET status = 'void', detail = ?, settled_at = ? "
                "WHERE status = 'firing' AND NOT EXISTS (SELECT 1 FROM orders o "
                "WHERE o.client_order_id = standing_orders.client_order_id) "
                f"AND watch_id IN (SELECT id FROM event_watches WHERE {where})",
                (reason[:500], iso(utcnow()), *params),
            )
            self._standing_written += cursor.rowcount
        return [row for watch_id in ids if (row := self.event_watch(watch_id))]

    def record_watch_shadow(self, watch_id: int, receipt: dict[str, Any]) -> bool:
        """Keep what a second reader made of a watched text beside the finding that counts. The
        first one stands; it is compared and shown, and nothing reads it to act."""
        cursor = self.execute(
            "UPDATE event_watches SET shadow = ? WHERE id = ? AND shadow IS NULL",
            (json.dumps(receipt, ensure_ascii=False), watch_id),
        )
        return cursor.rowcount == 1

    def mark_event_disagreement(self, watch_id: int) -> bool:
        cursor = self.execute(
            "UPDATE event_watches SET disagreement = 1 WHERE id = ? AND disagreement = 0", (watch_id,)
        )
        return cursor.rowcount == 1

    def bind_correction(self, standing_id: int, client_order_id: str, previous: str | None) -> bool:
        """Name the one order that undoes what a watch's order filled, just before it is written
        down. False where another has been named since the reader was shown theirs."""
        cursor = self.execute(
            "UPDATE standing_orders SET correction_id = ? WHERE id = ? AND correction_id IS ?",
            (client_order_id, standing_id, previous),
        )
        return cursor.rowcount == 1

    # --- activity ---------------------------------------------------------------------

    def log(self, kind: str, message: str, level: str = "info") -> None:
        cursor = self.execute(
            "INSERT INTO activity (at, kind, level, message) VALUES (?, ?, ?, ?)",
            (iso(utcnow()), kind, level, message[:900]),
        )
        if cursor.lastrowid and cursor.lastrowid % ACTIVITY_PRUNE_EVERY == 0:
            self.execute("DELETE FROM activity WHERE id <= ?", (cursor.lastrowid - ACTIVITY_KEEP,))
        if self._on_activity is not None:
            self._on_activity()

    def log_error(self, kind: str, message: str) -> None:
        """Record a failure without interfering with the caller's recovery if SQLite is down."""
        try:
            self.log(kind, message, "error")
        except sqlite3.Error:
            log.exception("Could not save dashboard activity for %s: %s", kind, message)

    def track_error(self, errors: dict[str, str], kind: str, detail: str | None) -> None:
        """Keep the current source failure and log it when it first appears or changes."""
        if detail is None:
            errors.pop(kind, None)
        elif errors.get(kind) != (detail := detail[:200]):
            errors[kind] = detail
            self.log_error(kind, detail)

    def activity(self, limit: int = 60) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM activity ORDER BY id DESC LIMIT ?", (limit,))

    def latest_activity_error(self) -> int:
        return self.scalar("SELECT MAX(id) FROM activity WHERE level = 'error'") or 0

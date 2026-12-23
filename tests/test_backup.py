"""Offline backup and rehearsal against synthetic data only."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from advisor import backup
from advisor.config import Config
from advisor.engine import Engine
from advisor.store import Store

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires Unix permissions")


def cli(*args, success=True):
    result = subprocess.run(
        [sys.executable, "-m", "advisor.backup", "--language", "en", *args],
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == (0 if success else 1), result.stderr
    assert "TOP_SECRET" not in result.stdout + result.stderr
    return json.loads(result.stdout) if success else result.stderr


def test_live_wal_through_cli(tmp_path):
    source = tmp_path / "private ?#" / "live.sqlite3"
    vault, staging = tmp_path / "vault", tmp_path / "staging"
    vault.mkdir(mode=0o700)
    staging.mkdir(mode=0o700)
    with closing(Store(source)) as live:
        live.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        live.save_settings("token", {"value": "TOP_SECRET"})
        assert live.open_order(
            dict(symbol="EXAMPLE", client_order_id="one", account_id="demo", request={}, paper=True)
        )
        assert live.settle_order("one", "submitted", broker_order_id="receipt")
        assert (source.parent / "live.sqlite3-wal").stat().st_size > 0
        with live.transaction():
            live.save_settings("uncommitted", {})
            report = cli("create", source, vault, "--allow-same-device")
            assert report["rows"]["settings"] == report["rows"]["orders"] == 1
            assert report["last_order_update"] == live.order("one")["updated_at"]
        assert live.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert "uncommitted" in live.load_settings()
    snapshot = vault / report["snapshot"]
    assert snapshot.stat().st_mode & 0o777 == 0o600
    assert cli("drill", vault) == report | {"command": "drill"}
    word = vault / backup.DRILLED
    assert set(vault.iterdir()) == {snapshot, word}  # its copy is gone, and it left word of how it went
    assert word.stat().st_mode & 0o777 == 0o600 and backup.last_drill(vault)["fault"] is None
    assert cli("restore", snapshot, staging) == report | {"command": "restore"}
    copy = staging / "recovered.sqlite3"
    assert copy.read_bytes() == snapshot.read_bytes()
    assert copy.stat().st_mode & 0o777 == 0o600
    assert "empty" in cli("restore", snapshot, source.parent, success=False)
    assert "empty" in cli("restore", snapshot, staging, success=False)
    with closing(Store(copy)) as recovered:
        assert recovered.load_settings() == {"token": {"value": "TOP_SECRET"}}
        assert recovered.order("one")["broker_order_id"] == "receipt"


def test_reject_missing_bad_and_exposed_files(tmp_path):
    source, vault = tmp_path / "db", tmp_path / "vault"
    vault.mkdir(mode=0o700)
    with pytest.raises(FileNotFoundError):
        backup.create(source, vault, True)
    assert not source.exists()
    source.write_bytes(b"not a database")
    source.chmod(0o600)
    with pytest.raises(sqlite3.DatabaseError):
        backup.create(source, vault, True)
    assert source.read_bytes() == b"not a database"
    with pytest.raises(backup.BackupError):
        backup.create(source, vault)
    alias = tmp_path / "alias"
    alias.symlink_to(source)
    with pytest.raises(backup.BackupError):
        backup.create(alias, vault, True)
    vault.chmod(0o755)
    with pytest.raises(backup.BackupError):
        backup.create(source, vault, True)
    vault.chmod(0o700)
    source.chmod(0o644)
    with pytest.raises(backup.BackupError):
        backup.create(source, vault, True)
    assert not list(vault.iterdir())


def test_rehearsal_refuses_corruption_and_staleness(tmp_path):
    source = tmp_path / "db"
    vault = tmp_path / "vault"
    vault.mkdir(mode=0o700)
    assert backup.last_drill(vault) is None
    assert "latest snapshot" in cli("drill", vault, success=False)
    assert backup.last_drill(vault)["fault"] == "missing" and not backup.last_drill(vault)["passed_at"]
    with closing(Store(source)):
        snapshot = vault / backup.create(source, vault, True)["snapshot"]
    cli("drill", vault)
    passed = backup.last_drill(vault)["at"]
    assert "stale" in cli("drill", vault, "--max-age-hours", "0", success=False)
    assert backup.last_drill(vault)["fault"] == "stale"
    snapshot.write_bytes(b"corrupt")
    assert "checksum" in cli("drill", vault, success=False)
    assert set(vault.iterdir()) == {snapshot, vault / backup.DRILLED}
    word = backup.last_drill(vault)
    assert (word["fault"], word["passed_at"]) == ("checksum", passed)  # the last one that passed is kept
    (vault / backup.DRILLED).write_text("[]")
    assert backup.last_drill(vault) is None
    vault.chmod(0o500)  # where it cannot leave word, the drill still fails for its own reason
    assert "0700" in cli("drill", vault, success=False)
    vault.chmod(0o700)


async def test_the_service_says_once_when_the_daily_snapshots_stop_arriving(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVISOR_BACKUP_DIR", "")
    assert Config.from_env().backup_dir is None
    monkeypatch.setenv("ADVISOR_BACKUP_DIR", " ~/copies ")
    assert Config.from_env().backup_dir == Path.home() / "copies"

    vault = tmp_path / "vault"
    engine = Engine(Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=True))

    def arrive(hours_ago):
        begun = (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime(backup.STAMP)
        snapshot = vault / f"advisor-{begun}-{'0' * 64}.sqlite3"
        snapshot.touch()
        return snapshot

    async def told():
        before = engine.store.scalar("SELECT COUNT(*) FROM alerts")
        assert await engine._backup_cycle() == 3600
        return [row["body"] for row in engine.store.query("SELECT body FROM alerts ORDER BY id")][before:]

    try:
        assert await told() == []  # nothing to watch until a directory is named
        engine.config = replace(engine.config, backup_dir=vault)
        [missing] = await told()  # not mounted, or never written to
        assert "找不到" in missing and await told() == []
        vault.mkdir()
        arrive(35)
        assert await told() == []  # last night's failed, and today's is not half a day late yet
        for snapshot in vault.iterdir():
            snapshot.unlink()
        arrive(37)
        [late] = await told()
        assert "此后没有新的" in late and await told() == []
        fresh = arrive(1)
        assert await told() == []
        fresh.unlink()
        assert await told() == []  # the same interruption as before
        engine.store.execute("UPDATE cache SET fetched_at = fetched_at - ?", (8 * 86400,))
        assert await told() == [late]  # and nobody has seen to it for a week
    finally:
        await engine.stop()


async def test_the_service_says_once_that_a_drill_failed_or_that_none_has_passed_for_a_week(
    tmp_path, monkeypatch
):
    vault = tmp_path / "vault"
    vault.mkdir()
    engine = Engine(Config("127.0.0.1", 0, tmp_path, "", "http://advisor.test", demo=True, backup_dir=vault))
    begun = (datetime.now(UTC) - timedelta(hours=1)).strftime(backup.STAMP)
    (vault / f"advisor-{begun}-{'0' * 64}.sqlite3").touch()

    def drilled(fault=None, **ago):
        monkeypatch.setattr(backup, "utcnow", lambda: datetime.now(UTC) - timedelta(**ago))
        backup._leave_word(vault, fault)

    async def told():
        before = engine.store.scalar("SELECT COUNT(*) FROM alerts")
        assert await engine._backup_cycle() == 3600
        return engine.store.query("SELECT title, body, deliveries FROM alerts ORDER BY id")[before:]

    try:
        assert await told() == []  # no drill has left word: the reader may not have set any up
        drilled(days=8, hours=1)
        [late] = await told()
        assert "没有按时" in late["title"] and "上次通过" in late["body"] and await told() == []
        drilled(days=7)
        assert await told() == []
        drilled("checksum", minutes=5)
        [failed] = await told()
        assert "没有通过" in failed["title"] and "校验和不符" in failed["body"]
        assert "上次通过" in failed["body"] and await told() == []
        drilled("checksum")
        assert len(await told()) == 1  # another drill, and it failed as well
        drilled()
        assert await told() == []

        # Found in the reader's quiet hours, it is said once they are over.
        drilled("database", minutes=1)
        engine.settings.update(
            {"alerts": {"quiet_enabled": True, "quiet_start": "00:00", "quiet_end": "23:59"}}
        )
        monkeypatch.setattr("advisor.engine.in_quiet_hours", lambda rules, moment: rules["quiet_enabled"])
        assert await told() == []
        engine.settings.update({"alerts": {"quiet_enabled": False}})
        assert "无法读取" in (await told())[0]["body"]
    finally:
        await engine.stop()


def test_failed_verification_never_publishes(tmp_path):
    source, vault = tmp_path / "db", tmp_path / "vault"
    vault.mkdir(mode=0o700)
    with closing(Store(source)) as live:
        live.execute("CREATE TABLE invalid (id INTEGER REFERENCES orders(id))")
        live.execute("PRAGMA foreign_keys=OFF")
        live.execute("INSERT INTO invalid VALUES (99)")
        with pytest.raises(sqlite3.DatabaseError):
            backup.create(source, vault, True)
    assert not list(vault.iterdir())


def test_refuse_exposed_wal_and_never_replace_existing_file(tmp_path):
    source = tmp_path / "db"
    vault = tmp_path / "vault"
    vault.mkdir(mode=0o700)
    with closing(Store(source)):
        wal = tmp_path / "db-wal"
        wal.chmod(0o640)
        with pytest.raises(backup.BackupError):
            backup.create(source, vault, True)
    assert not list(vault.iterdir())
    candidate = vault / "candidate"
    candidate.write_bytes(b"example")
    original = source.read_bytes()
    with pytest.raises(FileExistsError):
        backup._publish(candidate, source)
    assert source.read_bytes() == original


def test_recovery_revokes_old_logins_and_disables_writes_only_in_the_copy(tmp_path):
    from advisor.access import Gate

    vault, recovery = tmp_path / "vault", tmp_path / "recovery"
    for directory in (vault, recovery):
        directory.mkdir(mode=0o700)
    source = tmp_path / "original"
    with closing(Store(source)) as live:
        gate = Gate(live, "example-only")
        cookie = gate.issue()
        switches = {
            "enabled": True,
            "standing": True,
            "standing_on_media": True,
            "overnight": True,
            "max_order_pct": 10,
        }
        live.save_settings("trading", switches)
        live.save_settings("events", {"enabled": True, "paid": True, "daily_cents": 100})
        assert live.open_order(
            dict(symbol="EXAMPLE", client_order_id="original", account_id="demo", request={}, paper=True)
        )
        receipt = live.order("original")
        report = backup.create(source, vault, True)
        snapshot = vault / report["snapshot"]
        original = snapshot.read_bytes()
        assert backup.restore(snapshot, recovery) == report
        assert snapshot.read_bytes() == original
        assert gate.valid(cookie) and live.load_settings()["trading"] == switches
        with closing(Store(recovery / "recovered.sqlite3")) as copy:
            assert not Gate(copy, "example-only").valid(cookie)
            assert copy.load_settings()["trading"] == {
                "enabled": False,
                "standing": False,
                "standing_on_media": False,
                "overnight": False,
                "max_order_pct": 10,
            }
            assert copy.load_settings()["events"] == {"enabled": False, "paid": False, "daily_cents": 100}
            assert live.load_settings()["events"]["paid"]
            assert copy.order("original") == receipt


def test_a_snapshot_cannot_recreate_consent_or_prove_an_attempt_was_unsent(tmp_path):
    vault, recovery = tmp_path / "vault", tmp_path / "isolated"
    for folder in (vault, recovery):
        folder.mkdir(mode=0o700)
    source = tmp_path / "original"
    stamp = "2026-01-05T15:00:00Z"
    with closing(Store(source)) as live:
        standing = dict(
            symbol="EXAMPLE",
            advisory_id=1,
            step_id="s1",
            branch="due",
            account_id="demo",
            paper=True,
            condition="Test line",
            ticket={"side": "sell"},
            expires_at="2027-01-01T00:00:00Z",
        )
        claimed = live.add_standing(standing)
        armed = live.add_standing(standing | {"step_id": "t1"})
        assert live.claim_standing(claimed, "original-key")
        live.intraday_create("example", {}, {})
        live.intraday_progress("example", {}, "complete")
        grant = dict(id="grant", revision=1, terms="example", signed_at=stamp, account_id="demo", paper=True)
        assert live.intraday_activate("example", {"amount": 1}, mandate=grant)
        assert live.portfolio_authorise(
            grant | dict(paper=False, strategy="example", funding={}, context={}, seal="example")
        )
        assert live.intraday_add(
            dict(
                id="open",
                run_id="example",
                day="2026-01-05",
                symbol="OTHER",
                state="open",
                context={"entry_id": "original-entry"},
            )
        )
        live.alert_targets = lambda _: (
            None,
            {key: "example" for key in ("email", "webhook", "telegram", "push")},
        )
        notice = live.add_alert(dict(created_at=stamp, level="urgent", title="Example", body="Example"))
        for channel in ("email", "webhook", "telegram"):
            assert live.claim_delivery(notice, channel, 0, stamp, manual=False)
        assert live.finish_delivery(notice, "webhook", 1, "retry", "example", stamp)
        assert live.finish_delivery(notice, "telegram", 1, "ok", "ok")
        report = backup.create(source, vault, True)
        snapshot = vault / report["snapshot"]
        original = snapshot.read_bytes()
        assert backup.restore(snapshot, recovery) == report
        assert snapshot.read_bytes() == original
        assert live.standing_order(armed)["status"] == "armed"
        assert live.standing_order(claimed)["notice"] == "claimed"
        assert live.intraday_mandate() and live.portfolio_grants()
        assert len(live.due_deliveries(stamp)) == 2
    with closing(Store(recovery / "recovered.sqlite3")) as copy:
        assert not copy.due_deliveries(stamp) and not copy.interrupted_deliveries()
        assert {j["channel"]: j["status"] for j in copy.delivery_problems()} == {
            "email": "unknown",
            "webhook": "unknown",
            "push": "unknown",
        }
        assert copy.delivery(notice, "telegram")["status"] == "ok"
        assert not copy.intraday_mandate() and not copy.portfolio_grants() and not copy.intraday_active()
        position = copy.intraday_live("open")
        assert position["state"] == "blocked" and position["context"]["entry_id"] == "original-entry"
        assert copy.standing_order(armed)["status"] == "void"
        copy.orphan_firing_standing()
        row = copy.standing_order(claimed)
        assert row["status"] == "unknown" and row["client_order_id"] == "original-key"


def test_schema_is_stamped_after_upgrade_and_newer_files_are_left_untouched(tmp_path):
    from advisor.store import SCHEMA_VERSION

    path = tmp_path / "example"
    with closing(sqlite3.connect(path)) as legacy:
        legacy.execute("CREATE TABLE settings (section TEXT PRIMARY KEY, value TEXT NOT NULL)")
        legacy.execute("INSERT INTO settings VALUES('example','{}')")
        legacy.commit()
    with closing(Store(path)) as upgraded:
        assert upgraded.scalar("PRAGMA user_version") == SCHEMA_VERSION
        assert upgraded.load_settings()["example"] == {}
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    before = path.read_bytes()
    with pytest.raises(sqlite3.DatabaseError):
        Store(path)
    assert path.read_bytes() == before
    assert not path.with_name("example-wal").exists()

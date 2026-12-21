"""Seeded defects in the order path, to see which tests notice.

Not a test: pytest does not collect this file. Each defect is one small edit that breaks one
sentence of invariant 1 (AGENTS.md). For each, the working tree is copied to a throwaway directory,
the edit is made there, and the tests are run there. Nothing is changed here, and nothing is
committed anywhere.

    uv run python tests/order_defects.py                       # every defect, the whole suite
    uv run python tests/order_defects.py -- tests/test_order_sequences.py
    uv run python tests/order_defects.py --only 2 5a -- tests/test_order_sequences.py

A check nobody has seen fail proves little: run this after changing the tests it is aimed at.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# id -> (what is broken, [(file, the text as it stands, the text with the defect)])
DEFECTS: dict[str, tuple[str, list[tuple[str, str, str]]]] = {
    "1": (
        "Store.claim_standing always says the claim succeeded",
        [
            (
                "advisor/store.py",
                """            "WHERE id = ? AND status = 'armed'",
            (client_order_id, standing_id),
        )
        self._standing_written += cursor.rowcount
        return cursor.rowcount == 1
""",
                """            "WHERE id = ?",
            (client_order_id, standing_id),
        )
        self._standing_written += cursor.rowcount
        return True
""",
            )
        ],
    ),
    "2": (
        "Desk._once runs the work again for every repeat: no joining, no answer from the record",
        [
            (
                "advisor/trading.py",
                """        at_work = self._sending.get(confirmation)
        if at_work is None:
            held = self._prepared.get(confirmation)
            if held is None or held["symbol"] != symbol or held["kind"] != kind:
                return replay(symbol, confirmation)
            del self._prepared[confirmation]  # used: from here on it is this one piece of work
""",
                """        held = self._prepared.get(confirmation)
        if held is None or held["symbol"] != symbol or held["kind"] != kind:
            return replay(symbol, confirmation)
        if True:
            at_work = None
""",
            )
        ],
    ),
    "3": (
        "submit_plan goes on sending after one of its orders did not go through",
        [
            (
                "advisor/trading.py",
                """            if outcomes and outcomes[-1]["status"] != "submitted":
                outcome |= {
                    "status": "not_sent",
""",
                """            if False:
                outcome |= {
                    "status": "not_sent",
""",
            )
        ],
    ),
    "4": (
        "Desk._send takes silence and a 5xx for 'nothing was placed' (rejected, not unknown)",
        [
            (
                "advisor/trading.py",
                "            not_placed = isinstance(error, SourceError) and "
                "(error.refused or error.undelivered)\n",
                "            not_placed = isinstance(error, SourceError)\n",
            )
        ],
    ),
    "5a": (
        "Desk._place sends first: the orders row is written only once the broker has answered",
        [
            (
                "advisor/trading.py",
                """        if not self._store.open_order(record):
            return self._replay(symbol, request["client_order_id"])
        return await self._send(now.provider, now.account, symbol, request)

    async def _night_price(""",
                """        if self._store.order(request["client_order_id"]) is not None:
            return self._replay(symbol, request["client_order_id"])
        return await self._send(now.provider, now.account, symbol, request, record)

    async def _night_price(""",
            ),
            (
                "advisor/trading.py",
                """        request: dict[str, Any],
    ) -> dict[str, Any]:
        \"\"\"The one request that places the order, and the record of how it was answered.
""",
                """        request: dict[str, Any],
        late: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        \"\"\"The one request that places the order, and the record of how it was answered.
""",
            ),
            (
                "advisor/trading.py",
                """            else:
                order = await provider.submit_order(request)  # type: ignore[attr-defined]
""",
                """            else:
                try:
                    order = await provider.submit_order(request)  # type: ignore[attr-defined]
                except Exception:
                    if late:
                        self._store.open_order(late)
                    raise
                if late:
                    self._store.open_order(late)
""",
            ),
        ],
    ),
    "5b": (
        "Store.orphan_pending_orders leaves an order cut off mid-send as pending at start-up",
        [
            (
                "advisor/store.py",
                "detail = ?, updated_at = ? WHERE status = 'pending'\",\n",
                "detail = ?, updated_at = ? WHERE status = 'no such'\",\n",
            )
        ],
    ),
    "6": (
        "Desk._stood_in finds no puts: a stop confirmed in advance sells shares from under them",
        [
            (
                "advisor/trading.py",
                """        if not standing or standing["ticket"].get("side") != "sell":
            return None, None
        advisory = self._store.advisory(standing["advisory_id"]) or {}
""",
                """        if True:
            return None, None
        advisory = self._store.advisory(standing["advisory_id"]) or {}
""",
            )
        ],
    ),
    "7": (
        "Desk._unsettled_elsewhere sees nothing: an order of unknown fate blocks its own account only",
        [
            (
                "advisor/trading.py",
                """            if row["account_id"] and row["account_id"] != account.get("id")
""",
                """            if False
""",
            )
        ],
    ),
    "8": (
        "Desk.dismiss takes a lookup that missed for one in the account the order was sent to",
        [
            (
                "advisor/trading.py",
                "        if not self._same_account(row, before) or not self._same_account(row, after):",
                "        if False:",
            )
        ],
    ),
    "9": (
        "Store.settle_standing_found does nothing: an order found after silence is never followed",
        [
            (
                "advisor/store.py",
                """            "WHERE client_order_id = ? AND status IN ('unknown','awaiting_approval')",
            (status, detail[:500], iso(utcnow()), client_order_id),
""",
                """            "WHERE client_order_id = ? AND status = 'no such'",
            (status, detail[:500], iso(utcnow()), client_order_id),
""",
            )
        ],
    ),
}


def copy_of_the_tree(into: Path) -> None:
    """The files git knows of or would add, as they stand in the working tree."""
    listed = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT, check=True, capture_output=True
    ).stdout.split(b"\0")
    for name in sorted(path.decode() for path in listed if path):
        source = ROOT / name
        if source.is_file():
            (into / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, into / name)


def run(defect: str, pytest_args: list[str], keep: Path | None) -> tuple[str, list[str], str]:
    """One defect in one copy: the tests that went red there, and the last line pytest said."""
    with tempfile.TemporaryDirectory(prefix=f"order-defect-{defect}-") as scratch:
        copy = Path(scratch)
        copy_of_the_tree(copy)
        for name, before, after in DEFECTS[defect][1] if defect != "none" else ():
            text = (copy / name).read_text(encoding="utf-8")
            if text.count(before) != 1:
                raise SystemExit(f"defect {defect}: its place in {name} is gone - the code has changed")
            (copy / name).write_text(text.replace(before, after), encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
        subprocess.run(["uv", "sync", "--locked", "--quiet"], cwd=copy, check=True, env=env)
        where = subprocess.run(
            ["uv", "run", "python", "-c", "import advisor; print(advisor.__file__)"],
            cwd=copy,
            check=True,
            capture_output=True,
            text=True,
            env=env,
        ).stdout.strip()
        if Path(where).resolve().parent.parent != copy.resolve():
            raise SystemExit(f"defect {defect}: the tests would have run {where}, not the copy")
        command = ["uv", "run", "pytest", "-p", "no:cacheprovider", "-rfE", *pytest_args]
        done = subprocess.run(command, cwd=copy, capture_output=True, text=True, env=env)
        output = done.stdout + done.stderr
        if keep is not None:
            (keep / f"defect-{defect}.log").write_text(output, encoding="utf-8")
        red = sorted(set(re.findall(r"^(?:FAILED|ERROR) (\S+)", output, flags=re.MULTILINE)))
        lines = [line for line in output.strip().splitlines() if line.strip()]
        return defect, red, lines[-1] if lines else f"exit {done.returncode}"


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--only", nargs="*", help="defect ids; 'none' runs an unchanged copy")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--logs", type=Path, help="keep each run's output in this directory")
    parser.add_argument("pytest_args", nargs="*", help="after --: passed to pytest (default: the suite)")
    args = parser.parse_args()
    chosen = args.only or ["none", *DEFECTS]
    if args.logs:
        args.logs.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(lambda defect: run(defect, args.pytest_args, args.logs), chosen))
    for defect, red, last in results:
        what = DEFECTS[defect][0] if defect != "none" else "no defect (the copy as it is)"
        print(f"\n## {defect}: {what}\n   {last}")
        for name in red:
            print(f"   RED {name}")
        if not red:
            print("   all green")
    sys.exit(0)


if __name__ == "__main__":
    main()

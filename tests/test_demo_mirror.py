"""Run the mirror step with a fake GitHub CLI and two local reference files."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/demo.yml"
pytestmark = pytest.mark.skipif(not WORKFLOW.is_file(), reason="workflows excluded from source distribution")
OLD, FIRST, NEXT = (digit * 40 for digit in "abc")

# Only shell builtins are available. An accidental checkout, another ref or a
# force update cannot fall through to a real CLI, even on a developer machine.
FAKE_GH = r"""
gh() {
  case "$*" in
    'api repos/example/advisor/git/ref/heads/dev --jq .object.sha')
      read -r value <dev
      echo "$value"
      if [[ "$CASE" == "advance-before" ]]; then echo "$NEXT" >dev; fi ;;
    'api repos/example/advisor/git/ref/heads/demo --jq .object.sha')
      read -r value <demo
      echo "$value" ;;
    *)
      local target path=repos/example/advisor/git/refs/heads/demo
      read -r target <dev
      if [[ "$*" != "api --method PATCH $path -f sha=$target -F force=false --silent" ]]; then
        echo invalid >>requests
        return 1
      fi
      echo "$target" >>requests
      if [[ "$CASE" == "refused" ]]; then return 1; fi
      if [[ "$CASE" == "race" ]]; then
        echo "$NEXT" >dev
        echo "$NEXT" >demo
        return 1
      fi
      echo "$target" >demo
      if [[ "$CASE" == "advance-after" ]]; then echo "$NEXT" >dev; fi
      if [[ "$CASE" == "lost-receipt" ]]; then return 1; fi ;;
  esac
}
"""


def test_mirror_follows_dev_and_never_checks_out_pushed_code():
    config = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    assert config["on"]["push"]["branches"] == ["dev"]
    assert config["permissions"] == {"contents": "write"}
    assert config["concurrency"]["cancel-in-progress"] == "false"
    steps = config["jobs"]["mirror"]["steps"]
    assert len(steps) == 1 and "run" in steps[0] and "uses" not in steps[0]


@pytest.mark.skipif(os.name != "posix" or not shutil.which("bash"), reason="Linux runner step")
@pytest.mark.parametrize(
    "case, initial, expected, requests",
    [
        ("already", OLD, OLD, []),
        ("ordinary", FIRST, FIRST, [FIRST]),
        ("advance-before", FIRST, NEXT, [NEXT]),
        ("advance-after", FIRST, NEXT, [FIRST, NEXT]),
        ("race", FIRST, NEXT, [FIRST]),
        ("lost-receipt", FIRST, FIRST, [FIRST]),
        ("refused", FIRST, None, [FIRST]),
        ("malformed", "null", None, []),
    ],
)
def test_mirror_checks_live_tips_and_only_fast_forwards_demo(tmp_path, case, initial, expected, requests):
    step = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)["jobs"]["mirror"]["steps"][0]["run"]
    (tmp_path / "dev").write_text(initial + "\n")
    (tmp_path / "demo").write_text(OLD + "\n")
    (tmp_path / "requests").touch()
    result = subprocess.run(
        [shutil.which("bash"), "--noprofile", "--norc", "-c", FAKE_GH + step],
        env={"PATH": str(tmp_path), "GITHUB_REPOSITORY": "example/advisor", "CASE": case, "NEXT": NEXT},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert (result.returncode == 0) == bool(expected), result.stdout + result.stderr
    assert (tmp_path / "requests").read_text().splitlines() == requests
    assert (tmp_path / "demo").read_text().strip() == (expected or OLD)
    if expected:
        assert (tmp_path / "dev").read_text().strip() == expected
        assert "Synced demo to " + expected in result.stdout
        assert "verified" not in result.stdout.lower()  # ci.yml says that, once its checks have ended

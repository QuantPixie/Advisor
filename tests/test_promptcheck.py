import json

import pytest
from support.promptcheck import CASES, compare, example, read


def test_synthetic_answers_keep_missing_cases_and_report_paired_changes():
    clean = example()
    changed = example()
    answers = changed["answers"]
    answers["default"]["effect"] = "none"
    answers["repeat"]["effect"] = "rethink"
    del answers["namesake"]
    answers["rumor"]["checks"][0]["holds"] = "yes"
    answers["opened"] = None
    answers["growth"]["quote"] = "Revenue growth was 125% year over year."
    report = compare(clean, changed)
    assert report["before"]["counts"] == {"pass": len(CASES)}
    assert report["after"]["total"] == 6
    assert report["after"]["omitted"] == ["namesake"]
    assert report["after"]["counts"] == {
        "miss": 1,
        "false_alarm": 1,
        "wrong_outcome": 1,
        "no_answer": 2,
        "bad_quote": 1,
    }
    assert report["regressions"] == list(CASES)
    assert compare(changed, clean)["improvements"] == list(CASES)


def test_invalid_or_absent_checks_are_not_evidence_of_uncertainty():
    run = example()
    run["answers"]["rumor"]["checks"] = []
    run["answers"]["default"] = {}
    run["answers"]["growth"]["source"] = "其他公司"
    result = compare(example(), run)["after"]["cases"]
    assert result["rumor"] == result["default"] == "invalid"
    assert result["growth"] == "bad_quote"


def test_comparison_rejects_mismatched_batches(tmp_path):
    path = tmp_path / "run.json"
    run = example()
    path.write_text(json.dumps(run))
    assert read(path) == run
    for bad in (run | {"suite": "other"}, run | {"answers": {"typo": None}}):
        path.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            read(path)
    path.write_text('{"answers": {}, "answers": {}}')
    with pytest.raises(ValueError, match="duplicate"):
        read(path)

"""Offline checks for the paired candidate and control report."""

import json
from pathlib import Path

from test_migration import TASK_ID

from evaluation.paired_report import SCHEMA_VERSION, compare, report

OTHER_TASK = "banking-finance/compare-credit-agreement-against-term-sheet"
THIRD_TASK = "data-privacy-cybersecurity/summarize-new-gdpr-enforcement-guidance"
PINNED = {
    "model": "us.anthropic.claude-sonnet-5-5",
    "region": "us-east-1",
    "max_output_tokens": 128000,
    "max_turns": 200,
    "temperature": None,
    "sandbox_image": "sha256:fixture",
    "system_prompt_sha256": "abc",
    "task_sha256": "def",
}


def write_run(
    results_dir: Path,
    harness: str,
    suite_id: str,
    task: str,
    verdicts: dict[str, str],
    *,
    tools=("bash", "finish"),
    agent_cost=1.0,
    seconds=60.0,
    started_at="2026-11-23T00:00:00+00:00",
    pinned=None,
) -> Path:
    run_dir = results_dir / harness / task / suite_id
    run_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"{harness}/{task}/{suite_id}"
    (run_dir / "config.json").write_text(
        json.dumps(
            {
                **(pinned or PINNED),
                "harness": harness,
                "task": task,
                "run_id": run_id,
                "tools": list(tools),
                "started_at": started_at,
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "metrics.json").write_text(
        json.dumps(
            {
                "agent_cost_usd": agent_cost,
                "wall_clock_seconds": seconds,
                "output_tokens": 100,
                "model_calls": [{}, {}],
            }
        ),
        encoding="utf-8",
    )
    passed = sum(verdict == "pass" for verdict in verdicts.values())
    (run_dir / "scores.json").write_text(
        json.dumps(
            {
                "comparison_eligible": True,
                "evaluation_status": "scored",
                "n_passed": passed,
                "n_criteria": len(verdicts),
                "all_pass": passed == len(verdicts),
                "n_grading_errors": 0,
                "judge_cost_usd": 2.0,
                "judge_model": "us.openai.gpt-6.2-sol",
                "judge_settings": {"turn_limit": 3},
                "judge_profile": "bedrock-single",
                "sandbox_image": "sha256:fixture",
                "criteria_results": [
                    {"id": cid, "title": f"Criterion {cid}", "verdict": verdict}
                    for cid, verdict in verdicts.items()
                ],
            }
        ),
        encoding="utf-8",
    )
    return run_dir


def test_criterion_changes_are_listed_per_task(tmp_path):
    write_run(
        tmp_path, "harness-2", "control-1", TASK_ID, {"C-1": "pass", "C-2": "pass"}
    )
    write_run(
        tmp_path,
        "harness-7",
        "candidate-1",
        TASK_ID,
        {"C-1": "pass", "C-2": "fail"},
        tools=("bash", "finish", "render_docx"),
    )
    tasks, issues = compare(
        tmp_path, ("harness-7", "candidate-1"), ("harness-2", "control-1")
    )
    assert not issues
    entry = tasks[TASK_ID]
    assert entry["criterion_change"] == -1
    assert entry["criterion_changes"] == [
        {"id": "C-2", "title": "Criterion C-2", "control": "pass", "candidate": "fail"}
    ]


def test_a_changed_pinned_setting_is_reported(tmp_path):
    write_run(tmp_path, "harness-2", "control-1", TASK_ID, {"C-1": "pass"})
    write_run(
        tmp_path,
        "harness-7",
        "candidate-1",
        TASK_ID,
        {"C-1": "pass"},
        pinned={**PINNED, "max_output_tokens": 64000},
    )
    _, issues = compare(
        tmp_path, ("harness-7", "candidate-1"), ("harness-2", "control-1")
    )
    assert issues == [f"{TASK_ID}: max_output_tokens differs between the arms"]


def test_a_criterion_flipping_only_sometimes_is_not_counted_as_consistent(tmp_path):
    for repeat, candidate in enumerate((("fail", "fail"), ("pass", "fail")), start=1):
        write_run(
            tmp_path,
            "harness-2",
            f"control-{repeat}",
            TASK_ID,
            {"C-1": "pass", "C-2": "pass"},
        )
        write_run(
            tmp_path,
            "harness-7",
            f"candidate-{repeat}",
            TASK_ID,
            {"C-1": candidate[0], "C-2": candidate[1]},
        )
    summary = report(
        tmp_path,
        "harness-7",
        "harness-2",
        [("candidate-1", "control-1"), ("candidate-2", "control-2")],
    )
    by_criterion = summary["by_criterion"]
    # C-2 fails in both repeats; C-1 only in the first.
    assert by_criterion["criteria_differing_in_any_repeat"] == 2
    assert by_criterion["criteria_differing_in_every_repeat_same_way"] == 1
    assert [row["id"] for row in by_criterion["consistent"]] == ["C-2"]
    assert summary["schema_version"] == SCHEMA_VERSION
    assert summary["quality"]["criterion_change"]["repeats"] == [-2, -1]


def test_unrecorded_spend_is_kept_separate_from_zero(tmp_path):
    write_run(tmp_path, "harness-2", "control-1", TASK_ID, {"C-1": "pass"})
    write_run(
        tmp_path, "harness-7", "candidate-1", TASK_ID, {"C-1": "pass"}, agent_cost=None
    )
    summary = report(tmp_path, "harness-7", "harness-2", [("candidate-1", "control-1")])
    totals = summary["by_repeat"][0]["candidate"]
    assert totals["agent_cost_usd"] == 0.0
    assert totals["runs_with_unrecorded_agent_cost"] == [
        f"harness-7/{TASK_ID}/candidate-1"
    ]


def test_archived_attempts_are_reported_apart_from_the_suite(tmp_path):
    write_run(tmp_path, "harness-2", "control-1", TASK_ID, {"C-1": "pass"})
    write_run(tmp_path, "harness-7", "candidate-1", TASK_ID, {"C-1": "pass"})
    archived = (
        tmp_path
        / "suites"
        / "harness-7"
        / "candidate-1"
        / "interrupted"
        / TASK_ID
        / "x"
    )
    archived.mkdir(parents=True)
    (archived / "metrics.json").write_text(
        json.dumps(
            {
                "finish_reason": "error",
                "error": "Read timed out.",
                "model_calls": [
                    {"cost_usd": 0.25},
                    {"cost_usd": None, "error_type": "ReadTimeoutError"},
                ],
            }
        ),
        encoding="utf-8",
    )
    summary = report(tmp_path, "harness-7", "harness-2", [("candidate-1", "control-1")])
    attempts = summary["by_repeat"][0]["archived_attempts"]
    assert len(attempts) == 1 and attempts[0]["finish_reason"] == "error"
    # One call priced, one timed out with no usage: the priced sum is a floor,
    # not the attempt's total, so the total stays unrecorded.
    assert attempts[0]["priced_calls_usd"] == 0.25
    assert attempts[0]["unpriced_calls"] == 1
    assert attempts[0]["unpriced_call_errors"] == ["ReadTimeoutError"]
    assert attempts[0]["agent_cost_usd"] is None
    assert summary["spend"]["archived_attempt_priced_calls_usd"] == 0.25
    assert summary["spend"]["archived_attempts_with_unpriced_calls"] == [
        attempts[0]["path"]
    ]
    assert summary["spend"]["archived_attempts_with_unrecorded_total"] == [
        attempts[0]["path"]
    ]
    # The archived attempt must not appear as an eleventh task.
    assert summary["by_repeat"][0]["candidate"]["tasks"] == 1


def test_task_duration_percentiles_use_the_recorded_runs(tmp_path):
    for task, seconds in ((TASK_ID, 60.0), (OTHER_TASK, 300.0), (THIRD_TASK, 600.0)):
        write_run(
            tmp_path, "harness-2", "control-1", task, {"C-1": "pass"}, seconds=seconds
        )
        write_run(
            tmp_path, "harness-7", "candidate-1", task, {"C-1": "pass"}, seconds=seconds
        )
    summary = report(tmp_path, "harness-7", "harness-2", [("candidate-1", "control-1")])
    totals = summary["by_repeat"][0]["candidate"]
    assert totals["median_task_seconds"] == 300.0
    assert totals["p90_task_seconds"] == 600.0
    assert totals["wall_clock_seconds"] == 960.0


def test_unrecorded_code_revisions_are_counted(tmp_path):
    write_run(tmp_path, "harness-2", "control-1", TASK_ID, {"C-1": "pass"})
    write_run(
        tmp_path,
        "harness-7",
        "candidate-1",
        TASK_ID,
        {"C-1": "pass"},
        pinned={
            **PINNED,
            "code_revision": {"commit": "abc123", "clean_worktree": True},
        },
    )
    summary = report(tmp_path, "harness-7", "harness-2", [("candidate-1", "control-1")])
    provenance = summary["provenance"]
    assert provenance["code_revisions"] == ["abc123"]
    assert provenance["runs_without_a_recorded_revision"] == 1
    assert provenance["revisions_with_a_dirty_worktree"] == []
    # A revision recorded on one arm only is also a pinned-control mismatch.
    assert summary["controls"]["issues"] == [
        f"{TASK_ID}: code_revision differs between the arms"
    ]


def test_a_dirty_worktree_is_reported(tmp_path):
    revision = {"commit": "abc123", "clean_worktree": False}
    for harness, suite in (("harness-2", "control-1"), ("harness-7", "candidate-1")):
        write_run(
            tmp_path,
            harness,
            suite,
            TASK_ID,
            {"C-1": "pass"},
            pinned={**PINNED, "code_revision": revision},
        )
    summary = report(tmp_path, "harness-7", "harness-2", [("candidate-1", "control-1")])
    assert summary["controls"]["match"]
    assert summary["provenance"]["revisions_with_a_dirty_worktree"] == ["abc123"]

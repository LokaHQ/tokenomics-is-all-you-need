"""Offline checks for the renderer adoption and build-loop report."""

import json
from pathlib import Path

from test_migration import TASK_ID

from evaluation.renderer_report import inspect_run, report

MEMO = "discrepancy-analysis-memo.docx"
OUTPUT = "/workspace/output"


def tool_use(name, **arguments):
    return {
        "role": "assistant",
        "content": [{"toolUse": {"name": name, "input": arguments}}],
    }


def write_run(run_dir: Path, messages: list[dict], events: list[dict]) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "metrics.json").write_text(
        json.dumps({"tool_events": events, "output_tokens": 10, "agent_cost_usd": 1.0}),
        encoding="utf-8",
    )
    (run_dir / "transcript.jsonl").write_text(
        "\n".join(json.dumps(message) for message in messages), encoding="utf-8"
    )
    return run_dir


def test_renderer_use_is_counted_and_reading_turns_are_not(tmp_path):
    messages = [
        {"role": "user", "content": [{"text": "go"}]},
        tool_use("read_document", path="/workspace/documents/letter.docx"),
        tool_use("write", path="/workspace/memo.md", content="# Memo"),
        tool_use("render_docx", markdown_path="/workspace/memo.md", filename=MEMO),
        tool_use("finish", summary="done"),
    ]
    events = [{"name": "render_docx", "status": "success"}]
    result = inspect_run(write_run(tmp_path / "run", messages, events), (MEMO,))
    assert result["renderer_used"] and result["renderer_calls"] == 1
    assert result["renderer_failures"] == 0
    assert result["shell_fallbacks"] == 0
    # The read_document turn precedes the first build activity and is excluded.
    assert result["build_and_repair_turns"] == 3


def test_shell_build_is_a_fallback_and_standalone_validation_is_not(tmp_path):
    messages = [
        tool_use("bash", command=f"python generate_from_md.py memo.md {OUTPUT}/{MEMO}"),
        tool_use("bash", command=f"python validate.py {OUTPUT}/{MEMO}"),
        tool_use("bash", command="grep -n 'SOFR' /workspace/documents/terms.txt"),
    ]
    result = inspect_run(write_run(tmp_path / "run", messages, []), (MEMO,))
    assert result["shell_fallbacks"] == 1
    assert result["manual_validations"] == 1
    assert not result["renderer_used"]
    assert not result["fallback_after_renderer_failure"]


def test_failed_renderer_followed_by_shell_is_flagged(tmp_path):
    messages = [
        tool_use("render_docx", markdown_path="/workspace/memo.md", filename=MEMO),
        tool_use("bash", command=f"python generate_from_md.py memo.md {OUTPUT}/{MEMO}"),
    ]
    events = [{"name": "render_docx", "status": "error"}]
    result = inspect_run(write_run(tmp_path / "run", messages, events), (MEMO,))
    assert result["renderer_failures"] == 1
    assert result["shell_fallbacks"] == 1
    assert result["fallback_after_renderer_failure"]


def test_report_groups_tasks_by_spreadsheet_sources(tmp_path):
    run_id = f"harness-7/{TASK_ID}/suite-1"
    run_dir = write_run(
        tmp_path / run_id,
        [tool_use("render_docx", markdown_path="/workspace/memo.md", filename=MEMO)],
        [{"name": "render_docx", "status": "success"}],
    )
    (run_dir / "config.json").write_text(
        json.dumps({"harness": "harness-7", "run_id": run_id, "task": TASK_ID}),
        encoding="utf-8",
    )
    summary = report(tmp_path, "harness-7", "suite-1")
    assert summary["tasks_scored"] == 1
    assert summary["tasks_using_renderer"] == 1
    # One task out of ten is below the recorded threshold for weak adoption.
    assert summary["adoption_is_weak"]
    assert summary["by_source_type"]["document_sources_only"]["tasks"] == 1
    assert summary["by_source_type"]["spreadsheet_sources"]["tasks"] == 0


def write_config(run_dir: Path, harness: str, run_id: str) -> None:
    (run_dir / "config.json").write_text(
        json.dumps({"harness": harness, "run_id": run_id, "task": TASK_ID}),
        encoding="utf-8",
    )


def write_scores(run_dir: Path, passed: int, total: int) -> None:
    (run_dir / "scores.json").write_text(
        json.dumps(
            {
                "n_passed": passed,
                "n_criteria": total,
                "all_pass": passed == total,
                "judge_cost_usd": 2.0,
                "comparison_eligible": True,
            }
        ),
        encoding="utf-8",
    )


def test_archived_attempts_are_left_out_of_the_report(tmp_path):
    run_id = f"harness-7/{TASK_ID}/suite-1"
    live = write_run(
        tmp_path / run_id,
        [tool_use("render_docx", markdown_path="/workspace/memo.md", filename=MEMO)],
        [{"name": "render_docx", "status": "success"}],
    )
    write_config(live, "harness-7", run_id)
    archived = write_run(
        tmp_path / "suites" / "harness-7" / "suite-1" / "interrupted" / TASK_ID / "x",
        [tool_use("bash", command=f"python generate_from_md.py m.md {OUTPUT}/{MEMO}")],
        [],
    )
    write_config(archived, "harness-7", run_id)
    summary = report(tmp_path, "harness-7", "suite-1")
    # The archived attempt shares the suite ID but must not count as a second task.
    assert summary["tasks_scored"] == 1
    assert summary["shell_fallbacks"] == 0


def test_paired_control_reports_the_criterion_change(tmp_path):
    run_id = f"harness-7/{TASK_ID}/suite-1"
    candidate = write_run(
        tmp_path / run_id,
        [tool_use("render_docx", markdown_path="/workspace/memo.md", filename=MEMO)],
        [{"name": "render_docx", "status": "success"}],
    )
    write_config(candidate, "harness-7", run_id)
    write_scores(candidate, 30, 33)
    control_id = f"harness-2/{TASK_ID}/suite-0"
    control = write_run(tmp_path / control_id, [], [])
    write_config(control, "harness-2", control_id)
    write_scores(control, 32, 33)
    summary = report(tmp_path, "harness-7", "suite-1", "harness-2", "suite-0")
    assert summary["by_task"][TASK_ID]["control"]["criterion_change"] == -2
    group = summary["by_source_type"]["document_sources_only"]
    assert group["passed_criteria"] == 30
    assert group["control"]["passed_criteria"] == 32
    assert group["criterion_change"] == -2

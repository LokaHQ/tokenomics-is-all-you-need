"""Report renderer adoption, shell fallbacks and build turns for one suite."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDERER = "render_docx"
BUILD_SCRIPTS = ("generate_from_md.py", "soffice")
VALIDATE_SCRIPT = "validate.py"
OUTPUT = "/workspace/output"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _messages(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _commands(block: dict) -> str:
    """Return the shell command of a tool use, or an empty string."""
    use = block.get("toolUse") or {}
    if use.get("name") != "bash":
        return ""
    return str((use.get("input") or {}).get("command", ""))


def _is_fallback(command: str) -> bool:
    """A shell command that produces a deliverable without the renderer."""
    return OUTPUT in command and any(name in command for name in BUILD_SCRIPTS)


def _is_manual_validation(command: str) -> bool:
    """A shell command that only validates an existing deliverable."""
    return VALIDATE_SCRIPT in command and not _is_fallback(command)


def _builds_deliverable(block: dict, deliverables: tuple[str, ...]) -> bool:
    """Whether one tool use produces, re-produces or validates the deliverable."""
    use = block.get("toolUse") or {}
    name = use.get("name")
    if name == RENDERER:
        return True
    if name == "bash":
        command = _commands(block)
        return _is_fallback(command) or _is_manual_validation(command)
    if name in {"write", "edit"}:
        target = str((use.get("input") or {}).get("path", ""))
        return target.endswith(".md") or any(d in target for d in deliverables)
    return False


def inspect_run(run_dir: Path, deliverables: tuple[str, ...]) -> dict:
    """Count renderer use, shell fallbacks, build turns and scores for one task run."""
    metrics = (
        _load(run_dir / "metrics.json") if (run_dir / "metrics.json").is_file() else {}
    )
    scores = (
        _load(run_dir / "scores.json") if (run_dir / "scores.json").is_file() else {}
    )
    events = metrics.get("tool_events") or []
    renderer_calls = sum(event.get("name") == RENDERER for event in events)
    renderer_failures = sum(
        event.get("name") == RENDERER and event.get("status") != "success"
        for event in events
    )

    fallbacks = manual_validations = build_turns = 0
    building = False
    fallback_after_failure = False
    renderer_failed_yet = False
    for message in _messages(run_dir / "transcript.jsonl"):
        if message.get("role") != "assistant":
            continue
        blocks = message.get("content") or []
        turn_builds = False
        for block in blocks:
            command = _commands(block)
            if _is_fallback(command):
                fallbacks += 1
                fallback_after_failure = fallback_after_failure or renderer_failed_yet
            elif _is_manual_validation(command):
                manual_validations += 1
            if (block.get("toolUse") or {}).get("name") == RENDERER:
                renderer_failed_yet = renderer_failed_yet or renderer_failures > 0
            turn_builds = turn_builds or _builds_deliverable(block, deliverables)
        building = building or turn_builds
        if building:
            build_turns += 1

    return {
        "renderer_calls": renderer_calls,
        "renderer_failures": renderer_failures,
        "renderer_used": renderer_calls > 0,
        "shell_fallbacks": fallbacks,
        "fallback_after_renderer_failure": fallback_after_failure,
        "manual_validations": manual_validations,
        "build_and_repair_turns": build_turns,
        "output_tokens": metrics.get("output_tokens"),
        "agent_cost_usd": metrics.get("agent_cost_usd"),
        "judge_cost_usd": scores.get("judge_cost_usd"),
        "passed_criteria": scores.get("n_passed"),
        "total_criteria": scores.get("n_criteria"),
        "all_pass": scores.get("all_pass"),
        "eligible": bool(scores.get("comparison_eligible")),
    }


def _collect(results_dir: Path, harness: str, suite_id: str) -> dict:
    """Inspect every live run of one suite, keyed by task, ignoring archived attempts."""
    tasks = {}
    for config_path in sorted(results_dir.rglob("config.json")):
        if config_path.is_relative_to(results_dir / "suites"):
            continue
        config = _load(config_path)
        if config.get("harness") != harness:
            continue
        if not config.get("run_id", "").endswith(f"/{suite_id}"):
            continue
        task = config["task"]
        task_dir = ROOT / "tasks" / task
        definition = _load(task_dir / "task.json")
        deliverables = tuple(definition.get("deliverables") or ())
        entry = inspect_run(config_path.parent, deliverables)
        entry["has_spreadsheet_source"] = any(
            source.suffix.lower() == ".xlsx"
            for source in (task_dir / "documents").glob("*")
        )
        tasks[task] = entry
    return tasks


def _totals(rows: list[dict]) -> dict:
    """Sum renderer use, quality and spend across one group of task runs."""
    return {
        "tasks": len(rows),
        "tasks_using_renderer": sum(row["renderer_used"] for row in rows),
        "passed_criteria": sum(row["passed_criteria"] or 0 for row in rows),
        "total_criteria": sum(row["total_criteria"] or 0 for row in rows),
        "all_pass_tasks": sum(bool(row["all_pass"]) for row in rows),
        "agent_cost_usd": sum(row["agent_cost_usd"] or 0.0 for row in rows),
        "judge_cost_usd": sum(row["judge_cost_usd"] or 0.0 for row in rows),
        "output_tokens": sum(row["output_tokens"] or 0 for row in rows),
        "build_and_repair_turns": sum(row["build_and_repair_turns"] for row in rows),
    }


def report(
    results_dir: Path,
    harness: str,
    suite_id: str,
    control_harness: str | None = None,
    control_suite_id: str | None = None,
) -> dict:
    """Aggregate renderer behaviour and paired quality for one suite, by source type."""
    tasks = _collect(results_dir, harness, suite_id)
    control = (
        _collect(results_dir, control_harness, control_suite_id)
        if control_harness and control_suite_id
        else {}
    )
    for task, entry in tasks.items():
        other = control.get(task)
        entry["control"] = (
            None
            if other is None
            else {
                "passed_criteria": other["passed_criteria"],
                "total_criteria": other["total_criteria"],
                "all_pass": other["all_pass"],
                "agent_cost_usd": other["agent_cost_usd"],
                "judge_cost_usd": other["judge_cost_usd"],
                "output_tokens": other["output_tokens"],
                "criterion_change": (entry["passed_criteria"] or 0)
                - (other["passed_criteria"] or 0),
            }
        )

    used = [entry for entry in tasks.values() if entry["renderer_used"]]
    return {
        "harness": harness,
        "suite_id": suite_id,
        "tasks_scored": len(tasks),
        "tasks_using_renderer": len(used),
        "adoption_is_weak": len(tasks) > 0 and len(used) < 8,
        "renderer_calls": sum(entry["renderer_calls"] for entry in tasks.values()),
        "renderer_failures": sum(
            entry["renderer_failures"] for entry in tasks.values()
        ),
        "shell_fallbacks": sum(entry["shell_fallbacks"] for entry in tasks.values()),
        "manual_validations": sum(
            entry["manual_validations"] for entry in tasks.values()
        ),
        "build_and_repair_turns": sum(
            entry["build_and_repair_turns"] for entry in tasks.values()
        ),
        "by_source_type": {
            group: dict(
                _totals(rows),
                control=_totals([control[task] for task in names if task in control])
                if control
                else None,
                criterion_change=sum(row["passed_criteria"] or 0 for row in rows)
                - sum(
                    control[task]["passed_criteria"] or 0
                    for task in names
                    if task in control
                )
                if control
                else None,
            )
            for group, names, rows in (
                (
                    "spreadsheet_sources",
                    [t for t, e in tasks.items() if e["has_spreadsheet_source"]],
                    [e for e in tasks.values() if e["has_spreadsheet_source"]],
                ),
                (
                    "document_sources_only",
                    [t for t, e in tasks.items() if not e["has_spreadsheet_source"]],
                    [e for e in tasks.values() if not e["has_spreadsheet_source"]],
                ),
            )
        },
        "by_task": tasks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", required=True)
    parser.add_argument("--suite-id", required=True)
    parser.add_argument("--control-harness", help="Paired control arm for this suite")
    parser.add_argument("--control-suite-id", help="Suite ID of the paired control arm")
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if bool(args.control_harness) != bool(args.control_suite_id):
        parser.error("Pairing needs both --control-harness and --control-suite-id")
    rendered = (
        json.dumps(
            report(
                args.results_dir,
                args.harness,
                args.suite_id,
                args.control_harness,
                args.control_suite_id,
            ),
            indent=2,
        )
        + "\n"
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

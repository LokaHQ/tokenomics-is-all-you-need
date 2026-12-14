"""Summarize a single harness and judge cohort without mixing failed runs."""

import argparse
import json
from collections import Counter
from pathlib import Path

from evaluation.telemetry import summarize_model_timing

ROOT = Path(__file__).resolve().parents[1]


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def summarize(
    results_dir: Path, harness: str, judge_model: str, suite_id: str | None = None
) -> dict:
    """Aggregate one run per task for a reproducible comparison cohort."""
    expected = {
        path.parent.relative_to(ROOT / "tasks").as_posix()
        for path in (ROOT / "tasks").rglob("task.json")
    }
    if suite_id is not None:
        manifest_path = results_dir / "suites" / harness / suite_id / "manifest.json"
        if manifest_path.is_file():
            manifest = _load(manifest_path)
            if "tasks" in manifest:
                selected = manifest["tasks"]
                if (
                    not isinstance(selected, list)
                    or not selected
                    or not all(isinstance(t, str) for t in selected)
                    or len(set(selected)) != len(selected)
                    or set(selected) - expected
                ):
                    raise ValueError("Suite manifest has an invalid declared task set")
                expected = set(selected)
    runs = []
    for config_path in results_dir.rglob("config.json"):
        if config_path.is_relative_to(results_dir / "suites"):
            continue
        config = _load(config_path)
        if config.get("harness") != harness:
            continue
        if suite_id is not None and not config.get("run_id", "").endswith(
            f"/{suite_id}"
        ):
            continue
        run_dir = config_path.parent
        metrics = (
            _load(run_dir / "metrics.json")
            if (run_dir / "metrics.json").exists()
            else {}
        )
        score = (
            _load(run_dir / "scores.json") if (run_dir / "scores.json").exists() else {}
        )
        if score and score.get("judge_model") != judge_model:
            score = {}
        runs.append({"config": config, "metrics": metrics, "score": score})

    eligible = [run for run in runs if run["score"].get("comparison_eligible")]
    passing_tasks = sum(run["score"]["all_pass"] for run in eligible)
    passed_criteria = sum(run["score"]["n_passed"] for run in eligible)
    total_criteria = sum(run["score"]["n_criteria"] for run in eligible)
    agent_costs = [run["metrics"].get("agent_cost_usd") for run in eligible]
    judge_costs = [run["score"].get("judge_cost_usd") for run in eligible]
    failed = [run for run in runs if not run["score"].get("comparison_eligible")]
    failed_agent_costs = [run["metrics"].get("agent_cost_usd") for run in failed]
    failed_judge_costs = [run["score"].get("judge_cost_usd") for run in failed]
    total_agent_cost = (
        sum(agent_costs) if all(x is not None for x in agent_costs) else None
    )
    total_judge_cost = (
        sum(judge_costs) if all(x is not None for x in judge_costs) else None
    )
    task_counts = Counter(run["config"]["task"] for run in runs)
    timing_calls = [
        call for run in eligible for call in run["metrics"].get("model_calls", [])
    ]
    timing_summary = summarize_model_timing(timing_calls)
    timing_summary["runs_with_model_calls"] = sum(
        bool(run["metrics"].get("model_calls")) for run in eligible
    )
    if timing_summary["runs_with_model_calls"] != len(eligible):
        for field in (
            "time_to_first_content_seconds",
            "after_first_content_seconds",
            "bedrock_reported_latency_seconds",
        ):
            timing_summary[field] = None
    failures = Counter()
    for run in runs:
        if run["score"].get("comparison_eligible"):
            continue
        metrics, score = run["metrics"], run["score"]
        if not score:
            failures["unscored"] += 1
        elif score.get("evaluation_status") == "infrastructure_error":
            failures["infrastructure"] += 1
        elif score.get("evaluation_status") == "grading_error":
            failures["grading"] += 1
        elif metrics.get("cache_policy_violation"):
            failures["cache_policy"] += 1
        else:
            failures["other"] += 1

    judge_settings = {
        json.dumps(run["score"].get("judge_settings", {}), sort_keys=True)
        for run in eligible
    }
    execution_settings = {
        json.dumps(
            {
                key: run["config"].get(key)
                for key in (
                    "model",
                    "temperature",
                    "reasoning_effort",
                    "max_output_tokens",
                    "max_turns",
                    "max_total_tokens",
                    "bedrock_read_timeout_seconds",
                    "sandbox_image",
                    "sandbox_limits",
                    "cache_policy",
                    "prompt_cache",
                    "cache_reuse",
                    "tools",
                    "system_prompt_sha256",
                    "experiment",
                    "document_tools_sha256",
                    "tool_sha256",
                )
            },
            sort_keys=True,
        )
        for run in eligible
    }
    return {
        "harness": harness,
        "judge_model": judge_model,
        "suite_id": suite_id,
        "expected_tasks": len(expected),
        "runs": len(runs),
        "eligible_runs": len(eligible),
        "missing_tasks": sorted(expected - task_counts.keys()),
        "duplicate_tasks": sorted(
            task for task, count in task_counts.items() if count > 1
        ),
        "comparison_ready": bool(eligible)
        and len(eligible) == len(expected)
        and len(runs) == len(expected)
        and set(task_counts) == expected
        and all(count == 1 for count in task_counts.values())
        and len(judge_settings) == 1
        and len(execution_settings) == 1
        and total_agent_cost is not None
        and total_judge_cost is not None,
        "failure_counts": dict(failures),
        "quality": {
            "all_pass_tasks": passing_tasks,
            "all_pass_denominator": len(eligible),
            "task_all_pass_rate": passing_tasks / len(eligible) if eligible else None,
            "passed_criteria": passed_criteria,
            "criterion_denominator": total_criteria,
            "criterion_pass_rate": passed_criteria / total_criteria
            if total_criteria
            else None,
        },
        "usage": {
            "input_tokens": sum(
                run["metrics"].get("input_tokens", 0) for run in eligible
            ),
            "output_tokens": sum(
                run["metrics"].get("output_tokens", 0) for run in eligible
            ),
            "cache_read_tokens": sum(
                run["metrics"].get("cache_read_tokens", 0) for run in eligible
            ),
            "cache_write_tokens": sum(
                run["metrics"].get("cache_write_tokens", 0) for run in eligible
            ),
            "context_tokens": sum(
                run["metrics"].get("input_tokens", 0)
                + run["metrics"].get("cache_read_tokens", 0)
                + run["metrics"].get("cache_write_tokens", 0)
                for run in eligible
            ),
            "wall_clock_seconds": sum(
                run["metrics"].get("wall_clock_seconds", 0) for run in eligible
            ),
            "evaluation_wall_clock_seconds": sum(
                run["score"].get("evaluation_wall_clock_seconds", 0) for run in eligible
            ),
        },
        "model_wait_detail": timing_summary,
        "cost": {
            "agent_usd": total_agent_cost,
            "judge_usd": total_judge_cost,
            "ineligible_agent_usd": sum(failed_agent_costs)
            if all(x is not None for x in failed_agent_costs)
            else None,
            "ineligible_judge_usd": sum(failed_judge_costs)
            if all(x is not None for x in failed_judge_costs)
            else None,
            "agent_cost_per_all_pass_task_usd": total_agent_cost / passing_tasks
            if total_agent_cost is not None and passing_tasks
            else None,
            "agent_cost_per_passed_criterion_usd": total_agent_cost / passed_criteria
            if total_agent_cost is not None and passed_criteria
            else None,
        },
        "runs_by_task": [
            {
                "task": run["config"]["task"],
                "run_id": run["config"]["run_id"],
                "eligible": run["score"].get("comparison_eligible", False),
                "all_pass": run["score"].get("all_pass"),
                "passed_criteria": run["score"].get("n_passed"),
                "total_criteria": run["score"].get("n_criteria"),
                "agent_cost_usd": run["metrics"].get("agent_cost_usd"),
                "judge_cost_usd": run["score"].get("judge_cost_usd"),
                "input_tokens": run["metrics"].get("input_tokens"),
                "output_tokens": run["metrics"].get("output_tokens"),
                "wall_clock_seconds": run["metrics"].get("wall_clock_seconds"),
            }
            for run in sorted(runs, key=lambda item: item["config"]["task"])
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", required=True)
    parser.add_argument("--judge-model", required=True)
    parser.add_argument("--suite-id", help="Restrict the report to one suite run ID")
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = summarize(args.results_dir, args.harness, args.judge_model, args.suite_id)
    rendered = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0 if report["comparison_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

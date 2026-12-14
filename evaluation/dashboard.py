"""Build a self-contained HTML dashboard from a recorded benchmark suite."""

import argparse
import json
from collections import Counter
from pathlib import Path

from evaluation.summarize import ROOT, summarize
from evaluation.telemetry import BUCKETS, price_usage, sum_known_costs

# Cache settings deliberately differ between the two experiments.
COMPARISON_FIELDS = (
    "model",
    "model_provider",
    "region",
    "temperature",
    "max_output_tokens",
    "max_turns",
    "max_total_tokens",
    "bedrock_read_timeout_seconds",
    "shell_timeout",
    "sandbox_image",
    "sandbox_limits",
    "strands_version",
    "system_prompt_sha256",
    "user_prompt_sha256",
    "task_sha256",
    "source_sha256",
    "skill_sha256",
    "pricing",
)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _sum(records: list[dict], key: str) -> float | None:
    values = [record.get(key) for record in records]
    return sum(values) if values and all(v is not None for v in values) else None


def _ledger(calls: list[dict], pricing: dict | None) -> dict:
    """Retain missing usage/prices rather than presenting partial totals as zero."""
    usages = [call.get("billed_usage") for call in calls]
    complete = bool(calls) and all(usage is not None for usage in usages)
    tokens = {
        key: sum(usage.get(key, 0) for usage in usages) if complete else None
        for key in BUCKETS
    }
    costs = {}
    for field in BUCKETS:
        parts = []
        for call in calls:
            usage = call.get("billed_usage")
            part = {key: 0 for key in BUCKETS}
            if usage is not None:
                part[field] = usage.get(field, 0)
                # Apply the per-request context tier even when pricing one bucket.
                part["context_tokens"] = usage["context_tokens"]
            parts.append(
                {
                    "cost_usd": price_usage(
                        part if usage is not None else None, call["model_id"], pricing
                    )
                }
            )
        costs[field] = sum_known_costs(parts) if calls else None
    contexts = [u["context_tokens"] for u in usages if u is not None]
    return {
        "entries": len(calls),
        "priced_entries": sum(c.get("cost_usd") is not None for c in calls),
        "tokens": tokens,
        "costs": costs,
        "max_context_tokens": max(contexts) if contexts else None,
        "usage_complete": complete,
    }


def build_report(results_dir: Path, harness: str, suite_id: str) -> dict:
    """Rebuild aggregates from run artifacts, without modifying saved results."""
    suite_dir = results_dir / "suites" / harness / suite_id
    manifest = _load(suite_dir / "manifest.json")
    summary = summarize(results_dir, harness, manifest["judge_model"], suite_id)
    tasks, configurations, scores, metrics = [], {}, {}, []
    for row in summary["runs_by_task"]:
        run_dir = results_dir / row["run_id"]
        config = _load(run_dir / "config.json")
        metric = (
            _load(run_dir / "metrics.json")
            if (run_dir / "metrics.json").exists()
            else {}
        )
        score = (
            _load(run_dir / "scores.json") if (run_dir / "scores.json").exists() else {}
        )
        if score.get("judge_model") != manifest["judge_model"]:
            score = {}
        configurations[row["task"]] = config
        scores[row["task"]] = score
        tasks.append(
            {
                **row,
                "criteria": score.get("criteria_results", []),
                "status": score.get("evaluation_status", "unscored"),
                "cache_read_tokens": metric.get("cache_read_tokens"),
                "cache_write_tokens": metric.get("cache_write_tokens"),
                "context_tokens": sum(
                    metric.get(k, 0)
                    for k in ("input_tokens", "cache_read_tokens", "cache_write_tokens")
                )
                if metric
                else None,
                "turns": metric.get("turn_count"),
                "timing": metric.get("model_wait_detail", {}),
                "evaluation_seconds": score.get("evaluation_wall_clock_seconds"),
                "coverage": score.get("doc_coverage", {}),
                "finish_reason": metric.get("finish_reason"),
            }
        )
        if row["eligible"]:
            metrics.append(metric)
    agent_calls = [call for m in metrics for call in m.get("model_calls", [])]
    judge_calls = [
        call
        for task, score in scores.items()
        if score.get("comparison_eligible")
        for call in score.get("judge_ledger", [])
    ]
    # A counterfactual prices the SAME recorded requests without cache discounts.
    uncached = []
    for call in agent_calls:
        usage = call.get("billed_usage")
        if usage is not None:
            usage = {
                **usage,
                "input_tokens": usage["context_tokens"],
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            }
        uncached.append(
            {"cost_usd": price_usage(usage, call["model_id"], manifest.get("pricing"))}
        )
    tool_counts = Counter(
        event["name"] for m in metrics for event in m.get("tool_events", [])
    )
    first = next(iter(configurations.values()), {})
    payload = {
        "summary": summary,
        "manifest": manifest,
        "tasks": tasks,
        "settings": {
            key: first.get(key)
            for key in (
                "cache_policy",
                "prompt_cache",
                "cache_reuse",
                "max_output_tokens",
                "max_turns",
                "bedrock_read_timeout_seconds",
                "region",
                "strands_version",
            )
        },
        "agent_ledger": _ledger(agent_calls, manifest.get("pricing")),
        "judge_ledger": _ledger(judge_calls, manifest.get("pricing")),
        "uncached_same_requests_usd": sum_known_costs(uncached)
        if uncached and all(m.get("model_calls") for m in metrics)
        else None,
        "time_breakdown": {
            key: _sum([m.get("time_breakdown_seconds", {}) for m in metrics], key)
            for key in (
                "model_wait",
                "tool_execution_excluding_parse",
                "document_parse",
                "sandbox_setup",
                "export",
                "other",
            )
        },
        "execution": {
            key: _sum(metrics, key)
            for key in (
                "document_cache_hits",
                "document_cache_misses",
                "large_tool_results",
                "repeated_tool_calls",
                "failed_finish_attempts",
                "invalid_export_count",
            )
        },
        "tool_counts": dict(tool_counts),
        "timing_sources": dict(
            Counter(c.get("timing_source", "unknown") for c in agent_calls)
        ),
    }
    # These are used to check comparisons, but are not needed in the HTML payload.
    return {"payload": payload, "configurations": configurations, "scores": scores}


def compare_reports(current: dict, baseline: dict) -> dict:
    """Check experimental controls before presenting observed suite differences."""
    issues = []
    for report in (current, baseline):
        if not report["payload"]["summary"]["comparison_ready"]:
            issues.append(
                f"{report['payload']['summary']['harness']} cohort is not comparison ready"
            )
    current_tasks, baseline_tasks = (
        current["configurations"],
        baseline["configurations"],
    )
    if current_tasks.keys() != baseline_tasks.keys():
        issues.append("Task sets differ")
    for task in current_tasks.keys() & baseline_tasks.keys():
        for key in COMPARISON_FIELDS:
            if current_tasks[task].get(key) != baseline_tasks[task].get(key):
                issues.append(f"{task}: {key} differs")
        for key in ("judge_model", "judge_settings", "judge_profile", "sandbox_image"):
            if current["scores"][task].get(key) != baseline["scores"][task].get(key):
                issues.append(f"{task}: {key} differs")

        def criteria(report):
            return [
                (c["id"], c["title"])
                for c in report["scores"][task].get("criteria_results", [])
            ]

        if criteria(current) != criteria(baseline):
            issues.append(f"{task}: judged criteria differ")
    return {
        "controls_match": not issues,
        "issues": issues,
        "summary": baseline["payload"]["summary"],
    }


def render_dashboard(payload: dict) -> str:
    """Escape embedded JSON, including literal closing-script text in judge feedback."""
    serialized = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    for char, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
        serialized = serialized.replace(char, escaped)
    template = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")
    return template.replace("__SUITE_DATA__", serialized)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", required=True)
    parser.add_argument("--suite-id", required=True)
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--baseline-harness")
    parser.add_argument("--baseline-suite-id")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if bool(args.baseline_harness) != bool(args.baseline_suite_id):
        parser.error("Provide both --baseline-harness and --baseline-suite-id")
    report = build_report(args.results_dir, args.harness, args.suite_id)
    if args.baseline_suite_id:
        baseline = build_report(
            args.results_dir, args.baseline_harness, args.baseline_suite_id
        )
        report["payload"]["baseline"] = compare_reports(report, baseline)
    output = (
        args.output
        or args.results_dir / "suites" / args.harness / args.suite_id / "dashboard.html"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_dashboard(report["payload"]), encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

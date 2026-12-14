"""Paired quality, adoption and economics for independent Harness 3 tool additions."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from evaluation.dashboard import COMPARISON_FIELDS, build_report
from evaluation.run_tool_experiments import ARMS
from evaluation.summarize import ROOT

TOOLS = {"reconciliation": "reconcile_workbook", "search": "search_documents"}
BASE_TOOLS = [
    "read",
    "write",
    "edit",
    "read_document",
    "glob",
    "grep",
    "finish",
    "render_docx",
]


def arm_tools(experiment, arm):
    names = list(BASE_TOOLS)
    if arm == "candidate":
        names.append(TOOLS[experiment])
    return names


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def nullable_mean(values):
    return (
        mean(values) if values and all(value is not None for value in values) else None
    )


def pair_report(results, plan, experiment, pair):
    reports = {
        arm: build_report(
            results,
            ARMS[experiment][arm],
            pair[arm],
        )
        for arm in ("control", "candidate")
    }
    issues, rows = [], []
    control, candidate = reports["control"], reports["candidate"]
    wanted = set(plan["tasks"][experiment])
    if (
        set(control["configurations"]) != wanted
        or set(candidate["configurations"]) != wanted
    ):
        issues.append("Declared task sets are incomplete or differ")
    for arm, report in reports.items():
        summary = report["payload"]["summary"]
        if not summary["comparison_ready"]:
            issues.append(f"{arm} cohort is not comparison eligible/complete/priced")
        metadata = report["payload"]["manifest"].get("experiment", {})
        if plan.get("design") != "saved_control" and metadata != {
            **plan,
            "experiment": experiment,
            "repeat": pair["repeat"],
            "arm": arm,
        }:
            issues.append(f"{arm} campaign provenance differs")
    for task in sorted(
        wanted & control["configurations"].keys() & candidate["configurations"].keys()
    ):
        a, b = control["configurations"][task], candidate["configurations"][task]
        expected_settings = {
            key: plan[key]
            for key in (
                "model",
                "region",
                "max_turns",
                "max_output_tokens",
                "pricing",
                "cache_policy",
            )
        }
        expected_settings.update(
            bedrock_read_timeout_seconds=plan["agent_read_timeout_seconds"],
            temperature=None,
            max_total_tokens=None,
        )
        for arm, config in (("control", a), ("candidate", b)):
            for key, expected in expected_settings.items():
                if config.get(key) != expected:
                    issues.append(f"{task}: {arm} {key} differs from campaign")
        for key in (*COMPARISON_FIELDS, "cache_policy", "prompt_cache", "cache_reuse"):
            if a.get(key) != b.get(key):
                issues.append(f"{task}: {key} differs")
        if a.get("tools") != arm_tools(experiment, "control") or b.get(
            "tools"
        ) != arm_tools(experiment, "candidate"):
            issues.append(f"{task}: tool change differs from the declared addition")
        for key in ("judge_model", "judge_settings", "judge_profile", "sandbox_image"):
            if control["scores"][task].get(key) != candidate["scores"][task].get(key):
                issues.append(f"{task}: {key} differs")
        cs, ns = control["scores"][task], candidate["scores"][task]

        def identifiers(score):
            return [(c["id"], c["title"]) for c in score.get("criteria_results", [])]

        if identifiers(cs) != identifiers(ns):
            issues.append(f"{task}: judged criteria differ")
        eligible = cs.get("comparison_eligible") and ns.get("comparison_eligible")
        metrics = {
            arm: load(
                results / report["configurations"][task]["run_id"] / "metrics.json"
            )
            if (
                results / report["configurations"][task]["run_id"] / "metrics.json"
            ).exists()
            else {}
            for arm, report in reports.items()
        }
        tool_events = metrics["candidate"].get("tool_events", [])
        calls = [
            e
            for e in tool_events
            if e["name"] == TOOLS[experiment] and e["status"] == "success"
        ]
        workbook = any(
            name.lower().endswith(".xlsx") for name in a.get("source_sha256", {})
        )
        rows.append(
            {
                "task": task,
                "source_type": "workbook" if workbook else "document_only",
                "eligible_pair": bool(eligible),
                "criterion_change": ns.get("n_passed", 0) - cs.get("n_passed", 0)
                if eligible
                else None,
                "control_passed": cs.get("n_passed"),
                "candidate_passed": ns.get("n_passed"),
                "total_criteria": cs.get("n_criteria"),
                "control_all_pass": cs.get("all_pass"),
                "candidate_all_pass": ns.get("all_pass"),
                "successful_tool_calls": len(calls),
                "consumed_tool_calls": sum(
                    bool(e.get("consumed_by_model")) for e in calls
                ),
                "passages_returned": sum(
                    e.get("document_tool", {}).get("passages_returned", 0)
                    for e in calls
                ),
                "tool_details": [e.get("document_tool", {}) for e in calls],
                "activity": {
                    arm: {
                        "model_calls": len(m.get("model_calls", [])),
                        "tool_calls": m.get("tool_calls", {}),
                        "document_cache_hits": m.get("document_cache_hits"),
                        "document_cache_misses": m.get("document_cache_misses"),
                    }
                    for arm, m in metrics.items()
                },
                "criterion_verdicts": {
                    arm: {
                        c["id"]: c["verdict"]
                        for c in report["scores"][task].get("criteria_results", [])
                    }
                    for arm, report in reports.items()
                },
            }
        )
    ready = not issues
    summaries = {arm: report["payload"]["summary"] for arm, report in reports.items()}
    return {
        "repeat": pair["repeat"],
        "order": pair["order"],
        "suites": {arm: pair[arm] for arm in reports},
        "comparison_ready": ready,
        "control_issues": issues,
        "summaries": summaries,
        "criterion_change": summaries["candidate"]["quality"]["passed_criteria"]
        - summaries["control"]["quality"]["passed_criteria"]
        if ready
        else None,
        "by_task": rows,
    }


def report_campaign(results, plan, experiment):
    from evaluation.run_tool_experiments import suites

    repeats = [
        pair_report(results, plan, experiment, pair)
        for pair in suites(plan, experiment)
    ]
    by_task = defaultdict(list)
    for repeat in repeats:
        for task in repeat["by_task"]:
            by_task[task["task"]].append(task)
    groups = {}
    for group in ("workbook", "document_only"):
        rows = [
            row
            for repeat in repeats
            for row in repeat["by_task"]
            if row["source_type"] == group and row["eligible_pair"]
        ]
        denominator = sum(row["total_criteria"] for row in rows)
        groups[group] = {
            "task_repeats": len(rows),
            "criterion_change": sum(row["criterion_change"] for row in rows),
            "control_criterion_pass_rate": sum(row["control_passed"] for row in rows)
            / denominator
            if denominator
            else None,
            "candidate_criterion_pass_rate": sum(
                row["candidate_passed"] for row in rows
            )
            / denominator
            if denominator
            else None,
        }
    stability = {}
    for arm in ("control", "candidate"):
        verdicts = defaultdict(list)
        for name, rows in by_task.items():
            for row in rows:
                if row["eligible_pair"]:
                    for criterion, verdict in row["criterion_verdicts"][arm].items():
                        verdicts[f"{name}/{criterion}"].append(verdict)
        stability[arm] = {
            "criteria_observed_all_repeats": sum(
                len(v) == plan["repeats"] for v in verdicts.values()
            ),
            "flipping_criteria": [
                k
                for k, v in verdicts.items()
                if len(v) == plan["repeats"] and len(set(v)) > 1
            ]
            if plan["repeats"] > 1
            else None,
        }
    attempts = []
    for repeat in repeats:
        for arm, suite_id in repeat["suites"].items():
            harness = ARMS[experiment][arm]
            archived = results / "suites" / harness / suite_id / "interrupted"
            if not archived.exists():
                continue
            for folder in sorted(
                p
                for p in archived.rglob("*")
                if p.is_dir()
                and len(p.name) == 32
                and all(c in "0123456789abcdef" for c in p.name)
            ):
                metric = (
                    load(folder / "metrics.json")
                    if (folder / "metrics.json").exists()
                    else {}
                )
                score = (
                    load(folder / "scores.json")
                    if (folder / "scores.json").exists()
                    else {}
                )
                attempts.append(
                    {
                        "path": str(folder),
                        "arm": arm,
                        "agent_usd": metric.get("agent_cost_usd"),
                        "judge_usd": score.get("judge_cost_usd"),
                    }
                )
    amounts = []
    for repeat in repeats:
        for summary in repeat["summaries"].values():
            amounts.extend(
                summary["cost"].get(key)
                for key in (
                    "agent_usd",
                    "judge_usd",
                    "ineligible_agent_usd",
                    "ineligible_judge_usd",
                )
            )
    amounts.extend(
        value
        for attempt in attempts
        for value in (attempt["agent_usd"], attempt["judge_usd"])
    )
    relevant = [
        row
        for repeat in repeats
        for row in repeat["by_task"]
        if row["eligible_pair"]
        and (experiment == "search" or row["source_type"] == "workbook")
    ]
    means = {}
    for arm in ("control", "candidate"):
        summaries = [repeat["summaries"][arm] for repeat in repeats]
        means[arm] = {
            "criterion_pass_rate": nullable_mean(
                [s["quality"]["criterion_pass_rate"] for s in summaries]
            ),
            "task_all_pass_rate": nullable_mean(
                [s["quality"]["task_all_pass_rate"] for s in summaries]
            ),
            "agent_usd": nullable_mean([s["cost"]["agent_usd"] for s in summaries]),
            "judge_usd": nullable_mean([s["cost"]["judge_usd"] for s in summaries]),
            "usage": {
                field: nullable_mean([s["usage"].get(field) for s in summaries])
                for field in summaries[0]["usage"]
            },
            "time_to_first_content_seconds": nullable_mean(
                [
                    s["model_wait_detail"].get("time_to_first_content_seconds")
                    for s in summaries
                ]
            ),
        }
    return {
        "experiment": experiment,
        "base": ARMS[experiment]["control"],
        "candidate": ARMS[experiment]["candidate"],
        "foundation": "harness-4",
        "campaign": plan,
        "means": means,
        "comparison_ready": all(r["comparison_ready"] for r in repeats),
        "mean_criterion_change": nullable_mean(
            [r["criterion_change"] for r in repeats]
        ),
        "by_source_type": groups,
        "per_task_mean_criterion_change": {
            task: nullable_mean([r["criterion_change"] for r in rows])
            for task, rows in by_task.items()
        },
        "adoption": {
            "relevant_eligible_task_repeats": len(relevant),
            "task_repeats_using_tool": sum(
                r["successful_tool_calls"] > 0 for r in relevant
            ),
            "task_repeats_consuming_tool_result": sum(
                r["consumed_tool_calls"] > 0 for r in relevant
            ),
        },
        "criterion_stability": stability,
        "by_repeat": repeats,
        "archived_attempts": attempts,
        "total_recorded_spend_usd": sum(amounts)
        if all(a is not None for a in amounts)
        else None,
        "known_spend_subtotal_usd": sum(a for a in amounts if a is not None),
        "unrecorded_cost_buckets": sum(a is None for a in amounts),
        "promotion_decision": "not assessed; use criteria declared before measured runs",
        "timing_interpretation": "Runs are sequential. Historical controls may have different provider load and cache conditions; single-suite differences are descriptive.",
        "spend_scope": "Both recorded arms and archived attempts; a saved control's cost was already incurred.",
        "secondary_review": "Source references and legal interpretation require independent review; a source/rubric disagreement is not automatically an infrastructure failure.",
    }


def report_saved(results, experiment, control_suite_id, suite_id):
    """Compare a single candidate suite with its recorded preceding harness."""
    for arm, identifier in (("control", control_suite_id), ("candidate", suite_id)):
        manifest = (
            results / "suites" / ARMS[experiment][arm] / identifier / "manifest.json"
        )
        if not manifest.is_file():
            raise ValueError(f"No saved {arm} suite manifest found: {manifest}")
    control = build_report(results, ARMS[experiment]["control"], control_suite_id)
    configurations = control["configurations"]
    if not configurations:
        raise ValueError(
            "No saved control runs found; supply the preceding harness's suite ID"
        )
    config = next(iter(configurations.values()))
    plan = {
        "design": "saved_control",
        "foundation": "harness-4",
        "repeats": 1,
        "tasks": {experiment: sorted(configurations)},
        **{
            key: config.get(key)
            for key in (
                "model",
                "region",
                "max_turns",
                "max_output_tokens",
                "pricing",
                "cache_policy",
            )
        },
        "agent_read_timeout_seconds": config.get("bedrock_read_timeout_seconds"),
        "saved_pair": {
            "repeat": 1,
            "order": ["control", "candidate"],
            "control": control_suite_id,
            "candidate": suite_id,
        },
    }
    return report_campaign(results, plan, experiment)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path)
    parser.add_argument("--control-suite-id")
    parser.add_argument("--suite-id")
    parser.add_argument("--experiment", choices=list(TOOLS), required=True)
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.campaign:
        if args.control_suite_id or args.suite_id:
            parser.error("Use --campaign or a saved pair of suite IDs, not both")
        report = report_campaign(
            args.results_dir.resolve(), load(args.campaign), args.experiment
        )
    else:
        if not args.control_suite_id or not args.suite_id:
            parser.error("Supply --campaign or both --control-suite-id and --suite-id")
        try:
            report = report_saved(
                args.results_dir.resolve(),
                args.experiment,
                args.control_suite_id,
                args.suite_id,
            )
        except ValueError as exc:
            parser.error(str(exc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(args.output)
    return 0 if report["comparison_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

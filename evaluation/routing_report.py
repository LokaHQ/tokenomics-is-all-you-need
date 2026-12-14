"""Compare per-task model routing with fixed strong-model and cheap-model suites.

A task-level route runs the whole task on one model, so its outcome is that
model's recorded runs on the task. Every policy is scored from fixed-model
suites without new agent runs. The router sees observable task features only,
never rubric criteria, scores or judge feedback.
"""

import argparse
import json
import os
import statistics
import urllib.request
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from evaluation.summarize import ROOT, summarize
from evaluation.telemetry import load_rate_card, price_usage, sum_known_costs

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
ROUTER_MODEL = "typesafe/jev-1.14"
# Fixed before any cheap-model results were recorded; do not tune per task set.
ROUTE_QUESTION = {
    "type": "choice",
    "criteria": {
        "cheap": (
            "A small, fast model can complete this legal document task about as "
            "well as a frontier model."
        ),
        "strong": (
            "This legal document task needs a frontier model to avoid losing accuracy."
        ),
    },
}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def task_features(task: str) -> dict:
    """Observable inputs a router can read before the run starts."""
    task_dir = ROOT / "tasks" / task
    definition = _load(task_dir / "task.json")
    sources = sorted(p for p in (task_dir / "documents").iterdir() if p.is_file())
    formats = Counter(p.suffix.lstrip(".").lower() for p in sources)
    return {
        "work_type": definition["work_type"],
        "cross_document_comparison": task_dir.name.startswith(("compare-", "review-")),
        "source_count": len(sources),
        "docx_sources": formats.get("docx", 0),
        "xlsx_sources": formats.get("xlsx", 0),
        "eml_sources": formats.get("eml", 0),
        "source_kib": round(sum(p.stat().st_size for p in sources) / 1024),
        "instructions": definition["instructions"],
    }


def _agent_cost(run_dir: Path, card: dict | None, recorded: float | None):
    """Reprice every model call with the given rate card, or keep the recorded cost."""
    if card is None:
        return recorded
    calls = _load(run_dir / "metrics.json").get("model_calls") or []
    return sum_known_costs(
        [
            {"cost_usd": price_usage(c.get("billed_usage"), c["model_id"], card)}
            for c in calls
        ]
    )


def arm(
    results_dir: Path,
    harness: str,
    judge_model: str,
    suite_ids: list[str],
    card: dict | None,
) -> dict:
    """Mean criteria, agent cost and wall clock per task over eligible repeats."""
    runs = {}
    for suite_id in suite_ids:
        summary = summarize(results_dir, harness, judge_model, suite_id)
        for row in summary["runs_by_task"]:
            if not row["eligible"]:
                continue
            cost = _agent_cost(results_dir / row["run_id"], card, row["agent_cost_usd"])
            runs.setdefault(row["task"], []).append({**row, "agent_cost_usd": cost})
    return {
        task: {
            "repeats": len(rows),
            "passed_criteria": statistics.mean(r["passed_criteria"] for r in rows),
            "total_criteria": rows[0]["total_criteria"],
            "agent_cost_usd": statistics.mean(r["agent_cost_usd"] for r in rows),
            "wall_clock_seconds": statistics.mean(
                r["wall_clock_seconds"] for r in rows
            ),
        }
        for task, rows in runs.items()
    }


def ask_router(features: dict, api_key: str, model: str = ROUTER_MODEL) -> dict:
    """Ask a decision model on OpenRouter whether the cheap model is enough."""
    request = urllib.request.Request(
        DECISIONS_URL,
        data=json.dumps(
            {"model": model, "state": features, "questions": {"route": ROUTE_QUESTION}}
        ).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        data = json.loads(response.read())
    answer = data["answers"]["route"]
    return {
        "model": data["model"],
        "cheap_probability": answer["probabilities"]["cheap"],
        "cost_usd": data["usage"]["cost"],
    }


def _policy(routes: dict, strong: dict, cheap: dict, cheap_enough: dict) -> dict:
    """Totals and routing errors when each task runs on its routed model."""
    picked = [(cheap if routes[t] == "cheap" else strong)[t] for t in routes]
    return {
        "passed_criteria": sum(r["passed_criteria"] for r in picked),
        "agent_cost_usd": sum(r["agent_cost_usd"] for r in picked),
        "wall_clock_seconds": sum(r["wall_clock_seconds"] for r in picked),
        "cheap_routes": sum(route == "cheap" for route in routes.values()),
        "missed_escalations": sorted(
            t for t in routes if routes[t] == "cheap" and not cheap_enough[t]
        ),
        "avoidable_escalations": sorted(
            t for t in routes if routes[t] == "strong" and cheap_enough[t]
        ),
    }


def report(
    strong: dict,
    cheap: dict,
    tolerance: float,
    decide: Callable[[dict], dict] | None = None,
) -> dict:
    """Score fixed models, the best possible per-task routing and the router."""
    tasks = sorted(strong.keys() & cheap.keys())
    cheap_enough = {
        t: cheap[t]["passed_criteria"] >= strong[t]["passed_criteria"] - tolerance
        and cheap[t]["agent_cost_usd"] < strong[t]["agent_cost_usd"]
        for t in tasks
    }
    policies = {
        "strong_only": {t: "strong" for t in tasks},
        "cheap_only": {t: "cheap" for t in tasks},
        "best_possible": {t: "cheap" if cheap_enough[t] else "strong" for t in tasks},
    }
    decisions = {}
    if decide is not None:
        decisions = {t: decide(task_features(t)) for t in tasks}
        policies["router"] = {
            t: "cheap" if decisions[t]["cheap_probability"] >= 0.5 else "strong"
            for t in tasks
        }
    results = {
        name: _policy(routes, strong, cheap, cheap_enough)
        for name, routes in policies.items()
    }
    if decisions:
        results["router"]["router_cost_usd"] = sum(
            d["cost_usd"] for d in decisions.values()
        )
    return {
        "tolerance_criteria": tolerance,
        "total_criteria": sum(strong[t]["total_criteria"] for t in tasks),
        "policies": results,
        "by_task": {
            t: {
                "features": {
                    k: v for k, v in task_features(t).items() if k != "instructions"
                },
                "strong": strong[t],
                "cheap": cheap[t],
                "cheap_enough": cheap_enough[t],
                "router": decisions.get(t),
            }
            for t in tasks
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strong-harness", required=True)
    parser.add_argument("--strong-suite-id", nargs="+", required=True)
    parser.add_argument("--cheap-harness", required=True)
    parser.add_argument("--cheap-suite-id", nargs="+", required=True)
    parser.add_argument("--judge-model", required=True)
    parser.add_argument(
        "--pricing-file", type=Path, help="Reprice all agent calls with this rate card"
    )
    parser.add_argument(
        "--tolerance",
        type=float,
        default=2.0,
        help="Criteria the cheap model may lose on a task and still count as enough",
    )
    parser.add_argument("--router-model", default=ROUTER_MODEL)
    parser.add_argument(
        "--no-router",
        action="store_true",
        help="Report fixed models and best case only",
    )
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    card = load_rate_card(args.pricing_file)
    strong = arm(
        args.results_dir,
        args.strong_harness,
        args.judge_model,
        args.strong_suite_id,
        card,
    )
    cheap = arm(
        args.results_dir,
        args.cheap_harness,
        args.judge_model,
        args.cheap_suite_id,
        card,
    )
    decide = None
    if not args.no_router:
        api_key = os.environ.get("OPENROUTER_API_KEY")
        if not api_key:
            parser.error("Set OPENROUTER_API_KEY or pass --no-router")
        decide = lambda features: ask_router(features, api_key, args.router_model)  # noqa: E731
    rendered = (
        json.dumps(report(strong, cheap, args.tolerance, decide), indent=2) + "\n"
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

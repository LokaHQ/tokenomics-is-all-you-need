"""Preview or execute one independent document-tool comparison against Harness 3."""

import argparse
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from evaluation.summarize import ROOT
from evaluation.telemetry import load_rate_card

PILOTS = {
    "reconciliation": "healthcare-life-sciences/compare-privacy-policy-against-hipaa-requirements",
    "search": "banking-finance/compare-credit-agreement-against-term-sheet",
}
ARMS = {
    "reconciliation": {"control": "harness-4", "candidate": "harness-4-reconciliation"},
    "search": {
        "control": "harness-4",
        "candidate": "harness-4-search",
    },
}
CANDIDATE_RUNNERS = {
    "reconciliation": "h3-workbook-reconciliation",
    "search": "h3-cached-document-search",
}


def code_snapshot():
    hashes = {}
    for directory in ("harnesses", "evaluation", "sandbox"):
        for path in sorted((ROOT / directory).rglob("*")):
            if path.is_file() and path.suffix in {".py", ".md", ".json"}:
                hashes[path.relative_to(ROOT).as_posix()] = sha256(
                    path.read_bytes()
                ).hexdigest()
    hashes["uv.lock"] = sha256((ROOT / "uv.lock").read_bytes()).hexdigest()
    return sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def build_plan(args):
    selected = [args.experiment]
    pricing = load_rate_card(args.pricing_file)
    for model in (args.model, args.judge_model):
        if (
            model not in pricing["models"]
            or not {"cache_read", "cache_write"} <= pricing["models"][model].keys()
        ):
            raise ValueError(f"Missing model or five-minute cache rates: {model}")
    tasks = sorted(
        p.parent.relative_to(ROOT / "tasks").as_posix()
        for p in (ROOT / "tasks").rglob("task.json")
    )
    return {
        "campaign_id": args.campaign_id,
        "stage": args.stage,
        "experiments": selected,
        "foundation": "harness-4",
        "harnesses": ARMS[args.experiment],
        "concurrent_experiments": 1,
        "repeats": 1 if args.stage == "pilot" else args.repeats,
        "model": args.model,
        "judge_model": args.judge_model,
        "region": args.region,
        "max_turns": 200,
        "max_output_tokens": args.max_output_tokens,
        "agent_read_timeout_seconds": 600,
        "pricing": pricing,
        "cache_condition": args.cache_condition,
        "cache_policy": "explicit_anthropic_prompt_cache_5m",
        "tasks": {
            name: [PILOTS[name]] if args.stage == "pilot" else tasks
            for name in selected
        },
        "pair_order": "control-candidate on odd repeats; candidate-control on even repeats",
        "code_sha256": code_snapshot(),
    }


def suites(plan, experiment):
    if "saved_pair" in plan:
        return [plan["saved_pair"]]
    pairs = []
    for repeat in range(1, plan["repeats"] + 1):
        names = {
            arm: f"{plan['campaign_id']}-{experiment}-r{repeat}-{arm}"
            for arm in ("control", "candidate")
        }
        pairs.append(
            {
                "repeat": repeat,
                "control": names["control"],
                "candidate": names["candidate"],
                "order": ["control", "candidate"]
                if repeat % 2
                else ["candidate", "control"],
            }
        )
    return pairs


def suite_command(args, plan, experiment, pair, arm):
    runner = "harness-3" if arm == "control" else CANDIDATE_RUNNERS[experiment]
    command = [
        sys.executable,
        "-m",
        "evaluation.run_suite",
        "--harness",
        runner,
        "--model",
        plan["model"],
        "--judge-model",
        plan["judge_model"],
        "--region",
        plan["region"],
        "--max-output-tokens",
        str(plan["max_output_tokens"]),
        "--pricing-file",
        str(args.pricing_file.resolve()),
        "--results-dir",
        str(args.results_dir.resolve()),
        "--suite-id",
        pair[arm],
        "--hypothesis",
        f"Adding {experiment} to Harness 3 improves quality or economics",
        "--change-description",
        f"{experiment} {arm}; Harness 3 foundation, fixed prompt, model, cache and budgets",
    ]
    for task in plan["tasks"][experiment]:
        command += ["--task", task]
    if args.retry_failed:
        command.append("--retry-failed")
    return command


def execute_experiment(args, plan, experiment, directory):
    pairs = suites(plan, experiment)
    for pair in pairs:
        for arm in pair["order"]:
            if load_rate_card(args.pricing_file) != plan["pricing"]:
                raise ValueError(
                    "Pricing changed during the campaign; restore the frozen rate card"
                )
            if code_snapshot() != plan["code_sha256"]:
                raise ValueError(
                    "Experiment code changed during the campaign; preserve the frozen revision"
                )
            metadata = {
                **plan,
                "experiment": experiment,
                "repeat": pair["repeat"],
                "arm": arm,
            }
            meta_path = directory / f"{pair[arm]}.metadata.json"
            meta_path.write_text(
                json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
            )
            command = suite_command(args, plan, experiment, pair, arm) + [
                "--metadata-file",
                str(meta_path),
            ]
            log_path = directory / f"{pair[arm]}.log"
            print(
                f"{datetime.now(UTC).isoformat()} Starting {pair[arm]}; log: {log_path}",
                flush=True,
            )
            with log_path.open("a", encoding="utf-8") as output:
                result = subprocess.run(
                    command,
                    cwd=ROOT,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    check=False,
                )
            if result.returncode:
                print(
                    f"Stopped {experiment}: {pair[arm]} failed; inspect {log_path}",
                    flush=True,
                )
                return False
            print(f"{datetime.now(UTC).isoformat()} Finished {pair[arm]}", flush=True)
    from evaluation.tool_experiment_report import report_campaign

    report = report_campaign(args.results_dir.resolve(), plan, experiment)
    report_path = directory / f"{experiment}-report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Report: {report_path}", flush=True)
    return report["comparison_ready"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", choices=list(PILOTS), default="reconciliation")
    parser.add_argument("--stage", choices=["pilot", "full"], default="pilot")
    parser.add_argument("--jobs", type=int, choices=[1], default=1)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--campaign-id")
    parser.add_argument("--model", default="us.anthropic.claude-sonnet-5-5")
    parser.add_argument("--judge-model", default="us.openai.gpt-6.2-sol")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--max-output-tokens", type=int, default=128000)
    parser.add_argument(
        "--pricing-file", type=Path, default=ROOT / "results/pricing.json"
    )
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument(
        "--cache-condition",
        default="provider-managed shared cache; no explicit warmup; other workloads not observed",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Make paid agent and judge calls; default only prints the plan",
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args()
    if args.resume and not args.campaign_id:
        parser.error("Resuming requires the original --campaign-id")
    if args.repeats < 1 or args.max_output_tokens < 1:
        parser.error("Repeats and output limit must be positive")
    args.campaign_id = (
        args.campaign_id
        or f"tools-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    )
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.campaign_id):
        parser.error("Campaign ID must use letters, digits, hyphens and underscores")
    try:
        plan = build_plan(args)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    directory = (
        args.results_dir.resolve() / "experiments/document-tools" / args.campaign_id
    )
    print(f"Campaign: {args.campaign_id}", flush=True)
    if not args.execute:
        print(json.dumps(plan, indent=2))
        for experiment in plan["experiments"]:
            for pair in suites(plan, experiment):
                for arm in pair["order"]:
                    print(json.dumps(suite_command(args, plan, experiment, pair, arm)))
        return 0
    campaign_path = directory / "campaign.json"
    if campaign_path.exists():
        if not args.resume:
            parser.error(
                "Campaign already exists; use --resume with the same configuration"
            )
        if json.loads(campaign_path.read_text()) != plan:
            parser.error(
                "Campaign settings or code differ; restore the original revision/configuration"
            )
    else:
        if args.resume:
            parser.error("Cannot resume a campaign without campaign.json")
        directory.mkdir(parents=True, exist_ok=False)
        campaign_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    successful = [
        execute_experiment(args, plan, experiment, directory)
        for experiment in plan["experiments"]
    ]
    return 0 if all(successful) else 1


if __name__ == "__main__":
    raise SystemExit(main())

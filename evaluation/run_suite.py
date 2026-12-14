"""Run the same task set through a harness and one Bedrock judge."""

import argparse
import json
import re
import runpy
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from evaluation.telemetry import load_rate_card

ROOT = Path(__file__).resolve().parents[1]


def _resolve_runner(name: str) -> tuple[Path, str, str | None]:
    """Find a runner by folder or unambiguous historical result ID."""
    harnesses = ROOT / "harnesses"
    experiments = harnesses / "unsuccessful-optimizations"
    selector = Path(name)
    if selector.is_absolute() or ".." in selector.parts:
        raise ValueError(f"Invalid harness selector: {name}")
    for directory in (harnesses / selector, experiments / selector):
        script = directory / "run.py"
        if script.is_file():
            runner = runpy.run_path(str(script))
            return (
                script,
                runner.get("RESULT_ID", directory.name),
                runner.get("FIXED_MODEL"),
            )
    for script in sorted(harnesses.glob("*/run.py")) + sorted(
        experiments.glob("*/run.py")
    ):
        runner = runpy.run_path(str(script))
        if runner.get("RESULT_ID") == name:
            return script, name, runner.get("FIXED_MODEL")
    raise ValueError(f"Harness runner not found: {name}")


def _read_result(path: Path) -> tuple[dict, str | None]:
    """Read an optional result record and report malformed artifacts."""
    if not path.is_file():
        return {}, None
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}, f"unreadable {path.name}"
    if not isinstance(result, dict):
        return {}, f"{path.name} is not a JSON object"
    return result, None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--harness", required=True, help="Runner name or recorded harness ID"
    )
    parser.add_argument("--model", help="Required for runners without a fixed model")
    parser.add_argument("--judge-model", required=True)
    parser.add_argument("--hypothesis", required=True)
    parser.add_argument("--change-description", required=True)
    parser.add_argument("--pricing-file", required=True, type=Path)
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--max-turns", type=int, default=200)
    parser.add_argument("--max-output-tokens", type=int, default=32768)
    parser.add_argument("--max-total-tokens", type=int)
    parser.add_argument("--temperature", type=float)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--task",
        action="append",
        help="Restrict to a task ID; repeat for a declared subset",
    )
    parser.add_argument(
        "--metadata-file",
        type=Path,
        help="Experiment metadata copied into the suite manifest, never the agent prompt",
    )
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Archive and rerun failed attempts; may incur new agent and judge costs",
    )
    parser.add_argument(
        "--suite-id", help="Reuse this ID to resume an interrupted suite"
    )
    args = parser.parse_args()

    try:
        harness_script, args.harness, fixed_model = _resolve_runner(args.harness)
    except ValueError as exc:
        parser.error(str(exc))
    if fixed_model is not None:
        if args.model is not None and args.model != fixed_model:
            parser.error(f"{harness_script.parent.name} requires model {fixed_model}")
        args.model = fixed_model
    elif args.model is None:
        parser.error("--model is required for this harness")
    card = load_rate_card(args.pricing_file)
    missing = {args.model, args.judge_model} - card["models"].keys()
    if missing:
        parser.error(f"Rate card missing model IDs: {', '.join(sorted(missing))}")
    if not {"cache_read", "cache_write"} <= card["models"][args.judge_model].keys():
        parser.error("Judge rate card needs cache rates for implicit Bedrock caching")
    if (
        args.harness != "harness-1"
        and not {"cache_read", "cache_write"} <= card["models"][args.model].keys()
    ):
        parser.error(
            "Prompt-cached harnesses need five-minute cache-write and cache-read agent rates"
        )
    if (
        args.max_turns < 1
        or args.max_output_tokens < 1
        or (args.max_total_tokens is not None and args.max_total_tokens < 1)
    ):
        parser.error("Execution token and turn limits must be positive")
    tasks = sorted(
        path.parent.relative_to(ROOT / "tasks").as_posix()
        for path in (ROOT / "tasks").rglob("task.json")
    )
    if args.task:
        if len(set(args.task)) != len(args.task) or set(args.task) - set(tasks):
            parser.error("Task selection contains duplicates or unknown task IDs")
        tasks = args.task
    metadata = (
        json.loads(args.metadata_file.read_text(encoding="utf-8"))
        if args.metadata_file
        else {}
    )
    if not isinstance(metadata, dict):
        parser.error("Experiment metadata must be a JSON object")
    suite_id = args.suite_id or (
        f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    )
    if not re.fullmatch(r"[A-Za-z0-9_-]+", suite_id):
        parser.error(
            "Suite ID must contain only letters, digits, hyphens, or underscores"
        )
    results_dir = args.results_dir.resolve()
    suite_dir = results_dir / "suites" / args.harness / suite_id
    manifest_path = suite_dir / "manifest.json"
    settings = {
        "model": args.model,
        "judge_model": args.judge_model,
        "pricing": card,
        "tasks": tasks,
        "region": args.region,
        "max_turns": args.max_turns,
        "max_output_tokens": args.max_output_tokens,
        "max_total_tokens": args.max_total_tokens,
        "temperature": args.temperature,
        "experiment": metadata,
    }
    if manifest_path.is_file():
        existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for key, value in settings.items():
            if key in existing_manifest and existing_manifest[key] != value:
                parser.error(f"Existing suite has different {key}")
    manifest = {
        "suite_id": suite_id,
        "harness": args.harness,
        **settings,
        "hypothesis": args.hypothesis,
        "change_description": args.change_description,
        "runs": [],
    }
    if not args.dry_run:
        suite_dir.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
    print(f"Suite ID: {suite_id}", flush=True)
    runs = []
    for task in tasks:
        run_id = f"{args.harness}/{task}/{suite_id}"
        run_command = [
            sys.executable,
            str(harness_script),
            "--task",
            task,
            "--model",
            args.model,
            "--region",
            args.region,
            "--results-dir",
            str(results_dir),
            "--run-id",
            run_id,
            "--pricing-file",
            str(args.pricing_file.resolve()),
            "--max-turns",
            str(args.max_turns),
            "--max-output-tokens",
            str(args.max_output_tokens),
        ]
        if args.max_total_tokens is not None:
            run_command += ["--max-total-tokens", str(args.max_total_tokens)]
        if args.temperature is not None:
            run_command += ["--temperature", str(args.temperature)]
        eval_command = [
            sys.executable,
            "-m",
            "evaluation.run_eval",
            "--run-id",
            run_id,
            "--judge-model",
            args.judge_model,
            "--region",
            args.region,
            "--results-dir",
            str(results_dir),
            "--pricing-file",
            str(args.pricing_file.resolve()),
        ]
        if args.dry_run:
            print(json.dumps({"task": task, "run": run_command, "judge": eval_command}))
            continue
        print(f"\nTask: {task}", flush=True)
        run_path = results_dir / run_id
        config_path = run_path / "config.json"
        metrics_path = run_path / "metrics.json"
        score_path = run_path / "scores.json"
        has_config = config_path.is_file()
        incomplete = not has_config or not metrics_path.is_file()
        if has_config:
            existing = json.loads(config_path.read_text(encoding="utf-8"))
            expected = {
                "model": args.model,
                "region": args.region,
                "max_turns": args.max_turns,
                "max_output_tokens": args.max_output_tokens,
                "max_total_tokens": args.max_total_tokens,
                "temperature": args.temperature,
                "pricing": card,
            }
            if existing.get("model_provider") == "bedrock-converse":
                expected["bedrock_read_timeout_seconds"] = 600
            if any(existing.get(key) != value for key, value in expected.items()):
                parser.error(f"Existing run has different settings: {run_id}")

        failure = None
        existing_score = {}
        if not incomplete:
            metrics, metrics_error = _read_result(metrics_path)
            existing_score, score_error = _read_result(score_path)
            run_status = metrics.get("run_status")
            evaluation_status = existing_score.get("evaluation_status")
            failure = metrics_error or score_error
            if run_status == "infrastructure_error" or (
                run_status != "completed" and metrics.get("error")
            ):
                failure = str(metrics.get("error") or run_status)
            if not failure and evaluation_status in {
                "infrastructure_error",
                "grading_error",
            }:
                failure = evaluation_status

        run_exit = None
        eval_exit = None
        if failure and not args.retry_failed:
            print(
                f"Recorded failure ({failure}); resume with --retry-failed.", flush=True
            )
            eval_exit = 1
        else:
            if incomplete or failure:
                if run_path.exists():
                    archive = suite_dir / "interrupted" / task / uuid4().hex
                    archive.parent.mkdir(parents=True, exist_ok=True)
                    run_path.rename(archive)
                    reason = f"failed run ({failure})" if failure else "incomplete run"
                    print(f"Archived {reason}: {archive}", flush=True)
                run_exit = subprocess.run(run_command, cwd=ROOT, check=False).returncode
                existing_score = {}
            else:
                print("Existing run found; skipping agent invocation.", flush=True)
            if (
                existing_score.get("judge_model") == args.judge_model
                and existing_score.get("judge_settings", {}).get("pricing") == card
            ):
                eval_exit = 0 if existing_score.get("comparison_eligible") else 1
                print("Existing judge score found; skipping grading.", flush=True)
            elif config_path.is_file():
                eval_exit = subprocess.run(
                    eval_command, cwd=ROOT, check=False
                ).returncode
        runs.append(
            {
                "task": task,
                "run_id": run_id,
                "runner_exit_code": run_exit,
                "judge_exit_code": eval_exit,
            }
        )
        suite_dir.mkdir(parents=True, exist_ok=True)
        manifest["runs"] = runs
        manifest_path.write_text(
            json.dumps(
                manifest,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if args.dry_run:
        return 0
    print(f"Suite manifest: {suite_dir / 'manifest.json'}")
    return 0 if all(run["judge_exit_code"] == 0 for run in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())

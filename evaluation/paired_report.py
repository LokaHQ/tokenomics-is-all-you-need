"""Report paired candidate and control suites by task, criterion and repeat."""

import argparse
import json
from math import ceil
from pathlib import Path
from statistics import mean, median

from evaluation.telemetry import sum_known_costs

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 1
# Everything a pair must hold fixed. The tool set is the declared change.
UNCONTROLLED_KEYS = frozenset({"run_id", "harness", "started_at", "tools"})


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _percentile(values: list[float], fraction: float) -> float | None:
    """Return the nearest-rank percentile of recorded values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), ceil(fraction * len(ordered))))
    return ordered[rank - 1]


def _runs(results_dir: Path, harness: str, suite_id: str) -> dict[str, Path]:
    """Map each task of one suite to its live run directory."""
    runs = {}
    for config_path in sorted(results_dir.rglob("config.json")):
        if config_path.is_relative_to(results_dir / "suites"):
            continue
        config = _load(config_path)
        if config.get("harness") != harness:
            continue
        if not config.get("run_id", "").endswith(f"/{suite_id}"):
            continue
        runs[config["task"]] = config_path.parent
    return runs


def _read(run_dir: Path) -> dict:
    """Collect the recorded config, metrics and scores of one run."""
    return {
        name: _load(run_dir / f"{name}.json")
        if (run_dir / f"{name}.json").is_file()
        else {}
        for name in ("config", "metrics", "scores")
    }


def _facts(run: dict) -> dict:
    """Summarize one task run, keeping unrecorded spend distinguishable from zero."""
    scores, metrics = run["scores"], run["metrics"]
    return {
        "run_id": run["config"].get("run_id"),
        "eligible": bool(scores.get("comparison_eligible")),
        "evaluation_status": scores.get("evaluation_status"),
        "passed_criteria": scores.get("n_passed"),
        "total_criteria": scores.get("n_criteria"),
        "all_pass": scores.get("all_pass"),
        "grading_errors": scores.get("n_grading_errors"),
        "agent_cost_usd": metrics.get("agent_cost_usd"),
        "judge_cost_usd": scores.get("judge_cost_usd"),
        "wall_clock_seconds": metrics.get("wall_clock_seconds"),
        "model_calls": len(metrics.get("model_calls") or []),
        "input_tokens": metrics.get("input_tokens"),
        "output_tokens": metrics.get("output_tokens"),
        "cache_read_tokens": metrics.get("cache_read_tokens"),
        "cache_write_tokens": metrics.get("cache_write_tokens"),
        "started_at": run["config"].get("started_at"),
        "code_revision": run["config"].get("code_revision"),
    }


def _verdicts(run: dict) -> dict[str, str]:
    """Map each criterion ID to its recorded verdict."""
    return {
        entry["id"]: entry.get("verdict")
        for entry in run["scores"].get("criteria_results") or []
    }


def _titles(run: dict) -> dict[str, str]:
    return {
        entry["id"]: entry.get("title")
        for entry in run["scores"].get("criteria_results") or []
    }


def _control_issues(task: str, candidate: dict, control: dict) -> list[str]:
    """Report every pinned setting that differs between the two arms of a pair."""
    issues = []
    for key in sorted(set(candidate["config"]) | set(control["config"])):
        if key in UNCONTROLLED_KEYS:
            continue
        if candidate["config"].get(key) != control["config"].get(key):
            issues.append(f"{task}: {key} differs between the arms")
    for key in ("judge_model", "judge_settings", "judge_profile", "sandbox_image"):
        if candidate["scores"].get(key) != control["scores"].get(key):
            issues.append(f"{task}: {key} differs between the arms")
    shared = set(_titles(candidate)) & set(_titles(control))
    renamed = [
        cid for cid in shared if _titles(candidate)[cid] != _titles(control)[cid]
    ]
    if renamed:
        issues.append(
            f"{task}: criterion titles differ for {', '.join(sorted(renamed))}"
        )
    if set(_titles(candidate)) != set(_titles(control)):
        issues.append(f"{task}: the arms were graded against different criterion IDs")
    return issues


def _totals(rows: list[dict]) -> dict:
    """Aggregate one arm of one repeat across its tasks."""
    durations = [r["wall_clock_seconds"] for r in rows if r["wall_clock_seconds"]]
    unknown = [r["run_id"] for r in rows if r["agent_cost_usd"] is None]
    return {
        "tasks": len(rows),
        "eligible_tasks": sum(r["eligible"] for r in rows),
        "passed_criteria": sum(r["passed_criteria"] or 0 for r in rows),
        "total_criteria": sum(r["total_criteria"] or 0 for r in rows),
        "all_pass_tasks": sum(bool(r["all_pass"]) for r in rows),
        "agent_cost_usd": sum(r["agent_cost_usd"] or 0.0 for r in rows),
        "judge_cost_usd": sum(r["judge_cost_usd"] or 0.0 for r in rows),
        "runs_with_unrecorded_agent_cost": unknown,
        "model_calls": sum(r["model_calls"] for r in rows),
        "token_buckets": {
            bucket: sum(r[bucket] or 0 for r in rows)
            for bucket in (
                "input_tokens",
                "output_tokens",
                "cache_read_tokens",
                "cache_write_tokens",
            )
        },
        "wall_clock_seconds": sum(durations),
        "median_task_seconds": median(durations) if durations else None,
        "p90_task_seconds": _percentile(durations, 0.9),
    }


def _archived(results_dir: Path, harness: str, suite_id: str) -> list[dict]:
    """List the attempts archived under one suite, with spend where it was recorded."""
    suite_dir = results_dir / "suites" / harness / suite_id
    archived = []
    for metrics_path in sorted(suite_dir.rglob("interrupted/*/*/*/metrics.json")):
        metrics = _load(metrics_path)
        scores_path = metrics_path.parent / "scores.json"
        scores = _load(scores_path) if scores_path.is_file() else {}
        calls = metrics.get("model_calls") or []
        unpriced = [call for call in calls if call.get("cost_usd") is None]
        archived.append(
            {
                "path": metrics_path.parent.relative_to(results_dir).as_posix(),
                "finish_reason": metrics.get("finish_reason"),
                "error": str(metrics.get("error"))[:200]
                if metrics.get("error")
                else None,
                "model_calls": len(calls),
                "agent_cost_usd": metrics.get("agent_cost_usd")
                or sum_known_costs(calls),
                "priced_calls_usd": sum(
                    call["cost_usd"]
                    for call in calls
                    if call.get("cost_usd") is not None
                ),
                "unpriced_calls": len(unpriced),
                "unpriced_call_errors": sorted(
                    {
                        call.get("error_type")
                        for call in unpriced
                        if call.get("error_type")
                    }
                ),
                "judge_cost_usd": scores.get("judge_cost_usd"),
            }
        )
    for discarded in sorted(suite_dir.glob("grading-error*.json")):
        scores = _load(discarded)
        archived.append(
            {
                "path": discarded.relative_to(results_dir).as_posix(),
                "finish_reason": "grading_error",
                "error": None,
                "model_calls": 0,
                "agent_cost_usd": None,
                "priced_calls_usd": 0.0,
                "unpriced_calls": 0,
                "unpriced_call_errors": [],
                "judge_cost_usd": scores.get("judge_cost_usd"),
            }
        )
    return archived


def compare(results_dir: Path, candidate: tuple[str, str], control: tuple[str, str]):
    """Compare one candidate suite against the control suite it was paired with."""
    candidate_runs = _runs(results_dir, *candidate)
    control_runs = _runs(results_dir, *control)
    shared = sorted(set(candidate_runs) & set(control_runs))
    tasks, issues = {}, []
    for task in shared:
        left, right = _read(candidate_runs[task]), _read(control_runs[task])
        issues.extend(_control_issues(task, left, right))
        candidate_verdicts, control_verdicts = _verdicts(left), _verdicts(right)
        changes = [
            {
                "id": cid,
                "title": _titles(right).get(cid) or _titles(left).get(cid),
                "control": control_verdicts.get(cid),
                "candidate": candidate_verdicts.get(cid),
            }
            for cid in sorted(set(candidate_verdicts) | set(control_verdicts))
            if candidate_verdicts.get(cid) != control_verdicts.get(cid)
        ]
        tasks[task] = {
            "candidate": _facts(left),
            "control": _facts(right),
            "criterion_changes": changes,
            "criterion_change": (_facts(left)["passed_criteria"] or 0)
            - (_facts(right)["passed_criteria"] or 0),
            "candidate_ran_first": bool(
                _facts(left)["started_at"]
                and _facts(right)["started_at"]
                and _facts(left)["started_at"] < _facts(right)["started_at"]
            ),
        }
    missing = sorted(set(candidate_runs) ^ set(control_runs))
    if missing:
        issues.append(f"tasks present in only one arm: {', '.join(missing)}")
    return tasks, issues


def _by_criterion(repeats: list[dict]) -> dict:
    """Classify each criterion by whether the arms differ in every repeat or only some."""
    seen: dict[tuple[str, str], dict] = {}
    for repeat in repeats:
        for task, entry in repeat["by_task"].items():
            for change in entry["criterion_changes"]:
                row = seen.setdefault(
                    (task, change["id"]),
                    {
                        "task": task,
                        "id": change["id"],
                        "title": change["title"],
                        "repeats_differing": 0,
                        "candidate_gained": 0,
                        "candidate_lost": 0,
                    },
                )
                row["repeats_differing"] += 1
                if change["candidate"] == "pass":
                    row["candidate_gained"] += 1
                elif change["control"] == "pass":
                    row["candidate_lost"] += 1
    total = len(repeats)
    consistent = [
        row
        for row in seen.values()
        if row["repeats_differing"] == total
        and total in (row["candidate_gained"], row["candidate_lost"])
    ]
    return {
        "criteria_differing_in_any_repeat": len(seen),
        "criteria_differing_in_every_repeat_same_way": len(consistent),
        "consistent": sorted(consistent, key=lambda row: (row["task"], row["id"])),
        "all": sorted(seen.values(), key=lambda row: (row["task"], row["id"])),
    }


def _provenance(repeats: list[dict]) -> dict:
    """Report the code revisions the runs were executed at, so they can be reproduced."""
    revisions, dirty, unrecorded = set(), set(), 0
    for repeat in repeats:
        for entry in repeat["by_task"].values():
            for arm in ("candidate", "control"):
                revision = entry[arm]["code_revision"]
                if not revision:
                    unrecorded += 1
                    continue
                revisions.add(revision.get("commit"))
                if not revision.get("clean_worktree"):
                    dirty.add(revision.get("commit"))
    return {
        "code_revisions": sorted(revisions),
        "revisions_with_a_dirty_worktree": sorted(dirty),
        "runs_without_a_recorded_revision": unrecorded,
    }


def report(results_dir: Path, candidate_harness, control_harness, pairs) -> dict:
    """Aggregate every matched repeat of one candidate against its paired controls."""
    repeats, issues = [], []
    for index, (candidate_suite, control_suite) in enumerate(pairs, start=1):
        tasks, pair_issues = compare(
            results_dir,
            (candidate_harness, candidate_suite),
            (control_harness, control_suite),
        )
        issues.extend(pair_issues)
        rows_candidate = [entry["candidate"] for entry in tasks.values()]
        rows_control = [entry["control"] for entry in tasks.values()]
        repeats.append(
            {
                "repeat": index,
                "candidate_suite_id": candidate_suite,
                "control_suite_id": control_suite,
                "candidate_arm_ran_first": all(
                    entry["candidate_ran_first"] for entry in tasks.values()
                ),
                "candidate": _totals(rows_candidate),
                "control": _totals(rows_control),
                "criterion_change": sum(
                    entry["criterion_change"] for entry in tasks.values()
                ),
                "archived_attempts": _archived(
                    results_dir, candidate_harness, candidate_suite
                )
                + _archived(results_dir, control_harness, control_suite),
                "by_task": tasks,
            }
        )

    def spread(values):
        clean = [v for v in values if v is not None]
        if not clean:
            return None
        return {
            "repeats": clean,
            "mean": mean(clean),
            "range": max(clean) - min(clean),
        }

    archived = [row for repeat in repeats for row in repeat["archived_attempts"]]
    return {
        "schema_version": SCHEMA_VERSION,
        "candidate_harness": candidate_harness,
        "control_harness": control_harness,
        "repeats": len(repeats),
        "controls": {"match": not issues, "issues": issues},
        "provenance": _provenance(repeats),
        "quality": {
            "candidate_passed_criteria": spread(
                [r["candidate"]["passed_criteria"] for r in repeats]
            ),
            "control_passed_criteria": spread(
                [r["control"]["passed_criteria"] for r in repeats]
            ),
            "criterion_change": spread([r["criterion_change"] for r in repeats]),
            "candidate_all_pass_tasks": [
                r["candidate"]["all_pass_tasks"] for r in repeats
            ],
            "control_all_pass_tasks": [r["control"]["all_pass_tasks"] for r in repeats],
        },
        "spend": {
            "candidate_agent_usd": spread(
                [r["candidate"]["agent_cost_usd"] for r in repeats]
            ),
            "control_agent_usd": spread(
                [r["control"]["agent_cost_usd"] for r in repeats]
            ),
            "candidate_judge_usd": spread(
                [r["candidate"]["judge_cost_usd"] for r in repeats]
            ),
            "control_judge_usd": spread(
                [r["control"]["judge_cost_usd"] for r in repeats]
            ),
            "archived_attempt_priced_calls_usd": sum(
                row["priced_calls_usd"] for row in archived
            ),
            "archived_attempts_with_unpriced_calls": [
                row["path"] for row in archived if row["unpriced_calls"]
            ],
            "archived_attempt_judge_usd": sum(
                row["judge_cost_usd"] or 0.0 for row in archived
            ),
            "archived_attempts_with_unrecorded_total": [
                row["path"] for row in archived if row["agent_cost_usd"] is None
            ],
        },
        "by_criterion": _by_criterion(repeats),
        "by_repeat": repeats,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-harness", required=True)
    parser.add_argument("--control-harness", required=True)
    parser.add_argument(
        "--pair",
        action="append",
        required=True,
        metavar="CANDIDATE_SUITE:CONTROL_SUITE",
        help="One matched repeat; repeat the flag for each pair",
    )
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    pairs = []
    for pair in args.pair:
        candidate, _, control = pair.partition(":")
        if not candidate or not control:
            parser.error(f"Pair must be CANDIDATE_SUITE:CONTROL_SUITE, got {pair!r}")
        pairs.append((candidate, control))
    rendered = (
        json.dumps(
            report(
                args.results_dir,
                args.candidate_harness,
                args.control_harness,
                pairs,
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

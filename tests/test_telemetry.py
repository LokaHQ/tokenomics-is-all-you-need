"""Offline checks for billed usage and cohort economics."""

import json
import sys

import pytest

from evaluation.summarize import summarize
from evaluation.telemetry import (
    load_rate_card,
    model_timing,
    normalize_usage,
    price_usage,
    sum_known_costs,
    summarize_model_timing,
)


def test_model_timing_preserves_missing_and_inconsistent_measurements():
    timing = model_timing(5.0, {"timeToFirstByteMs": 2000, "latencyMs": 4100})
    assert timing == {
        "time_to_first_content_seconds": 2.0,
        "after_first_content_seconds": 3.0,
        "bedrock_reported_latency_seconds": 4.1,
    }
    invalid = model_timing(1.0, {"timeToFirstByteMs": 2000, "latencyMs": 0})
    assert invalid["time_to_first_content_seconds"] == 2.0
    assert invalid["after_first_content_seconds"] is None
    assert invalid["bedrock_reported_latency_seconds"] is None
    totals = summarize_model_timing([timing, invalid])
    assert totals["time_to_first_content_seconds"] == 4.0
    assert totals["after_first_content_seconds"] is None
    assert totals["after_first_content_seconds_available_calls"] == 1
    assert totals["bedrock_reported_latency_seconds"] is None


def test_bedrock_cache_buckets_are_not_double_counted():
    usage = normalize_usage(
        {
            "inputTokens": 100,
            "outputTokens": 20,
            "cacheReadInputTokens": 50,
            "cacheWriteInputTokens": 10,
            "totalTokens": 120,
        }
    )
    assert usage["context_tokens"] == 160
    card = {
        "models": {
            "model-a": {"input": 2, "output": 10, "cache_read": 0.1, "cache_write": 2.5}
        }
    }
    assert price_usage(usage, "model-a", card) == pytest.approx(0.00043)
    assert price_usage(usage, "unknown", card) is None
    assert price_usage(usage, "model-a", None) is None


def test_long_context_tier_prices_the_whole_request(tmp_path):
    rates = {"input": 1, "output": 5, "cache_read": 0.1, "cache_write": 1.25}
    tier = {"above_context_tokens": 100, "input": 5, "output": 25, "cache_read": 0.5}
    card_path = tmp_path / "pricing.json"
    card_path.write_text(
        json.dumps(
            {
                "currency": "USD",
                "effective_date": "2026-11-24",
                "source": "test",
                "models": {"model-a": {**rates, "long_context": tier}},
            }
        )
    )
    card = load_rate_card(card_path)
    short = normalize_usage(
        {"inputTokens": 10, "outputTokens": 10, "cacheReadInputTokens": 90}
    )
    long = normalize_usage(
        {"inputTokens": 10, "outputTokens": 10, "cacheReadInputTokens": 91}
    )
    assert price_usage(short, "model-a", card) == pytest.approx(69e-6)
    assert price_usage(long, "model-a", card) == pytest.approx(345.5e-6)
    long["cache_write_tokens"] = 1
    assert price_usage(long, "model-a", card) is None
    card["models"]["model-a"]["long_context"] = {"input": 5, "output": 25}
    card_path.write_text(json.dumps(card))
    with pytest.raises(ValueError, match="needs a threshold"):
        load_rate_card(card_path)


def test_missing_price_does_not_look_like_zero_cost():
    assert sum_known_costs([{"cost_usd": 0.2}, {"cost_usd": None}]) is None
    assert sum_known_costs([{"cost_usd": 0.2}, {"cost_usd": 0.3}]) == pytest.approx(0.5)


def test_summary_excludes_failed_runs_and_handles_no_all_pass(tmp_path):
    results = tmp_path / "results"
    tasks = [
        "corporate-ma/compare-matter-plan-against-engagement-letter",
        "banking-finance/sample",
    ]
    for index, task in enumerate(tasks):
        run = results / "harness-1" / task / "suite-a"
        run.mkdir(parents=True)
        (run / "config.json").write_text(
            json.dumps(
                {
                    "harness": "harness-1",
                    "task": task,
                    "run_id": f"harness-1/{task}/suite-a",
                    "model": "model-a",
                }
            )
        )
        (run / "metrics.json").write_text(
            json.dumps(
                {
                    "agent_cost_usd": 1.0,
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "cache_read_tokens": 50,
                    "cache_write_tokens": 10,
                    "wall_clock_seconds": 5,
                }
            )
        )
        (run / "scores.json").write_text(
            json.dumps(
                {
                    "judge_model": "judge-a",
                    "comparison_eligible": index == 0,
                    "evaluation_status": "scored" if index == 0 else "grading_error",
                    "all_pass": False if index == 0 else None,
                    "n_passed": 2 if index == 0 else 0,
                    "n_criteria": 4,
                    "judge_cost_usd": 0.1,
                }
            )
        )
    report = summarize(results, "harness-1", "judge-a", "suite-a")
    assert report["eligible_runs"] == 1
    assert report["quality"]["task_all_pass_rate"] == 0
    assert report["quality"]["criterion_pass_rate"] == 0.5
    assert report["cost"]["agent_usd"] == 1.0
    assert report["cost"]["agent_cost_per_all_pass_task_usd"] is None
    assert report["cost"]["agent_cost_per_passed_criterion_usd"] == 0.5
    assert report["failure_counts"] == {"grading": 1}
    assert report["usage"]["input_tokens"] == 100
    assert report["usage"]["cache_read_tokens"] == 50
    assert report["usage"]["cache_write_tokens"] == 10
    assert report["usage"]["context_tokens"] == 160


def test_judge_ledger_is_separate_and_cache_policy_excludes_quality(
    tmp_path, monkeypatch
):
    from evaluation import run_eval

    run = tmp_path / "run"
    output = run / "output"
    output.mkdir(parents=True)
    (run / "config.json").write_text(
        json.dumps(
            {
                "task": "corporate-ma/compare-matter-plan-against-engagement-letter",
                "run_id": "test",
            }
        )
    )
    (run / "metrics.json").write_text(
        json.dumps({"run_status": "completed", "cache_policy_violation": True})
    )
    (output / "discrepancy-analysis-memo.docx").touch()
    monkeypatch.setattr(run_eval, "_read_deliverable", lambda _: "Test memo")
    ledger = []

    def judge(_prompt):
        ledger.append({"cost_usd": 0.001, "duration_seconds": 0.1})
        return run_eval.Verdict(verdict="pass", reasoning="fixture")

    scores = run_eval.evaluate_run(run, "judge-a", judge, judge_ledger=ledger)
    assert scores["score"] == 1.0
    assert scores["comparison_eligible"] is False
    assert scores["judge_cost_usd"] == pytest.approx(0.033)
    assert all(call["criterion_id"] for call in scores["judge_ledger"])


@pytest.mark.parametrize(
    ("harness", "runner", "result_id"),
    [
        ("harness-1", "harness-1", "harness-1"),
        ("harness-2", "harness-2", "harness-2"),
        ("harness-3", "harness-3", "harness-4"),
        ("harness-4", "harness-4", "harness-4-haiku"),
        ("h2-shell-only", "unsuccessful-optimizations/h2-shell-only", "harness-3"),
        (
            "unsuccessful-optimizations/h2-shell-only",
            "unsuccessful-optimizations/h2-shell-only",
            "harness-3",
        ),
        ("harness-4-haiku", "harness-4", "harness-4-haiku"),
        ("harness-5", "harness-5", "harness-5-linked-draft"),
    ],
)
def test_suite_dry_run_covers_all_tasks_without_invoking_models(
    tmp_path, monkeypatch, capsys, harness, runner, result_id
):
    from evaluation import run_suite

    pricing = tmp_path / "pricing.json"
    haiku = "us.anthropic.claude-haiku-5-5"
    model = haiku if runner in {"harness-4", "harness-5"} else "sonnet"
    pricing.write_text(
        json.dumps(
            {
                "currency": "USD",
                "effective_date": "2026-11-18",
                "source": "local fixture",
                "models": {
                    model: {
                        "input": 1,
                        "output": 2,
                        "cache_read": 0.1,
                        "cache_write": 1.25,
                    },
                    "judge": {
                        "input": 1,
                        "output": 2,
                        "cache_read": 0.1,
                        "cache_write": 1,
                    },
                },
            }
        )
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_suite",
            "--harness",
            harness,
            *([] if model == haiku else ["--model", model]),
            "--judge-model",
            "judge",
            "--hypothesis",
            "Baseline reference",
            "--change-description",
            "No agent behavior change",
            "--pricing-file",
            str(pricing),
            "--dry-run",
        ],
    )
    monkeypatch.setattr(
        run_suite.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("Dry run invoked a model"),
    )
    assert run_suite.main() == 0
    lines = capsys.readouterr().out.splitlines()
    commands = [json.loads(line) for line in lines[1:]]
    assert len(commands) == 10
    assert all("--judge-model" in command["judge"] for command in commands)
    for command in commands:
        run = command["run"]
        assert run[1].endswith(f"/harnesses/{runner}/run.py")
        assert run[run.index("--model") + 1] == model
        assert run[run.index("--run-id") + 1].startswith(f"{result_id}/")


@pytest.mark.parametrize("has_config", [False, True])
def test_suite_retries_and_preserves_interrupted_run(tmp_path, monkeypatch, has_config):
    from types import SimpleNamespace

    from evaluation import run_suite

    root = tmp_path / "repo"
    task = "area/task"
    (root / "tasks" / task).mkdir(parents=True)
    (root / "tasks" / task / "task.json").write_text("{}")
    runner = root / "harnesses" / "harness-1" / "run.py"
    runner.parent.mkdir(parents=True)
    runner.touch()
    card = {
        "currency": "USD",
        "effective_date": "2026-01-01",
        "source": "test",
        "models": {
            "model": {"input": 1, "output": 1},
            "judge": {"input": 1, "output": 1, "cache_read": 1, "cache_write": 1},
        },
    }
    pricing = tmp_path / "pricing.json"
    pricing.write_text(json.dumps(card))
    results = tmp_path / "results"
    run = results / "harness-1" / task / "suite"
    run.mkdir(parents=True)
    (run / "partial.txt").write_text("preserve me")
    if has_config:
        (run / "config.json").write_text(
            json.dumps(
                {
                    "model": "model",
                    "region": "us-east-1",
                    "max_turns": 200,
                    "max_output_tokens": 32768,
                    "max_total_tokens": None,
                    "temperature": None,
                    "pricing": card,
                    "bedrock_read_timeout_seconds": 600,
                }
            )
        )
    monkeypatch.setattr(run_suite, "ROOT", root)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_suite",
            "--harness",
            "harness-1",
            "--model",
            "model",
            "--judge-model",
            "judge",
            "--hypothesis",
            "test",
            "--change-description",
            "test",
            "--pricing-file",
            str(pricing),
            "--results-dir",
            str(results),
            "--suite-id",
            "suite",
        ],
    )
    calls = []

    def invoke(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            run.mkdir(parents=True)
            (run / "config.json").write_text("{}")
            (run / "metrics.json").write_text("{}")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(run_suite.subprocess, "run", invoke)
    assert run_suite.main() == 0
    assert len(calls) == 2
    assert (
        next(
            (results / "suites" / "harness-1" / "suite" / "interrupted").rglob(
                "partial.txt"
            )
        ).read_text()
        == "preserve me"
    )


def test_summary_rejects_duplicate_and_missing_tasks(tmp_path, monkeypatch):
    from evaluation import summarize as summary_module

    root = tmp_path / "repo"
    for task in ("a/one", "a/two"):
        directory = root / "tasks" / task
        directory.mkdir(parents=True)
        (directory / "task.json").write_text("{}")
    monkeypatch.setattr(summary_module, "ROOT", root)
    results = tmp_path / "results"
    for i in range(2):
        run = results / str(i)
        run.mkdir(parents=True)
        (run / "config.json").write_text(
            json.dumps({"harness": "harness-1", "task": "a/one", "run_id": str(i)})
        )
        (run / "metrics.json").write_text(json.dumps({"agent_cost_usd": 1}))
        (run / "scores.json").write_text(
            json.dumps(
                {
                    "judge_model": "judge",
                    "comparison_eligible": True,
                    "all_pass": True,
                    "n_passed": 1,
                    "n_criteria": 1,
                    "judge_cost_usd": 1,
                }
            )
        )
    report = summary_module.summarize(results, "harness-1", "judge")
    assert report["comparison_ready"] is False
    assert report["missing_tasks"] == ["a/two"]
    assert report["duplicate_tasks"] == ["a/one"]


@pytest.mark.parametrize(
    ("metrics", "retry_failed", "expected_calls"),
    [
        ('{"error": "Read timed out."}', False, []),
        ('{"run_status": "infrastructure_error"}', True, ["agent", "judge"]),
        ('{"error":', True, ["agent", "judge"]),
        ('{"run_status": "completed", "error": "Token limit"}', True, ["judge"]),
    ],
)
def test_suite_retries_recorded_agent_failures_only_on_request(
    tmp_path, monkeypatch, metrics, retry_failed, expected_calls
):
    """Resume archives failed attempts only when retry is requested."""
    from types import SimpleNamespace

    from evaluation import run_suite

    root = tmp_path / "repo"
    task = "area/task"
    (root / "tasks" / task).mkdir(parents=True)
    (root / "tasks" / task / "task.json").write_text("{}")
    runner = root / "harnesses" / "harness-1" / "run.py"
    runner.parent.mkdir(parents=True)
    runner.touch()
    card = {
        "currency": "USD",
        "effective_date": "2026-01-01",
        "source": "test",
        "models": {
            "model": {"input": 1, "output": 1},
            "judge": {"input": 1, "output": 1, "cache_read": 1, "cache_write": 1},
        },
    }
    pricing = tmp_path / "pricing.json"
    pricing.write_text(json.dumps(card))
    results = tmp_path / "results"
    run = results / "harness-1" / task / "suite"
    run.mkdir(parents=True)
    (run / "config.json").write_text(
        json.dumps(
            {
                "model": "model",
                "region": "us-east-1",
                "max_turns": 200,
                "max_output_tokens": 32768,
                "max_total_tokens": None,
                "temperature": None,
                "pricing": card,
            }
        )
    )
    (run / "metrics.json").write_text(metrics)
    monkeypatch.setattr(run_suite, "ROOT", root)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_suite",
            "--harness",
            "harness-1",
            "--model",
            "model",
            "--judge-model",
            "judge",
            "--hypothesis",
            "test",
            "--change-description",
            "test",
            "--pricing-file",
            str(pricing),
            "--results-dir",
            str(results),
            "--suite-id",
            "suite",
            *(["--retry-failed"] if retry_failed else []),
        ],
    )
    calls = []

    def invoke(command, **kwargs):
        if command[1] == str(runner):
            calls.append("agent")
            run.mkdir(parents=True)
            (run / "config.json").write_text("{}")
            (run / "metrics.json").write_text('{"error": null}')
        else:
            assert command[1:3] == ["-m", "evaluation.run_eval"]
            calls.append("judge")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(run_suite.subprocess, "run", invoke)
    assert run_suite.main() == (0 if expected_calls else 1)
    assert calls == expected_calls
    archived = list(
        (results / "suites" / "harness-1" / "suite" / "interrupted").rglob(
            "metrics.json"
        )
    )
    if "agent" in expected_calls:
        assert len(archived) == 1 and archived[0].read_text() == metrics
    else:
        assert not archived and (run / "metrics.json").read_text() == metrics

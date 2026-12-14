"""Campaign scheduling, comparison controls, adoption and failure accounting."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from evaluation import run_suite
from evaluation.run_tool_experiments import (
    ARMS,
    PILOTS,
    build_plan,
    execute_experiment,
    main,
    suite_command,
    suites,
)
from evaluation.tool_experiment_report import arm_tools, report_campaign, report_saved


def arguments(tmp_path, **overrides):
    pricing = tmp_path / "pricing.json"
    rates = {"input": 2, "output": 10, "cache_read": 0.1, "cache_write": 2.5}
    pricing.write_text(
        json.dumps(
            {
                "currency": "USD",
                "source": "fixture",
                "effective_date": "2026-11-24",
                "models": {"agent": rates, "judge": rates},
            }
        )
    )
    return SimpleNamespace(
        **{
            **dict(
                experiment="search",
                pricing_file=pricing,
                model="agent",
                judge_model="judge",
                region="us-east-1",
                campaign_id="campaign",
                stage="pilot",
                jobs=1,
                repeats=1,
                max_output_tokens=128000,
                cache_condition="declared fixture",
                results_dir=tmp_path / "results",
                retry_failed=False,
            ),
            **overrides,
        }
    )


def test_independent_additions_and_single_pair_defaults(tmp_path):
    candidates = {
        "reconciliation": "h3-workbook-reconciliation",
        "search": "h3-cached-document-search",
    }
    ids = []
    for experiment in PILOTS:
        args = arguments(tmp_path, experiment=experiment)
        plan = build_plan(args)
        assert plan["foundation"] == "harness-4"
        assert plan["concurrent_experiments"] == 1 and plan["repeats"] == 1
        assert plan["experiments"] == [experiment]
        assert plan["tasks"] == {experiment: [PILOTS[experiment]]}
        pair = suites(plan, experiment)[0]
        for arm in pair["order"]:
            command = suite_command(args, plan, experiment, pair, arm)
            runner = "harness-3" if arm == "control" else candidates[experiment]
            assert command[command.index("--harness") + 1] == runner
            ids.append(pair[arm])
    assert len(set(ids)) == 4
    assert ARMS["search"]["control"] == ARMS["reconciliation"]["control"] == "harness-4"
    full = build_plan(arguments(tmp_path, stage="full", repeats=3))
    assert len(full["tasks"]["search"]) == 10
    assert [p["order"] for p in suites(full, "search")] == [
        ["control", "candidate"],
        ["candidate", "control"],
        ["control", "candidate"],
    ]


def test_default_preview_never_starts_jobs_or_writes_results(
    tmp_path, monkeypatch, capsys
):
    args = arguments(tmp_path)
    monkeypatch.setattr(
        "sys.argv",
        [
            "tools",
            "--pricing-file",
            str(args.pricing_file),
            "--results-dir",
            str(args.results_dir),
            "--experiment",
            "search",
            "--model",
            "agent",
            "--judge-model",
            "judge",
        ],
    )
    monkeypatch.setattr(
        "evaluation.run_tool_experiments.subprocess.run",
        lambda *a, **kw: pytest.fail("Preview started a process"),
    )
    assert main() == 0
    assert "h3-cached-document-search" in capsys.readouterr().out
    assert not args.results_dir.exists()


def test_suite_pilot_subset_and_metadata_are_preserved(tmp_path, monkeypatch, capsys):
    args = arguments(tmp_path)
    task = PILOTS["search"]
    monkeypatch.setattr(
        "sys.argv",
        [
            "suite",
            "--harness",
            "harness-4-search",
            "--task",
            task,
            "--model",
            "agent",
            "--judge-model",
            "judge",
            "--pricing-file",
            str(args.pricing_file),
            "--hypothesis",
            "test",
            "--change-description",
            "test",
            "--results-dir",
            str(args.results_dir),
            "--dry-run",
        ],
    )
    monkeypatch.setattr(
        run_suite.subprocess, "run", lambda *a, **kw: pytest.fail("Dry-run made a call")
    )
    assert run_suite.main() == 0
    commands = [json.loads(line) for line in capsys.readouterr().out.splitlines()[1:]]
    assert len(commands) == 1 and commands[0]["task"] == task
    assert not args.results_dir.exists()


def write_pair(results, plan, experiment="search"):
    pair = suites(plan, experiment)[0]
    task = plan["tasks"][experiment][0]
    for arm in ["control", "candidate"]:
        harness = ARMS[experiment][arm]
        suite_dir = results / "suites" / harness / pair[arm]
        suite_dir.mkdir(parents=True)
        (suite_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "tasks": [task],
                    "judge_model": "judge",
                    "pricing": None,
                    "experiment": {
                        **plan,
                        "experiment": experiment,
                        "repeat": pair["repeat"],
                        "arm": arm,
                    },
                }
            )
        )
        run_id = f"{harness}/{task}/{pair[arm]}"
        run = results / run_id
        run.mkdir(parents=True)
        config = {
            **{
                key: plan[key]
                for key in (
                    "model",
                    "region",
                    "max_turns",
                    "max_output_tokens",
                    "pricing",
                    "cache_policy",
                )
            },
            "bedrock_read_timeout_seconds": plan["agent_read_timeout_seconds"],
            "task": task,
            "harness": harness,
            "run_id": run_id,
            "tools": arm_tools(experiment, arm),
            "system_prompt_sha256": "unchanged",
        }
        metrics = {
            "agent_cost_usd": 1,
            "input_tokens": 100,
            "output_tokens": 10,
            "wall_clock_seconds": 2,
            "tool_events": [
                {
                    "name": "search_documents",
                    "status": "success",
                    "consumed_by_model": True,
                    "document_tool": {"passages_returned": 2},
                }
            ]
            if arm == "candidate"
            else [],
        }
        score = {
            "judge_model": "judge",
            "comparison_eligible": True,
            "all_pass": True,
            "n_passed": 2,
            "n_criteria": 2,
            "judge_cost_usd": 0.5,
            "criteria_results": [
                {"id": "C1", "title": "Same criterion", "verdict": "pass"}
            ],
        }
        for filename, content in [
            ("config", config),
            ("metrics", metrics),
            ("scores", score),
        ]:
            (run / f"{filename}.json").write_text(json.dumps(content))
    return pair, task


def test_pilot_report_uses_declared_denominator_and_checks_prompt_drift(tmp_path):
    args = arguments(tmp_path)
    plan = build_plan(args)
    pair, task = write_pair(args.results_dir, plan)
    report = report_campaign(args.results_dir, plan, "search")
    assert report["comparison_ready"] and report["mean_criterion_change"] == 0
    assert report["adoption"]["task_repeats_using_tool"] == 1
    assert report["total_recorded_spend_usd"] == 3
    assert report["by_repeat"][0]["summaries"]["control"]["expected_tasks"] == 1
    config_path = (
        args.results_dir / f"harness-4-search/{task}/{pair['candidate']}/config.json"
    )
    config = json.loads(config_path.read_text())
    config_path.write_text(json.dumps({**config, "system_prompt_sha256": "changed"}))
    assert not report_campaign(args.results_dir, plan, "search")["comparison_ready"]


def test_saved_comparison_uses_harness4_without_new_calls(tmp_path):
    args = arguments(tmp_path)
    plan = build_plan(args)
    pair, task = write_pair(args.results_dir, plan)
    report = report_saved(
        args.results_dir, "search", pair["control"], pair["candidate"]
    )
    assert report["comparison_ready"]
    assert report["base"] == "harness-4"
    assert report["candidate"] == "harness-4-search"
    assert report["campaign"]["design"] == "saved_control"
    assert report["adoption"]["task_repeats_using_tool"] == 1
    with pytest.raises(ValueError, match="No saved control"):
        report_saved(args.results_dir, "reconciliation", "missing", pair["candidate"])


def test_search_comparison_rejects_reconciliation_in_either_arm(tmp_path):
    args = arguments(tmp_path)
    plan = build_plan(args)
    pair, task = write_pair(args.results_dir, plan)
    assert "reconcile_workbook" not in arm_tools("search", "candidate")
    for arm in ("control", "candidate"):
        path = args.results_dir / ARMS["search"][arm] / task / pair[arm] / "config.json"
        original = path.read_text()
        config = json.loads(original)
        config["tools"].append("reconcile_workbook")
        path.write_text(json.dumps(config))
        report = report_campaign(args.results_dir, plan, "search")
        assert not report["comparison_ready"]
        assert any(
            "tool change differs" in issue
            for issue in report["by_repeat"][0]["control_issues"]
        )
        path.write_text(original)


def test_archived_attempts_contribute_spend_and_missing_totals_stay_unknown(tmp_path):
    args = arguments(tmp_path)
    plan = build_plan(args)
    pair, task = write_pair(args.results_dir, plan)
    folder = (
        args.results_dir
        / "suites/harness-4-search"
        / pair["candidate"]
        / "interrupted"
        / task
        / ("a" * 32)
    )
    folder.mkdir(parents=True)
    (folder / "metrics.json").write_text(json.dumps({"agent_cost_usd": 2}))
    (folder / "scores.json").write_text(json.dumps({"judge_cost_usd": 0.2}))
    report = report_campaign(args.results_dir, plan, "search")
    assert report["total_recorded_spend_usd"] == pytest.approx(5.2)
    (folder / "metrics.json").write_text("{}")
    report = report_campaign(args.results_dir, plan, "search")
    assert report["total_recorded_spend_usd"] is None
    assert report["known_spend_subtotal_usd"] == pytest.approx(3.2)


def test_execution_keeps_pairs_sequential_and_records_exact_metadata(
    tmp_path, monkeypatch
):
    args = arguments(tmp_path, stage="full", repeats=2)
    plan = build_plan(args)
    directory = tmp_path / "campaign"
    directory.mkdir()
    seen = []

    def invoke(command, **kwargs):
        metadata = json.loads(
            Path(command[command.index("--metadata-file") + 1]).read_text()
        )
        seen.append((metadata["repeat"], metadata["arm"]))
        assert metadata["experiment"] == "search"
        assert metadata["code_sha256"] == plan["code_sha256"]
        assert kwargs["check"] is False
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("evaluation.run_tool_experiments.subprocess.run", invoke)
    monkeypatch.setattr(
        "evaluation.tool_experiment_report.report_campaign",
        lambda *a: {"comparison_ready": True},
    )
    assert execute_experiment(args, plan, "search", directory)
    assert seen == [(1, "control"), (1, "candidate"), (2, "candidate"), (2, "control")]


def test_changed_rate_card_blocks_calls(tmp_path, monkeypatch):
    args = arguments(tmp_path)
    plan = build_plan(args)
    card = json.loads(args.pricing_file.read_text())
    card["models"]["agent"]["input"] = 123
    args.pricing_file.write_text(json.dumps(card))
    monkeypatch.setattr(
        "evaluation.run_tool_experiments.subprocess.run",
        lambda *a, **kw: pytest.fail("Changed pricing started a process"),
    )
    with pytest.raises(ValueError, match="Pricing changed"):
        execute_experiment(args, plan, "search", tmp_path)


def test_matched_arms_still_need_to_match_campaign_settings(tmp_path):
    args = arguments(tmp_path)
    plan = build_plan(args)
    pair, task = write_pair(args.results_dir, plan)
    for arm in ("control", "candidate"):
        harness = ARMS["search"][arm]
        path = args.results_dir / harness / task / pair[arm] / "config.json"
        config = json.loads(path.read_text())
        path.write_text(json.dumps({**config, "max_turns": 100}))
    report = report_campaign(args.results_dir, plan, "search")
    assert not report["comparison_ready"]
    assert any(
        "max_turns differs from campaign" in issue
        for issue in report["by_repeat"][0]["control_issues"]
    )


def test_one_step_runs_and_changed_resume_never_starts(tmp_path, monkeypatch):
    args = arguments(tmp_path)
    argv = [
        "tools",
        "--experiment",
        "search",
        "--pricing-file",
        str(args.pricing_file),
        "--results-dir",
        str(args.results_dir),
        "--model",
        "agent",
        "--judge-model",
        "judge",
        "--campaign-id",
        "campaign",
        "--execute",
    ]
    monkeypatch.setattr("sys.argv", argv)
    calls = []

    def execute(args, plan, experiment, directory):
        assert json.loads((directory / "campaign.json").read_text()) == plan
        calls.append(experiment)
        return True

    monkeypatch.setattr("evaluation.run_tool_experiments.execute_experiment", execute)
    assert main() == 0 and calls == ["search"]
    monkeypatch.setattr("sys.argv", [*argv, "--resume", "--max-output-tokens", "100"])
    with pytest.raises(SystemExit, match="2"):
        main()
    assert calls == ["search"]


def test_both_steps_cannot_be_started_together(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["tools", "--experiment", "both"])
    with pytest.raises(SystemExit, match="2"):
        main()


@pytest.mark.parametrize("failed_stage", ["agent", "judge"])
def test_explicit_failed_retry_archives_before_new_agent_call(
    tmp_path, monkeypatch, failed_stage
):
    args = arguments(tmp_path)
    task = PILOTS["search"]
    run = args.results_dir / "harness-4-search" / task / "retry"
    run.mkdir(parents=True)
    config = {
        "model": "agent",
        "region": "us-east-1",
        "max_turns": 200,
        "max_output_tokens": 32768,
        "max_total_tokens": None,
        "temperature": None,
        "pricing": json.loads(args.pricing_file.read_text()),
    }
    (run / "config.json").write_text(json.dumps(config))
    (run / "metrics.json").write_text(
        json.dumps(
            {
                "error": "fixture failure" if failed_stage == "agent" else None,
                "agent_cost_usd": 1,
            }
        )
    )
    if failed_stage == "judge":
        (run / "scores.json").write_text(
            json.dumps({"evaluation_status": "grading_error"})
        )
    monkeypatch.setattr(
        "sys.argv",
        [
            "suite",
            "--harness",
            "harness-4-search",
            "--task",
            task,
            "--model",
            "agent",
            "--judge-model",
            "judge",
            "--pricing-file",
            str(args.pricing_file),
            "--hypothesis",
            "fixture",
            "--change-description",
            "fixture",
            "--results-dir",
            str(args.results_dir),
            "--suite-id",
            "retry",
        ],
    )
    invocations = []

    def invoke(command, **kwargs):
        invocations.append(command)
        if len(invocations) == 1:
            assert not run.exists()
            run.mkdir(parents=True)
            (run / "config.json").write_text(json.dumps(config))
            (run / "metrics.json").write_text("{}")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(run_suite.subprocess, "run", invoke)
    assert run_suite.main() == 1 and not invocations
    assert (run / "metrics.json").is_file()
    monkeypatch.setattr("sys.argv", [*sys.argv, "--retry-failed"])
    assert run_suite.main() == 0 and len(invocations) == 2
    archived = list(
        (args.results_dir / "suites/harness-4-search/retry/interrupted").rglob(
            "metrics.json"
        )
    )
    assert len(archived) == 1
    assert json.loads(archived[0].read_text())["agent_cost_usd"] == 1
    if failed_stage == "judge":
        assert (archived[0].parent / "scores.json").is_file()

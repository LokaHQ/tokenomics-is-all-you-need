"""Offline checks for routing between fixed strong-model and cheap-model suites."""

import json

import pytest

from evaluation import routing_report
from evaluation.routing_report import arm, report, task_features

TASKS = (
    "corporate-ma/compare-matter-plan-against-engagement-letter",
    "healthcare-life-sciences/extract-key-terms-from-informed-consent-form",
)
CARD = {
    "models": {
        "strong": {"input": 2, "output": 10},
        "cheap": {
            "input": 0.1,
            "output": 0.5,
            "long_context": {"above_context_tokens": 1000, "input": 0.5, "output": 2.5},
        },
    }
}


def write_run(results, suite, task, model, passed, context, eligible=True):
    run = results / "harness-4" / task / suite
    run.mkdir(parents=True)
    usage = {
        "input_tokens": context,
        "output_tokens": 1000,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "context_tokens": context,
    }
    (run / "config.json").write_text(
        json.dumps(
            {
                "harness": "harness-4",
                "task": task,
                "run_id": f"harness-4/{task}/{suite}",
            }
        )
    )
    (run / "metrics.json").write_text(
        json.dumps(
            {
                "agent_cost_usd": 99.0,
                "wall_clock_seconds": 60,
                "model_calls": [{"model_id": model, "billed_usage": usage}],
            }
        )
    )
    (run / "scores.json").write_text(
        json.dumps(
            {
                "judge_model": "judge",
                "comparison_eligible": eligible,
                "all_pass": False,
                "n_passed": passed,
                "n_criteria": 40,
                "judge_cost_usd": 1.0,
            }
        )
    )


def test_policies_use_repriced_runs_and_flag_routing_errors(tmp_path):
    results = tmp_path / "results"
    write_run(results, "s1", TASKS[0], "strong", 30, 500)
    write_run(results, "s2", TASKS[0], "strong", 32, 500)
    write_run(results, "s1", TASKS[1], "strong", 31, 500)
    write_run(results, "s2", TASKS[1], "strong", 0, 500, eligible=False)
    write_run(results, "c1", TASKS[0], "cheap", 30, 500)
    write_run(results, "c1", TASKS[1], "cheap", 27, 2000)

    strong = arm(results, "harness-4", "judge", ["s1", "s2"], CARD)
    cheap = arm(results, "harness-4", "judge", ["c1"], CARD)
    assert strong[TASKS[0]]["passed_criteria"] == 31
    assert strong[TASKS[1]]["repeats"] == 1
    assert strong[TASKS[0]]["agent_cost_usd"] == pytest.approx(0.011)
    assert cheap[TASKS[0]]["agent_cost_usd"] == pytest.approx(0.00055)
    assert cheap[TASKS[1]]["agent_cost_usd"] == pytest.approx(0.0035)
    assert arm(results, "harness-4", "judge", ["c1"], None)[TASKS[0]][
        "agent_cost_usd"
    ] == pytest.approx(99.0)

    seen = []

    def decide(features):
        seen.append(features)
        return {"model": "router", "cheap_probability": 0.9, "cost_usd": 0.001}

    result = report(strong, cheap, tolerance=2, decide=decide)
    policies = result["policies"]
    assert result["by_task"][TASKS[0]]["cheap_enough"]
    assert not result["by_task"][TASKS[1]]["cheap_enough"]
    assert policies["strong_only"]["passed_criteria"] == 62
    assert policies["cheap_only"]["passed_criteria"] == 57
    assert policies["best_possible"]["passed_criteria"] == 61
    assert policies["best_possible"]["missed_escalations"] == []
    assert policies["strong_only"]["avoidable_escalations"] == [TASKS[0]]
    assert policies["router"]["missed_escalations"] == [TASKS[1]]
    assert policies["router"]["router_cost_usd"] == pytest.approx(0.002)
    assert all("criteria" not in features for features in seen)


def test_router_features_come_from_task_inputs_only():
    features = task_features(TASKS[1])
    assert features["xlsx_sources"] == 1
    assert features["cross_document_comparison"] is False
    assert set(features) == {
        "work_type",
        "cross_document_comparison",
        "source_count",
        "docx_sources",
        "xlsx_sources",
        "eml_sources",
        "source_kib",
        "instructions",
    }


def test_router_request_reads_the_cheap_probability(monkeypatch):
    sent = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {
                    "model": "typesafe/jev-1.14-20261014",
                    "answers": {
                        "route": {"probabilities": {"cheap": 0.2, "strong": 0.8}}
                    },
                    "usage": {"cost": 0.00001},
                }
            ).encode()

    def urlopen(request, timeout):
        sent["body"] = json.loads(request.data)
        sent["auth"] = request.get_header("Authorization")
        return Response()

    monkeypatch.setattr(routing_report.urllib.request, "urlopen", urlopen)
    answer = routing_report.ask_router({"source_count": 3}, "key")
    assert answer["cheap_probability"] == 0.2
    assert sent["auth"] == "Bearer key"
    assert sent["body"]["questions"]["route"]["type"] == "choice"
    assert sent["body"]["state"] == {"source_count": 3}

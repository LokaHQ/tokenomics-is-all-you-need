"""Dashboard accounting, comparison controls and safe offline HTML output."""

import copy
import json
import re

import pytest

from evaluation.dashboard import (
    _ledger,
    build_report,
    compare_reports,
    render_dashboard,
)


def test_ledger_keeps_missing_usage_and_over_limit_costs_unavailable():
    card = {
        "models": {
            "model": {
                "input": 2,
                "output": 10,
                "cache_read": 0.1,
                "cache_write": 2.5,
                "max_context_tokens": 100,
            }
        }
    }
    call = {
        "model_id": "model",
        "cost_usd": 0.000073,
        "billed_usage": {
            "input_tokens": 1,
            "output_tokens": 2,
            "cache_read_tokens": 10,
            "cache_write_tokens": 20,
            "context_tokens": 31,
        },
    }
    ledger = _ledger([call], card)
    assert sum(ledger["costs"].values()) == pytest.approx(call["cost_usd"])
    unknown = _ledger([call, {"model_id": "model", "billed_usage": None}], card)
    assert all(v is None for v in unknown["tokens"].values())
    assert all(v is None for v in unknown["costs"].values())
    over_limit = copy.deepcopy(call)
    over_limit["billed_usage"]["context_tokens"] = 101
    assert all(v is None for v in _ledger([over_limit], card)["costs"].values())


def test_comparison_allows_cache_change_but_flags_prompt_and_judge_changes():
    report = {
        "payload": {"summary": {"comparison_ready": True, "harness": "harness-2"}},
        "configurations": {"task": {"model": "sonnet", "system_prompt_sha256": "abc"}},
        "scores": {
            "task": {
                "judge_model": "judge",
                "judge_settings": {"max_output_tokens": 2048},
                "criteria_results": [{"id": "C1", "title": "Criterion"}],
            }
        },
    }
    baseline = copy.deepcopy(report)
    report["configurations"]["task"]["prompt_cache"] = {"ttl": "5m"}
    assert compare_reports(report, baseline)["controls_match"]
    report["configurations"]["task"]["system_prompt_sha256"] = "different"
    report["scores"]["task"]["judge_settings"]["max_output_tokens"] = 4096
    comparison = compare_reports(report, baseline)
    assert not comparison["controls_match"]
    assert comparison["issues"] == [
        "task: system_prompt_sha256 differs",
        "task: judge_settings differs",
    ]


def test_report_excludes_failed_run_costs_and_embeds_feedback_safely(tmp_path):
    card = {
        "models": {
            "model": {"input": 2, "output": 10, "cache_read": 0.1, "cache_write": 2.5}
        }
    }
    manifest = tmp_path / "suites/harness-2/suite/manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"judge_model": "judge", "pricing": card}))
    for name, eligible in [("eligible", True), ("failed", False)]:
        run_id = f"harness-2/area/{name}/suite"
        run = tmp_path / run_id
        run.mkdir(parents=True)
        config = {
            "harness": "harness-2",
            "model": "model",
            "task": f"area/{name}",
            "run_id": run_id,
        }
        metrics = {
            "agent_cost_usd": 1,
            "input_tokens": 10,
            "cache_read_tokens": 20,
            "cache_write_tokens": 30,
            "output_tokens": 5,
            "model_calls": [
                {
                    "model_id": "model",
                    "cost_usd": 0.000147,
                    "billed_usage": {
                        "input_tokens": 10,
                        "cache_read_tokens": 20,
                        "cache_write_tokens": 30,
                        "output_tokens": 5,
                        "context_tokens": 60,
                    },
                }
            ],
        }
        score = {
            "comparison_eligible": eligible,
            "judge_model": "judge",
            "all_pass": False,
            "n_passed": 0,
            "n_criteria": 1,
            "judge_cost_usd": 0.5,
            "criteria_results": [
                {
                    "id": "C1",
                    "title": "Check",
                    "verdict": "fail",
                    "reasoning": '</script><script>alert("x")</script>',
                }
            ],
        }
        for filename, value in [
            ("config", config),
            ("metrics", metrics),
            ("scores", score),
        ]:
            (run / f"{filename}.json").write_text(json.dumps(value))
    payload = build_report(tmp_path, "harness-2", "suite")["payload"]
    assert payload["summary"]["cost"]["agent_usd"] == 1
    assert payload["summary"]["cost"]["ineligible_agent_usd"] == 1
    assert payload["agent_ledger"]["tokens"]["cache_read_tokens"] == 20
    assert payload["uncached_same_requests_usd"] == pytest.approx(0.00017)
    html = render_dashboard(payload)
    embedded = re.search(r'id="suite-data">(.*?)</script>', html, re.S).group(1)
    assert json.loads(embedded) == payload
    assert '<script>alert("x")' not in html
    assert not re.search(r"<(?:script|link)[^>]+(?:src|href)=", html)

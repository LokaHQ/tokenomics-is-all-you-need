"""Scripted Strands agents exercise each new tool in the pinned offline Docker image."""

import json
from dataclasses import asdict
from hashlib import sha256
from importlib import import_module
from pathlib import Path

import pytest
from test_migration import ScriptedModel, docker_image  # noqa: F401

from evaluation.agent_records import load_task
from sandbox.sandbox import read_docx

ROOT = Path(__file__).resolve().parents[1]
RENDERED = import_module("harnesses.harness-3.run")
CANDIDATES = {
    "search": import_module(
        "harnesses.unsuccessful-optimizations.h3-cached-document-search.run"
    ),
    "reconciliation": import_module(
        "harnesses.unsuccessful-optimizations.h3-workbook-reconciliation.run"
    ),
}


@pytest.mark.parametrize("arm", ["search", "reconciliation"])
def test_scripted_candidate_uses_tool_and_finishes(
    tmp_path,
    arm,
    docker_image,  # noqa: F811
):
    task_id = (
        "healthcare-life-sciences/compare-privacy-policy-against-hipaa-requirements"
    )
    task = load_task(ROOT / "tasks", task_id)
    runner = CANDIDATES[arm]
    name = task.deliverables[0]
    reconciliation = (
        "reconcile_workbook",
        {
            "path": "/workspace/documents/baa-inventory.xlsx",
            "operation": "compare_aggregates",
            "options": {
                "detail": {"sheet": "BAA Inventory"},
                "checks": [
                    {
                        "operation": "count",
                        "summary_sheet": "Summary",
                        "summary_cell": "B2",
                    },
                ],
            },
        },
    )
    if arm == "search":
        first = (
            "search_documents",
            {
                "paths": [
                    "/workspace/documents/mhp-privacy-policy.docx",
                    "/workspace/documents/engagement-letter.docx",
                ],
                "queries": ["privacy", "scope"],
            },
        )
        extra = [
            (
                "read_document",
                {
                    "path": "/workspace/documents/mhp-privacy-policy.docx",
                    "offset": 1,
                    "limit": 2,
                },
            )
        ]
    else:
        first = reconciliation
        extra = []
    model = ScriptedModel(
        [
            [first, *extra],
            [
                (
                    "write",
                    {
                        "path": "/workspace/memo.md",
                        "content": "# Deterministic tool integration memo",
                    },
                )
            ],
            [
                (
                    "render_docx",
                    {
                        "markdown_path": "/workspace/memo.md",
                        "filename": name,
                    },
                )
            ],
            [("finish", {"summary": "Created and validated the memo"})],
        ],
        cache_config=runner.prompt_cache_config(),
    )
    run = tmp_path / "run"
    metrics = runner.run_task(
        task,
        model,
        model_id="local",
        run_dir=run,
        run_id="test",
        max_turns=6,
        max_total_tokens=None,
    )
    assert metrics["finished_cleanly"] and not metrics["cache_policy_violation"]
    tool_name = "search_documents" if arm == "search" else "reconcile_workbook"
    events = [e for e in metrics["tool_events"] if e["name"] == tool_name]
    assert len(events) == 1 and events[0]["status"] == "success"
    assert events[0]["consumed_by_model"] and events[0]["document_tool"]
    assert any(
        e["name"] == "reconcile_workbook" and e["status"] == "success"
        for e in metrics["tool_events"]
    ) == (arm != "search")
    assert "Deterministic tool integration memo" in read_docx(run / "output" / name)
    config = json.loads((run / "config.json").read_text())
    original_prompt = RENDERED.PROMPT.read_text()
    assert (
        config["system_prompt_sha256"] == sha256(original_prompt.encode()).hexdigest()
    )
    assert config["prompt_cache"] == asdict(runner.prompt_cache_config())
    assert config["experiment"]["base"] == "harness-4"
    assert "bash" not in config["tools"]
    assert config["tools"] == [
        *RENDERED.local_tools.TOOL_NAMES,
        *(["reconcile_workbook"] if arm != "search" else []),
        *(["search_documents"] if arm == "search" else []),
    ]
    assert any(
        e["name"] == "render_docx" and e["status"] == "success"
        for e in metrics["tool_events"]
    )
    if arm == "search":
        assert metrics["document_cache_misses"] == 2
        assert metrics["document_cache_hits"] == 1


def test_candidates_keep_local_copies_of_the_renderer_inputs():
    for runner in CANDIDATES.values():
        assert runner.PROMPT.read_bytes() == RENDERED.PROMPT.read_bytes()
        assert runner.prompt_cache_config() == RENDERED.prompt_cache_config()
        assert runner.SKILLS.parent == runner.PROMPT.parent

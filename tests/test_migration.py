"""Offline regressions for the Harvey LAB migration."""

import asyncio
import json
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from strands.models import CacheConfig, Model
from strands.sandbox.docker import DockerSandbox
from strands.sandbox.errors import SandboxTimeoutError
from strands.sandbox.types import ExecutionResult

from evaluation import run_eval
from sandbox.sandbox import (
    IMAGE,
    WorkspaceSandbox,
    parse_document,
    read_docx,
    workspace,
)

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "harnesses/harness-1"
TASK_ID = "corporate-ma/compare-matter-plan-against-engagement-letter"
TASK_DIR = ROOT / "tasks" / TASK_ID
MEMO = "discrepancy-analysis-memo.docx"


@pytest.fixture
def docker_image():
    """Use only an already installed local sandbox image."""
    try:
        subprocess.run(
            ["docker", "image", "inspect", IMAGE],
            check=True,
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        pytest.skip("Local Harvey sandbox image is unavailable")


def test_failed_infrastructure_and_missing_work_have_different_scores(tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps({"task": TASK_ID, "run_id": "test"})
    )

    def judge(_prompt):
        pytest.fail("No work product should reach the judge")

    missing = run_eval.evaluate_run(tmp_path, "local", judge)
    assert missing["score"] == 0
    assert missing["comparison_eligible"]
    assert missing["n_criteria"] == 33

    (tmp_path / "metrics.json").write_text(
        json.dumps(
            {"run_status": "infrastructure_error", "error": "Could not start sandbox"}
        )
    )
    failed = run_eval.evaluate_run(tmp_path, "local", judge)
    assert failed["score"] is None
    assert failed["run_error"] == "Could not start sandbox"
    assert not failed["comparison_eligible"]
    assert failed["criteria_results"] == []


def test_separate_judge_results_and_dual_score(tmp_path, monkeypatch):
    run = tmp_path / "test"
    (run / "output").mkdir(parents=True)
    (run / "config.json").write_text(json.dumps({"task": TASK_ID, "run_id": "test"}))
    (run / "output" / MEMO).touch()
    monkeypatch.setattr(run_eval, "_read_deliverable", lambda _: "Test memo")

    def model(**options):
        return SimpleNamespace(
            options=options,
            client=SimpleNamespace(meta=SimpleNamespace(region_name="test-region")),
        )

    def agent(*, model, **_options):
        verdict = "pass" if model.options["model_id"] == "test-a" else "fail"
        return lambda *_args, **_kwargs: SimpleNamespace(
            structured_output=run_eval.Verdict(
                verdict=verdict, reasoning="local fixture"
            )
        )

    monkeypatch.setattr(run_eval, "BedrockModel", model)
    monkeypatch.setattr(run_eval, "Agent", agent)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_eval",
            "--run-id",
            "test",
            "--results-dir",
            str(tmp_path),
            "--judges",
            "test-a",
            "test-b",
        ],
    )
    assert run_eval.main() == 0
    aggregate = json.loads((run / "scores_dual.json").read_bytes())
    assert aggregate["dual_all_pass_rate"] == 0.5
    assert aggregate["dual_criterion_pass"] == 0.5
    assert aggregate["comparison_eligible"]
    assert set(aggregate["per_judge"]) == {"test-a", "test-b"}
    first_results = {
        path.name: path.read_bytes() for path in run.glob("scores_judge_*.json")
    }
    assert len(first_results) == 2
    sys.argv[-3:] = ["--judge-model", "test-c"]
    assert run_eval.main() == 0
    assert all(
        (run / name).read_bytes() == data for name, data in first_results.items()
    )


async def test_shell_and_parser_use_harveys_separate_deadlines(monkeypatch):
    calls = []

    async def execute_streaming(self, command, *, timeout, **kwargs):
        calls.append((command, timeout))
        yield ExecutionResult(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr(DockerSandbox, "execute_streaming", execute_streaming)
    sandbox = WorkspaceSandbox("fixture")
    await sandbox.execute("true", timeout=120)
    await parse_document(sandbox, "docx", "/workspace/documents/a b.docx")

    assert calls[0][1] == 65
    assert "60s bash -lc" in calls[0][0]
    assert calls[1][1] == 125
    assert "120s bash -lc" in calls[1][0] and "parse-doc docx" in calls[1][0]


def test_workspace_contract_and_command_limits(tmp_path, docker_image):
    source = tmp_path / "documents"
    skills = tmp_path / "skills"
    source.mkdir()
    skills.mkdir()
    (source / "reference.txt").write_text("fixture", encoding="utf-8")

    async def probe():
        with workspace(source, skills) as sandbox:
            config = json.loads(
                subprocess.check_output(
                    [
                        "docker",
                        "container",
                        "inspect",
                        "--format",
                        "{{json .HostConfig}}",
                        sandbox.container,
                    ],
                    timeout=5,
                )
            )
            assert config["NanoCpus"] == 2_000_000_000
            assert config["Memory"] == 2 * 1024**3
            assert config["PidsLimit"] == 256
            assert config["NetworkMode"] == "none"
            assert config["ReadonlyRootfs"]
            assert config["CapDrop"] == ["ALL"]
            assert (
                await sandbox.execute(
                    'shopt -q login_shell && [[ "$PWD" == "$WORKSPACE_DIR" && '
                    '"$WORKSPACE_DIR" == /workspace && "$DOCUMENTS_DIR" == /workspace/documents && '
                    '"$OUTPUT_DIR" == /workspace/output ]] && '
                    "command -v parse-doc pandoc libreoffice && "
                    '[[ -r "$DOCUMENTS_DIR/reference.txt" && -w "$OUTPUT_DIR" ]]'
                )
            ).exit_code == 0
            assert (await sandbox.execute("touch documents/new.txt")).exit_code != 0
            assert (await sandbox.execute("touch skills/new.txt")).exit_code != 0
            with pytest.raises(SandboxTimeoutError):
                await sandbox.execute("sleep 0.8; touch late-file", timeout=0.2)
            await asyncio.sleep(0.85)
            assert (await sandbox.execute("test ! -e late-file")).exit_code == 0
            with pytest.raises(ValueError, match="1 MiB"):
                await sandbox.execute("head -c 2000000 /dev/zero")
            text = "word " * 21_000
            await sandbox.write_text("/workspace/large.txt", text)
            assert await sandbox.read_text("/workspace/large.txt") == text
        assert (
            subprocess.run(
                ["docker", "container", "inspect", sandbox.container],
                capture_output=True,
                timeout=5,
                check=False,
            ).returncode
            != 0
        )

    asyncio.run(probe())


class ScriptedModel(Model):
    """Supply deterministic SDK tool calls without a provider."""

    def __init__(self, calls, *, cache_config=None, usage=None):
        self.calls = iter(calls)
        self.cache_config = cache_config
        self.usage = usage or {"inputTokens": 10, "outputTokens": 2, "totalTokens": 12}

    def update_config(self, **_kwargs):
        pass

    def get_config(self):
        return {"model_id": "local", "cache_config": self.cache_config}

    async def structured_output(self, *_args, **_kwargs):
        pytest.fail("Harness should use the agent loop")

    async def stream(self, messages, tool_specs=None, system_prompt=None, **_kwargs):
        calls = next(self.calls)
        yield {"messageStart": {"role": "assistant"}}
        for index, (name, arguments) in enumerate(calls):
            yield {
                "contentBlockStart": {
                    "contentBlockIndex": index,
                    "start": {
                        "toolUse": {
                            "name": name,
                            "toolUseId": f"t{len(messages)}-{index}",
                        }
                    },
                }
            }
            yield {
                "contentBlockDelta": {
                    "contentBlockIndex": index,
                    "delta": {"toolUse": {"input": json.dumps(arguments)}},
                }
            }
            yield {"contentBlockStop": {"contentBlockIndex": index}}
        yield {"messageStop": {"stopReason": "tool_use"}}
        yield {
            "metadata": {
                "usage": self.usage,
                "metrics": {"latencyMs": 1200},
            }
        }


@pytest.mark.parametrize("cached", [False, True])
def test_agent_repairs_docx_reads_it_back_and_finishes(tmp_path, docker_image, cached):
    runner = import_module(
        "harnesses.harness-2.run" if cached else "harnesses.harness-1.run"
    )
    task = runner.load_task(ROOT / "tasks", TASK_ID)
    calls = [
        [
            (
                "read_document",
                {"path": "/workspace/documents/matter-plan.docx", "offset": 9000},
            ),
            ("write", {"path": f"/workspace/output/{MEMO}", "content": "not a DOCX"}),
            ("finish", {"summary": "First draft"}),
        ],
        [
            (
                "write",
                {"path": "/workspace/memo.md", "content": "# Repaired test memo"},
            ),
            (
                "bash",
                {
                    "command": f"python skills/docx/scripts/generate_from_md.py memo.md output/{MEMO}"
                },
            ),
            ("read_document", {"path": f"/workspace/output/{MEMO}"}),
            ("finish", {"summary": "Repaired document"}),
            (
                "write",
                {"path": f"/workspace/output/{MEMO}", "content": "late overwrite"},
            ),
        ],
    ]
    run = tmp_path / "run"
    metrics = runner.run_task(
        task,
        ScriptedModel(
            calls,
            cache_config=CacheConfig(ttl="5m", tools_ttl=True, messages_ttl=True)
            if cached
            else None,
            usage={
                "inputTokens": 10,
                "outputTokens": 2,
                "totalTokens": 12,
                "cacheReadInputTokens": 100,
                "cacheWriteInputTokens": 20,
            }
            if cached
            else None,
        ),
        model_id="local",
        run_dir=run,
        run_id="test",
        max_turns=4,
        max_total_tokens=None,
    )
    assert metrics["finished_cleanly"]
    assert metrics["documents_read"] == 0
    assert metrics["finish_summary"] == "Repaired document"
    assert metrics["model_calls"][0]["usage"]["totalTokens"] == 12
    assert metrics["model_calls"][0]["bedrock_reported_latency_seconds"] == 1.2
    assert metrics["model_wait_detail"]["bedrock_reported_latency_seconds"] == 2.4
    assert metrics["model_calls"][0]["context_estimate"]["tool_schema"] > 0
    assert metrics["failed_finish_attempts"] == 1
    assert metrics["recovery_input_tokens"] == 10
    assert metrics["cache_policy_violation"] is False
    assert metrics["run_status"] == "completed"
    transcript = (run / "transcript.jsonl").read_text()
    assert "Invalid DOCX package" in transcript
    assert "The run has finished." in transcript
    assert "Repaired test memo" in read_docx(run / "output" / MEMO)
    config = json.loads((run / "config.json").read_bytes())
    assert config["task_sha256"] == task.definition_sha256
    assert config["max_total_tokens"] is None
    assert config["bedrock_read_timeout_seconds"] is None
    assert config["sandbox_limits"] == {
        "cpus": 2,
        "memory": "2g",
        "pids": 256,
        "document_parse_timeout": 120,
    }
    assert config["harness"] == ("harness-2" if cached else "harness-1")
    if cached:
        assert config["prompt_cache"]["ttl"] == "5m"
        assert metrics["cache_read_tokens"] == 200
        assert metrics["cache_write_tokens"] == 40
        scores = run_eval.evaluate_run(
            run,
            "local",
            lambda _: run_eval.Verdict(verdict="pass", reasoning="fixture"),
        )
        assert scores["comparison_eligible"]


def test_word_reference_only_comment_reaches_judge(tmp_path, docker_image):
    output = tmp_path / "output"
    output.mkdir()
    reviewed = output / MEMO
    (tmp_path / "config.json").write_text(
        json.dumps({"task": TASK_ID, "run_id": "test"})
    )
    word = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    rels = "http://schemas.openxmlformats.org/package/2006/relationships"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with ZipFile(reviewed, "w") as package:
        package.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
            "</Types>",
        )
        package.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{rels}"><Relationship Id="rId1" Type="{office}/officeDocument" Target="word/document.xml"/></Relationships>',
        )
        package.writestr(
            "word/_rels/document.xml.rels",
            f'<Relationships xmlns="{rels}"><Relationship Id="rId1" Type="{office}/comments" Target="comments.xml"/></Relationships>',
        )
        package.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{word}"><w:body><w:p><w:r><w:t>Payment clause</w:t></w:r>'
            '<w:r><w:commentReference w:id="0"/></w:r></w:p></w:body></w:document>',
        )
        package.writestr(
            "word/comments.xml",
            f'<w:comments xmlns:w="{word}"><w:comment w:id="0" w:author="Reviewer" w:date="2026-01-01T00:00:00Z">'
            "<w:p><w:r><w:t>Confirm the payment date.</w:t></w:r></w:p></w:comment></w:comments>",
        )

    def judge(prompt):
        assert "Payment clause" in prompt
        assert prompt.count("Confirm the payment date.") == 1
        return run_eval.Verdict(
            verdict="pass", reasoning="Reference-only comment recovered"
        )

    scores = run_eval.evaluate_run(tmp_path, "local", judge)
    assert scores["n_passed"] == scores["n_criteria"] == 33

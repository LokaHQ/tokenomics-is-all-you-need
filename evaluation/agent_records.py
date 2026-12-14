"""Task loading, run records, and command-line arguments shared by the harnesses."""

import argparse
import json
import subprocess
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path, PurePosixPath
from time import monotonic
from uuid import uuid4

from strands.hooks import (
    AfterModelCallEvent,
    AfterToolCallEvent,
    AfterToolsEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookRegistry,
    MessageAddedEvent,
)
from strands.models import BedrockModel, Model
from strands.types.session import encode_bytes_values

from evaluation.telemetry import (
    estimate_tokens,
    model_timing,
    normalize_usage,
    price_usage,
    sum_known_costs,
    summarize_model_timing,
)
from sandbox.sandbox import (
    COMMAND_TIMEOUT,
    CPU_LIMIT,
    DOCUMENT_PARSE_TIMEOUT,
    DOCUMENTS,
    IMAGE,
    MEMORY_LIMIT,
    PIDS_LIMIT,
)

ROOT = Path(__file__).resolve().parents[1]
BEDROCK_READ_TIMEOUT = 600
PARSER_FORMATS = frozenset({"docx", "pdf", "pptx", "xlsx"})


def code_revision() -> dict | None:
    """Record the checked-out revision, and whether the tree it ran from was clean."""
    try:
        commit = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if commit.returncode != 0:
            return None
        status = subprocess.run(
            ["git", "-C", str(ROOT), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return {
        "commit": commit.stdout.strip(),
        # A dirty tree means the commit alone does not identify the code that ran.
        "clean_worktree": status.returncode == 0 and not status.stdout.strip(),
    }


@dataclass(frozen=True)
class Task:
    """The portion of a Harvey LAB task used during generation."""

    id: str
    instructions: str
    documents: Path
    sources: tuple[str, ...]
    deliverables: tuple[str, ...]
    definition_sha256: str


def load_task(tasks_dir: Path, task_id: str) -> Task:
    """Load the task prompt, source inventory, and expected deliverable names."""
    parts = task_id.split("/")
    if len(parts) < 2 or any(part in {"", ".", ".."} for part in parts):
        raise ValueError(
            f"Expected a task ID like practice-area/task-slug, got {task_id!r}"
        )
    directory = (tasks_dir / task_id).resolve()
    if not directory.is_relative_to(tasks_dir.resolve()):
        raise ValueError(f"Task is outside the benchmark directory: {task_id!r}")
    config = directory / "task.json"
    try:
        definition = config.read_bytes()
        data = json.loads(definition)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid task JSON in {config}: {exc}") from exc
    instructions = data.get("instructions") or (
        directory / "instructions.md"
    ).read_text(encoding="utf-8")
    if not isinstance(instructions, str) or not instructions.strip():
        raise ValueError(f"Expected nonempty task instructions in {directory}")
    expected = data.get("deliverables")
    if not isinstance(expected, dict) or not expected:
        raise ValueError(f"Expected a nonempty deliverables map in {config}")
    for name in expected.values():
        if (
            not isinstance(name, str)
            or name in {"", ".", ".."}
            or Path(name).name != name
            or "\x00" in name
        ):
            raise ValueError(
                f"Expected a deliverable basename in {config}, got {name!r}"
            )
    names = tuple(dict.fromkeys(expected.values()))
    documents = (directory / (data.get("docs_dir") or "documents")).resolve()
    if not documents.is_relative_to(tasks_dir.resolve()) or not documents.is_dir():
        raise ValueError(
            f"Expected a source directory under {tasks_dir}, got {documents}"
        )
    sources = []
    for path in sorted(documents.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink in task documents: {path}")
        if path.is_file():
            if path.name == "task.json":
                raise ValueError(
                    f"Task rubric would be visible in the workspace: {path}"
                )
            sources.append(path.relative_to(documents).as_posix())
    return Task(
        task_id,
        instructions,
        documents,
        tuple(sources),
        names,
        sha256(definition).hexdigest(),
    )


class RunLog:
    """Record the Strands conversation and successful source reads."""

    def __init__(
        self,
        path: Path,
        sources: tuple[str, ...],
        model_id: str,
        rate_card: dict | None,
        system_prompt: str,
        user_prompt: str,
    ) -> None:
        self.path = path
        self.sources = set(sources)
        self.model_id = model_id
        self.rate_card = rate_card
        self.system_prompt = system_prompt
        self.user_prompt = user_prompt
        self.read = set[str]()
        self.calls = Counter[str]()
        self.tool_events: list[dict] = []
        self.tool_starts: dict[str, float] = {}
        self.tool_fingerprints: set[str] = set()
        self.pending_document_cache: bool | None = None
        self.pending_tool_metadata: dict | None = None
        self.document_parse_seconds = 0.0
        self.document_cache_hits = 0
        self.document_cache_misses = 0
        self.parsed_paths: set[str] = set()
        self.repeated_parses = 0
        self.failed_finish_attempts = 0
        self.first_finish_call_index: int | None = None
        self.model_started: float | None = None
        self.context_estimate: dict | None = None
        self.finish_summary: str | None = None
        self.provider_stop_reason: str | None = None
        self.model_calls: list[dict] = []

    def register_hooks(self, registry: HookRegistry, **kwargs) -> None:
        """Register transcript and tool metrics hooks."""
        registry.add_callback(MessageAddedEvent, self.message_added)
        registry.add_callback(AfterToolCallEvent, self.tool_called)
        registry.add_callback(AfterToolsEvent, self.tools_finished)
        registry.add_callback(AfterModelCallEvent, self.model_called)
        registry.add_callback(BeforeModelCallEvent, self.before_model)
        registry.add_callback(BeforeToolCallEvent, self.before_tool)

    def before_tool(self, event: BeforeToolCallEvent) -> None:
        """Keep later calls in the same batch from changing validated outputs."""
        self.tool_starts[event.tool_use["toolUseId"]] = monotonic()
        self.pending_document_cache = None
        self.pending_tool_metadata = None
        if self.finish_summary is not None:
            event.cancel_tool = "The run has finished."

    def before_model(self, event: BeforeModelCallEvent) -> None:
        """Measure call time and approximate the context sent to the provider."""
        for call in self.tool_events:
            call["consumed_by_model"] = True
        history = []
        tool_results = []
        for message in event.agent.messages[1:]:
            blocks = message.get("content", [])
            history.extend(block for block in blocks if "toolResult" not in block)
            tool_results.extend(block for block in blocks if "toolResult" in block)
        tool_config = getattr(event.agent, "tool_config", {}) or {}
        estimates = {
            "system_prompt": estimate_tokens(self.system_prompt),
            "task": estimate_tokens(self.user_prompt),
            "tool_schema": estimate_tokens(tool_config.get("tools", [])),
            "history": estimate_tokens(history),
            "tool_results": estimate_tokens(tool_results),
        }
        if event.agent.messages:
            initial_blocks = event.agent.messages[0].get("content", [])
            if (
                len(initial_blocks) > 1
                and initial_blocks[0].get("text") == self.user_prompt
            ):
                estimates["initial_attachments"] = estimate_tokens(initial_blocks[1:])
        self.context_estimate = {
            "method": "serialized characters / 4; approximate, not billed tokens",
            **estimates,
            "total": sum(estimates.values()),
        }
        self.model_started = monotonic()

    def model_called(self, event: AfterModelCallEvent) -> None:
        """Record model stops and cumulative usage alongside the native transcript."""
        duration = (
            round(monotonic() - self.model_started, 3)
            if self.model_started is not None
            else None
        )
        self.model_started = None
        self.provider_stop_reason = (
            event.stop_response.stop_reason if event.stop_response else None
        )
        metadata = (
            event.stop_response.message.get("metadata", {})
            if event.stop_response
            else {}
        )
        raw_usage = metadata.get("usage")
        billed_usage = normalize_usage(raw_usage)
        self.model_calls.append(
            {
                "model_id": self.model_id,
                "call_index": len(self.model_calls) + 1,
                "duration_seconds": duration,
                **model_timing(duration, metadata.get("metrics")),
                "timing_source": "sdk_after_model_call_hook",
                "stop_reason": self.provider_stop_reason,
                "error_type": type(event.exception).__name__
                if event.exception
                else None,
                "usage": raw_usage,
                "billed_usage": billed_usage,
                "cost_usd": price_usage(billed_usage, self.model_id, self.rate_card),
                "context_estimate": self.context_estimate,
                "phase": "recovery"
                if self.first_finish_call_index is not None
                else "initial",
            }
        )

    def tools_finished(self, event: AfterToolsEvent) -> None:
        """Ask Strands to end the turn after a successful finish tool call."""
        if self.finish_summary is not None:
            event.end_turn = self.finish_summary

    def message_added(self, event: MessageAddedEvent) -> None:
        """Append a Strands message to the JSONL transcript."""
        with self.path.open("a", encoding="utf-8") as transcript:
            transcript.write(
                json.dumps(encode_bytes_values(event.message), ensure_ascii=False)
                + "\n"
            )

    def tool_called(self, event: AfterToolCallEvent) -> None:
        """Count tool calls and track source files opened through read tools."""
        name = event.tool_use["name"]
        self.calls[name] += 1
        tool_id = event.tool_use["toolUseId"]
        started = self.tool_starts.pop(tool_id, None)
        duration = getattr(event, "duration", None)
        if duration is None and started is not None:
            duration = monotonic() - started
        fingerprint = sha256(
            json.dumps(
                [name, event.tool_use.get("input", {})],
                sort_keys=True,
                default=str,
            ).encode()
        ).hexdigest()
        repeated = fingerprint in self.tool_fingerprints
        self.tool_fingerprints.add(fingerprint)
        result = event.result if isinstance(event.result, dict) else {}
        status = result.get("status", "error")
        content = result.get("content", [])
        output_bytes = len(
            json.dumps(content, ensure_ascii=False, default=str).encode()
        )
        self.tool_events.append(
            {
                "name": name,
                "status": status,
                "duration_seconds": round(duration, 3)
                if duration is not None
                else None,
                "result_bytes": output_bytes,
                "repeated_exact_call": repeated,
                "cache_hit": self.pending_document_cache
                if name == "read_document"
                else None,
                "consumed_by_model": False,
                **(
                    {"document_tool": self.pending_tool_metadata}
                    if self.pending_tool_metadata is not None
                    else {}
                ),
            }
        )
        if name == "finish":
            if self.first_finish_call_index is None:
                self.first_finish_call_index = len(self.model_calls)
            if status != "success":
                self.failed_finish_attempts += 1
        if name in {"read", "read_document"} and status == "success":
            path = event.tool_use["input"].get("path", "")
            if (
                name == "read"
                and PurePosixPath(path).suffix.lower().lstrip(".") in PARSER_FORMATS
            ):
                return
            if name == "read":
                text = "".join(
                    block.get("text", "") for block in event.result["content"]
                )
                if text.startswith("[File has ") and "is past the end." in text:
                    return
            path = PurePosixPath(path).as_posix()
            if path.startswith(f"{DOCUMENTS}/"):
                relative = PurePosixPath(path).relative_to(DOCUMENTS).as_posix()
                if relative in self.sources:
                    self.read.add(relative)


def _write_json(path: Path, data: dict) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def start_run(
    task: Task,
    model: Model,
    *,
    model_id: str,
    run_dir: Path,
    run_id: str,
    max_turns: int,
    max_total_tokens: int | None,
    image: str,
    rate_card: dict | None,
    harness_name: str,
    cache_policy: str,
    prompt_path: Path,
    skills_path: Path,
    include_manuals: bool,
    tool_names: tuple[str, ...],
    extra_config: dict | None = None,
) -> RunLog:
    """Create the run directory, assemble its prompt, and record its configuration."""
    run_dir.mkdir(parents=True, exist_ok=False)
    output = run_dir / "output"
    output.mkdir()
    config = {"task": task.id, "model": model_id, "run_id": run_id}
    manuals = (
        [
            path.read_text(encoding="utf-8")
            for path in sorted(skills_path.glob("*/SKILL.md"))
        ]
        if include_manuals
        else []
    )
    system_prompt = "\n\n".join([prompt_path.read_text(encoding="utf-8"), *manuals])
    user_prompt = task.instructions
    log = RunLog(
        run_dir / "transcript.jsonl",
        task.sources,
        model_id,
        rate_card,
        system_prompt,
        user_prompt,
    )
    log.path.touch()
    model_config = model.get_config()
    prompt_cache = model_config.get("cache_config")
    _write_json(
        run_dir / "config.json",
        {
            **config,
            "harness": harness_name,
            "tools": list(tool_names),
            **(extra_config or {}),
            "transcript_format": "strands-message-jsonl",
            "strands_version": version("strands-agents"),
            "metrics_schema": 2,
            "cache_policy": cache_policy,
            "prompt_cache": asdict(prompt_cache) if prompt_cache is not None else None,
            "cache_reuse": "provider_managed_prefix_reuse_without_explicit_warmup"
            if prompt_cache is not None
            else None,
            "pricing": rate_card,
            "model_provider": "bedrock-converse"
            if isinstance(model, BedrockModel)
            else type(model).__name__,
            "region": model.client.meta.region_name
            if isinstance(model, BedrockModel)
            else None,
            "bedrock_read_timeout_seconds": model.client.meta.config.read_timeout
            if isinstance(model, BedrockModel)
            else None,
            "temperature": model_config.get("temperature"),
            "max_output_tokens": model_config.get("max_tokens"),
            "max_turns": max_turns,
            "max_total_tokens": max_total_tokens,
            "shell_timeout": COMMAND_TIMEOUT,
            "sandbox_image": image,
            "sandbox_limits": {
                "cpus": CPU_LIMIT,
                "memory": MEMORY_LIMIT,
                "pids": PIDS_LIMIT,
                "document_parse_timeout": DOCUMENT_PARSE_TIMEOUT,
            },
            "system_prompt_sha256": sha256(system_prompt.encode()).hexdigest(),
            "user_prompt_sha256": sha256(user_prompt.encode()).hexdigest(),
            "task_sha256": task.definition_sha256,
            "source_sha256": {
                name: sha256((task.documents / name).read_bytes()).hexdigest()
                for name in task.sources
            },
            "skill_sha256": {
                file.relative_to(skills_path).as_posix(): sha256(
                    file.read_bytes()
                ).hexdigest()
                for file in sorted(skills_path.rglob("*"))
                if file.is_file()
            },
            "code_revision": code_revision(),
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    return log


def write_run_metrics(
    log: RunLog,
    agent,
    result,
    *,
    task_id: str,
    run_id: str,
    start: float,
    sandbox_setup_seconds: float,
    export_seconds: float,
    export_errors: dict,
    infrastructure_errors: dict,
    failure: str | None,
    failure_type: str | None,
    model_limit: str | None,
    cache_permitted: bool,
) -> dict:
    """Save usage, timing, and outcome even when the agent or sandbox fails."""
    run_dir = log.path.parent
    config = {"task": task_id, "model": log.model_id, "run_id": run_id}
    sdk_metrics = agent.event_loop_metrics if agent else None
    usage = sdk_metrics.accumulated_usage if sdk_metrics else {}
    billed_calls = [
        call["billed_usage"]
        for call in log.model_calls
        if call["billed_usage"] is not None
    ]

    def token_total(field: str, fallback: int) -> int:
        return sum(call[field] for call in billed_calls) if billed_calls else fallback

    input_tokens = token_total("input_tokens", usage.get("inputTokens", 0))
    output_tokens = token_total("output_tokens", usage.get("outputTokens", 0))
    cache_read_tokens = token_total("cache_read_tokens", 0)
    cache_write_tokens = token_total("cache_write_tokens", 0)
    total_tokens = token_total("total_tokens", usage.get("totalTokens", 0))
    first_finish = log.first_finish_call_index
    initial_calls = log.model_calls[:first_finish]
    recovery_calls = log.model_calls[first_finish:] if first_finish is not None else []
    wall_clock_seconds = round(monotonic() - start, 2)
    model_wait_seconds = sum(call["duration_seconds"] or 0 for call in log.model_calls)
    tool_total_seconds = sum(call["duration_seconds"] or 0 for call in log.tool_events)
    tool_execution_seconds = max(0.0, tool_total_seconds - log.document_parse_seconds)
    measured_seconds = (
        sandbox_setup_seconds
        + export_seconds
        + model_wait_seconds
        + tool_execution_seconds
        + log.document_parse_seconds
    )
    stop_reason = result.stop_reason if result else None
    finished = log.finish_summary is not None and stop_reason == "end_turn"
    metrics = {
        **config,
        "turn_count": sdk_metrics.cycle_count if sdk_metrics else 0,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "context_tokens": input_tokens + cache_read_tokens + cache_write_tokens,
        "total_tokens": total_tokens,
        "agent_cost_usd": sum_known_costs(log.model_calls),
        "initial_cost_usd": sum_known_costs(initial_calls),
        "initial_input_tokens": sum(
            call["billed_usage"]["input_tokens"]
            for call in initial_calls
            if call["billed_usage"] is not None
        ),
        "initial_output_tokens": sum(
            call["billed_usage"]["output_tokens"]
            for call in initial_calls
            if call["billed_usage"] is not None
        ),
        "cache_policy_violation": bool(cache_read_tokens or cache_write_tokens)
        and not cache_permitted,
        "wall_clock_seconds": wall_clock_seconds,
        "time_breakdown_seconds": {
            "sandbox_setup": round(sandbox_setup_seconds, 3),
            "model_wait": round(model_wait_seconds, 3),
            "tool_execution_excluding_parse": round(tool_execution_seconds, 3),
            "document_parse": round(log.document_parse_seconds, 3),
            "export": round(export_seconds, 3),
            "other": round(max(0.0, wall_clock_seconds - measured_seconds), 3),
        },
        "model_wait_detail": summarize_model_timing(log.model_calls),
        "stop_reason": stop_reason,
        "finish_reason": "finish_tool"
        if finished
        else stop_reason or model_limit or "error",
        "provider_stop_reason": log.provider_stop_reason,
        "model_calls": log.model_calls,
        "tool_events": log.tool_events,
        "document_cache_hits": log.document_cache_hits,
        "document_cache_misses": log.document_cache_misses,
        "repeated_document_parses": log.repeated_parses,
        "failed_finish_attempts": log.failed_finish_attempts,
        "invalid_export_count": len(export_errors),
        "repeated_tool_calls": sum(
            call["repeated_exact_call"] for call in log.tool_events
        ),
        "large_tool_results": sum(
            call["result_bytes"] > 24_000 for call in log.tool_events
        ),
        "unconsumed_tool_results": sum(
            not call["consumed_by_model"] and call["name"] != "finish"
            for call in log.tool_events
        ),
        "recovery_start_signal": "first_finish_attempt"
        if log.first_finish_call_index is not None
        else None,
        "recovery_input_tokens": sum(
            call["billed_usage"]["input_tokens"]
            for call in recovery_calls
            if call["billed_usage"] is not None
        )
        if first_finish is not None
        else None,
        "recovery_output_tokens": sum(
            call["billed_usage"]["output_tokens"]
            for call in recovery_calls
            if call["billed_usage"] is not None
        )
        if first_finish is not None
        else None,
        "recovery_cost_usd": sum_known_costs(recovery_calls)
        if first_finish is not None
        else None,
        "run_status": (
            "infrastructure_error"
            if infrastructure_errors or (failure_type and not model_limit)
            else "completed"
        ),
        "finish_summary": log.finish_summary,
        "finished_cleanly": (
            failure is None
            and not infrastructure_errors
            and not export_errors
            and (finished or stop_reason in {"end_turn", "stop_sequence"})
        ),
        "final_response": str(result).strip() if result else None,
        "total_documents": len(log.sources),
        "documents_read": len(log.read),
        "documents_read_list": sorted(log.read),
        "documents_skipped": len(log.sources - log.read),
        "documents_skipped_list": sorted(log.sources - log.read),
        "tool_calls": dict(log.calls),
        "deliverable_errors": export_errors,
        "export_infrastructure_errors": infrastructure_errors,
        "error": failure,
        "error_type": failure_type,
        "completed_at": datetime.now(UTC).isoformat(),
    }
    _write_json(run_dir / "metrics.json", metrics)
    return metrics


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Must be a positive integer")
    return number


def parse_run_args(name: str, *, fixed_model: str | None = None) -> argparse.Namespace:
    """Parse the shared single-task runner command line."""
    parser = argparse.ArgumentParser(description=f"Run a Harvey LAB task with {name}.")
    parser.add_argument("--task", required=True, help="Harvey LAB task ID under tasks/")
    parser.add_argument(
        "--model",
        required=fixed_model is None,
        default=fixed_model,
        choices=(fixed_model,) if fixed_model is not None else None,
        help="Bedrock model ID, inference profile ID, or ARN",
    )
    parser.add_argument(
        "--region", help="AWS region, falling back to standard AWS configuration"
    )
    parser.add_argument("--max-turns", type=_positive_int, default=200)
    parser.add_argument(
        "--max-total-tokens",
        type=_positive_int,
        help="Optional soft cumulative SDK token limit",
    )
    parser.add_argument("--max-output-tokens", type=_positive_int, default=32768)
    parser.add_argument(
        "--temperature",
        type=float,
        help="Set only for models that support sampling temperature",
    )
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results")
    parser.add_argument(
        "--run-id",
        help="Optional run path relative to results-dir, used by suite orchestration",
    )
    parser.add_argument("--sandbox-image", default=IMAGE)
    parser.add_argument(
        "--pricing-file",
        type=Path,
        help="Dated USD per million token rates; omit for unpriced usage",
    )
    return parser.parse_args()


def run_location(
    results_dir: Path, run_id: str | None, harness_id: str, task_id: str
) -> tuple[str, Path]:
    """Resolve the result directory and reject paths outside the results root."""
    run_id = (
        run_id
        or f"{harness_id}/{task_id}/{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    )
    root = results_dir.resolve()
    location = (root / run_id).resolve()
    if not location.is_relative_to(root) or location == root:
        raise ValueError("Run ID must stay under the results directory")
    return run_id, location

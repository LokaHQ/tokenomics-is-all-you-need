"""Run the deterministic renderer with Claude Haiku 5.5."""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from time import monotonic

from botocore.config import Config
from strands import Agent
from strands.models import BedrockModel, CacheConfig, Model
from strands.sandbox.docker import DockerSandbox
from strands.tools.executors import SequentialToolExecutor
from strands.types.agent import Limits
from strands.types.exceptions import (
    ContextWindowOverflowException,
    MaxTokensReachedException,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from evaluation.agent_records import (  # noqa: E402
    BEDROCK_READ_TIMEOUT,
    RunLog,
    Task,
    load_task,
    parse_run_args,
    run_location,
    start_run,
    write_run_metrics,
)
from evaluation.telemetry import load_rate_card  # noqa: E402
from sandbox.sandbox import IMAGE, check_deliverables, workspace  # noqa: E402

local_tools = import_module("harnesses.harness-4.tools")

RESULT_ID = "harness-4-haiku"
CACHE_POLICY = "explicit_anthropic_prompt_cache_5m"
FIXED_MODEL = "us.anthropic.claude-haiku-5-5"
PROMPT = Path(__file__).with_name("system_prompt.md")
SKILLS = PROMPT.parent / "skills"


@dataclass(frozen=True)
class HarnessSettings:
    """Configure the prompt and tool surface for the Haiku runner."""

    result_id: str
    prompt: Path
    tool_names: tuple[str, ...]
    build_tools: Callable[[DockerSandbox, Task, RunLog], list]
    invoke: Callable | None = None
    reasoning_effort: str | None = None


SETTINGS = HarnessSettings(RESULT_ID, PROMPT, local_tools.TOOL_NAMES, local_tools.tools)


def prompt_cache_config() -> CacheConfig:
    """Cache tool definitions, the system prompt, and conversation prefixes for five minutes."""
    return CacheConfig(
        strategy="auto",
        ttl="5m",
        tools_ttl=True,
        system_prompt_ttl=True,
        messages_ttl=True,
    )


def run_task(
    task: Task,
    model: Model,
    *,
    model_id: str,
    run_dir: Path,
    run_id: str,
    max_turns: int,
    max_total_tokens: int | None,
    image: str = IMAGE,
    rate_card: dict | None = None,
    settings: HarnessSettings = SETTINGS,
) -> dict:
    """Run this harness in Docker and save its benchmark records."""
    extra_config = {}
    fields = model.get_config().get("additional_request_fields") or {}
    if "output_config" in fields:
        extra_config["reasoning_effort"] = fields["output_config"].get("effort")
    log = start_run(
        task,
        model,
        model_id=model_id,
        run_dir=run_dir,
        run_id=run_id,
        max_turns=max_turns,
        max_total_tokens=max_total_tokens,
        image=image,
        rate_card=rate_card,
        harness_name=settings.result_id,
        cache_policy=CACHE_POLICY,
        prompt_path=settings.prompt,
        skills_path=SKILLS,
        include_manuals=False,
        tool_names=settings.tool_names,
        extra_config=extra_config,
    )
    cache = model.get_config().get("cache_config")
    cache_permitted = cache is not None and cache.ttl == "5m"
    limits: Limits = {"turns": max_turns}
    if max_total_tokens is not None:
        limits["total_tokens"] = max_total_tokens
    start = monotonic()
    result = None
    agent = None
    export_errors = {}
    infrastructure_errors = {}
    failure = None
    failure_type = None
    model_limit = None
    sandbox_setup_seconds = 0.0
    export_seconds = 0.0
    try:
        setup_start = monotonic()
        with workspace(task.documents, SKILLS, image) as sandbox:
            sandbox_setup_seconds = monotonic() - setup_start
            agent = Agent(
                model=model,
                system_prompt=log.system_prompt,
                tools=settings.build_tools(sandbox, task, log),
                hooks=[log],
                tool_executor=SequentialToolExecutor(),
                callback_handler=None,
                context_manager=False,
                background_tasks=False,
            )
            try:
                if settings.invoke is None:
                    result = agent(task.instructions, limits=limits)
                else:
                    result = settings.invoke(agent, task, sandbox, log, limits)
            except (ContextWindowOverflowException, MaxTokensReachedException) as exc:
                model_limit = (
                    "context_overflow"
                    if isinstance(exc, ContextWindowOverflowException)
                    else "max_tokens"
                )
                failure_type = type(exc).__name__
                failure = str(exc)
            finally:
                export_start = monotonic()
                export_errors, infrastructure_errors = check_deliverables(
                    sandbox, task.deliverables, run_dir / "output"
                )
                export_seconds = monotonic() - export_start
    except (Exception, KeyboardInterrupt) as exc:
        failure_type = type(exc).__name__
        failure = str(exc)
        raise
    finally:
        metrics = write_run_metrics(
            log,
            agent,
            result,
            task_id=task.id,
            run_id=run_id,
            start=start,
            sandbox_setup_seconds=sandbox_setup_seconds,
            export_seconds=export_seconds,
            export_errors=export_errors,
            infrastructure_errors=infrastructure_errors,
            failure=failure,
            failure_type=failure_type,
            model_limit=model_limit,
            cache_permitted=cache_permitted,
        )
    return metrics


def main(settings: HarnessSettings = SETTINGS) -> int:
    """Run the command-line entry point with a Bedrock Converse model."""
    args = parse_run_args(settings.prompt.parent.name, fixed_model=FIXED_MODEL)
    try:
        task = load_task(ROOT / "tasks", args.task)
        rate_card = load_rate_card(args.pricing_file)
        request_fields = None
        if settings.reasoning_effort:
            request_fields = {
                "thinking": {"type": "adaptive"},
                "output_config": {"effort": settings.reasoning_effort},
            }
        model = BedrockModel(
            model_id=args.model,
            region_name=args.region,
            boto_client_config=Config(read_timeout=BEDROCK_READ_TIMEOUT),
            max_tokens=args.max_output_tokens,
            temperature=args.temperature,
            cache_config=prompt_cache_config(),
            additional_request_fields=request_fields,
        )
        if model.model_info.capabilities.prompt_caching != "cache_points":
            raise ValueError(
                "This harness requires a Bedrock model with explicit prompt-cache checkpoint support"
            )
        run_id, run_dir = run_location(
            args.results_dir, args.run_id, settings.result_id, task.id
        )
        print(f"Run directory: {run_dir}", flush=True)
        metrics = run_task(
            task,
            model,
            model_id=args.model,
            run_dir=run_dir,
            run_id=run_id,
            max_turns=args.max_turns,
            max_total_tokens=args.max_total_tokens,
            image=args.sandbox_image,
            rate_card=rate_card,
            settings=settings,
        )
    except Exception as exc:
        print(f"Harness run failed: {exc}", file=sys.stderr)
        return 1
    print(f"Run ID: {run_id}\nFinish reason: {metrics['finish_reason']}")
    for name, error in (
        metrics["deliverable_errors"] | metrics["export_infrastructure_errors"]
    ).items():
        print(f"{name}: {error}", file=sys.stderr)
    return 0 if metrics["finished_cleanly"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

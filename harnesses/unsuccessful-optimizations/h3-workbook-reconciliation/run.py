"""Run the renderer with a deterministic XLSX reconciliation tool."""

import sys
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from time import monotonic

from botocore.config import Config
from strands import Agent
from strands.models import BedrockModel, CacheConfig, Model
from strands.tools.executors import SequentialToolExecutor
from strands.types.agent import Limits
from strands.types.exceptions import (
    ContextWindowOverflowException,
    MaxTokensReachedException,
)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from evaluation.agent_records import (  # noqa: E402
    BEDROCK_READ_TIMEOUT,
    Task,
    load_task,
    parse_run_args,
    run_location,
    start_run,
    write_run_metrics,
)
from evaluation.telemetry import load_rate_card  # noqa: E402
from sandbox.sandbox import IMAGE, check_deliverables, workspace  # noqa: E402

local_tools = import_module(
    "harnesses.unsuccessful-optimizations.h3-workbook-reconciliation.tools"
)

RESULT_ID = "harness-4-reconciliation"
CACHE_POLICY = "explicit_anthropic_prompt_cache_5m"
EXPERIMENT = {
    "base": "harness-4",
    "parent": "harness-4",
    "arm": "reconciliation",
    "issue": [14],
}
PROMPT = Path(__file__).with_name("system_prompt.md")
SKILLS = PROMPT.parent / "skills"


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
) -> dict:
    """Run this harness in Docker and save its benchmark records."""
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
        harness_name=RESULT_ID,
        cache_policy=CACHE_POLICY,
        prompt_path=PROMPT,
        skills_path=SKILLS,
        include_manuals=False,
        tool_names=local_tools.TOOL_NAMES,
        extra_config={
            "experiment": EXPERIMENT,
            "tool_sha256": {
                path.name: sha256(path.read_bytes()).hexdigest()
                for path in sorted(PROMPT.parent.glob("*.py"))
                if path.name != "run.py"
            },
        },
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
                tools=local_tools.tools(sandbox, task, log),
                hooks=[log],
                tool_executor=SequentialToolExecutor(),
                callback_handler=None,
                context_manager=False,
                background_tasks=False,
            )
            try:
                result = agent(task.instructions, limits=limits)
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


def main() -> int:
    """Run the command-line entry point with a Bedrock Converse model."""
    args = parse_run_args(PROMPT.parent.name)
    try:
        task = load_task(ROOT / "tasks", args.task)
        rate_card = load_rate_card(args.pricing_file)
        model = BedrockModel(
            model_id=args.model,
            region_name=args.region,
            boto_client_config=Config(read_timeout=BEDROCK_READ_TIMEOUT),
            max_tokens=args.max_output_tokens,
            temperature=args.temperature,
            cache_config=prompt_cache_config(),
        )
        if model.model_info.capabilities.prompt_caching != "cache_points":
            raise ValueError(
                "This harness requires a Bedrock model with explicit prompt-cache checkpoint support"
            )
        run_id, run_dir = run_location(
            args.results_dir, args.run_id, RESULT_ID, task.id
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

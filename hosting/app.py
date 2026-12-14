"""HTTP entry point for an isolated, single-call H5 draft."""

import logging
import os
import subprocess
from base64 import b64encode
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from botocore.config import Config
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from strands import Agent
from strands.models import BedrockModel, Model

h5 = import_module("harnesses.harness-5.run")
validate = import_module("harnesses.harness-4.skills.docx.scripts.validate").validate
MAX_BYTES = 2 * 1024 * 1024
# The linker compares pairs of lines containing figures.
MAX_FIGURE_LINES = 2500
FIGURE = import_module("harnesses.harness-5.evidence").FIGURE


class Source(BaseModel):
    """A display name and text already extracted outside Runtime."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00-\x1f]+$")
    text: str = Field(min_length=1, max_length=MAX_BYTES)

    @field_validator("text", "name")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Empty source")
        return value


class Assignment(BaseModel):
    """The complete generation input. No model overrides or grading fields."""

    model_config = ConfigDict(extra="forbid")
    instructions: str = Field(min_length=1, max_length=64000, pattern=r"\S")
    sources: list[Source] = Field(min_length=1, max_length=64)

    @field_validator("sources")
    @classmethod
    def check_sources(cls, sources: list[Source]) -> list[Source]:
        if len({s.name for s in sources}) != len(sources):
            raise ValueError("Duplicate source")
        count = sum(
            1 for s in sources for line in s.text.splitlines() if FIGURE.search(line)
        )
        if count > MAX_FIGURE_LINES:
            raise ValueError("Too many numeric passages")
        return sources


def bedrock_model() -> BedrockModel:
    """Use H5's Haiku profile, cache policy and reasoning settings."""
    return BedrockModel(
        model_id=h5.FIXED_MODEL,
        region_name=os.environ.get("H5_REGION") or os.environ["AWS_REGION"],
        boto_client_config=Config(read_timeout=600, retries={"total_max_attempts": 1}),
        max_tokens=128000,
        cache_config=h5.haiku.prompt_cache_config(),
        additional_request_fields={
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": h5.SETTINGS.reasoning_effort},
        },
    )


def render(markdown: str) -> bytes:
    """Convert model text with a fixed command and validate before returning bytes."""
    with TemporaryDirectory() as folder:
        target = Path(folder) / "draft.docx"
        subprocess.run(
            [
                "pandoc",
                "--sandbox",
                "--from=markdown-raw_html-raw_tex-raw_attribute",
                "--to=docx",
                "--output=draft.docx",
            ],
            cwd=folder,
            input=markdown.encode(),
            env={"PATH": os.environ["PATH"], "HOME": folder},
            check=True,
            timeout=60,
            capture_output=True,
        )
        if not 0 < target.stat().st_size <= MAX_BYTES or validate(target):
            raise ValueError("Invalid or oversized document")
        return target.read_bytes()


def generate(assignment: Assignment, model: Model) -> dict:
    """Give a fresh Strands agent one turn with no shell, tools or session history."""
    sources = sorted(assignment.sources, key=lambda s: s.name.lower().endswith(".xlsx"))
    blocks = h5.linked_sources([(s.name, s.text) for s in sources])
    agent = Agent(
        model=model,
        system_prompt=h5.PROMPT.read_text(encoding="utf-8"),
        tools=[],
        callback_handler=None,
        context_manager=False,
        background_tasks=False,
    )
    result, markdown = h5.generate(agent, assignment.instructions, blocks, {"turns": 1})
    if markdown is None:
        raise RuntimeError("Incomplete draft")
    return {
        "docx_base64": b64encode(render(markdown)).decode("ascii"),
        "usage": dict(result.metrics.accumulated_usage),
    }


def create_app(model_factory=bedrock_model) -> Starlette:
    """Keep health checks responsive while a session processes one assignment."""
    busy = Lock()

    async def ping(_: Request) -> JSONResponse:
        return JSONResponse({"status": "HealthyBusy" if busy.locked() else "Healthy"})

    async def invoke(request: Request) -> JSONResponse:
        if (
            request.headers.get("content-type", "").split(";")[0].strip()
            != "application/json"
        ):
            return JSONResponse({"error": "expected application/json"}, status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BYTES:
                return JSONResponse({"error": "payload too large"}, status_code=413)
            body.extend(chunk)
        try:
            assignment = Assignment.model_validate_json(body)
        except ValidationError:
            return JSONResponse({"error": "invalid H5 assignment"}, status_code=400)
        if not busy.acquire(blocking=False):
            return JSONResponse({"error": "session busy"}, status_code=409)
        try:
            response = await run_in_threadpool(
                lambda: generate(assignment, model_factory())
            )
            return JSONResponse(response)
        except Exception as exc:
            # Keep model messages, source contents and provider error bodies out of logs.
            logging.getLogger(__name__).error("H5 failed (%s)", type(exc).__name__)
            return JSONResponse({"error": "draft generation failed"}, status_code=502)
        finally:
            busy.release()

    return Starlette(
        routes=[Route("/ping", ping), Route("/invocations", invoke, methods=["POST"])]
    )


app = create_app()

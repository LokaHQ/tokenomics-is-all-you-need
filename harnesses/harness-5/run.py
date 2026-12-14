"""Draft one Markdown document directly from the complete task sources."""

import asyncio
import shlex
import sys
from functools import partial
from importlib import import_module
from pathlib import Path
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from sandbox.sandbox import DOCUMENTS, parse_document  # noqa: E402

haiku = import_module("harnesses.harness-4.run")
linked_sources = import_module("harnesses.harness-5.evidence").linked_sources
RESULT_ID = "harness-5-linked-draft"
FIXED_MODEL = haiku.FIXED_MODEL
PROMPT = Path(__file__).with_name("system_prompt.md")
SHEET_READER = PROMPT.with_name("spreadsheet.py")


async def extract_sources(task, sandbox, log=None):
    """Prepare complete source text in stable order inside the isolated workspace."""
    if any(Path(name).suffix.lower() == ".xlsx" for name in task.sources):
        await sandbox.write_file(
            "/workspace/extract_sheet.py", SHEET_READER.read_bytes()
        )
    sources = []
    # Read primary prose before the tracking sheets used to cross-check it.
    for name in sorted(task.sources, key=lambda n: Path(n).suffix.lower() == ".xlsx"):
        path = f"{DOCUMENTS}/{name}"
        suffix = Path(name).suffix.lower()
        if suffix == ".xlsx":
            result = await sandbox.execute(
                f"python /workspace/extract_sheet.py {shlex.quote(path)}"
            )
        elif suffix[1:] in haiku.local_tools.PARSER_FORMATS:
            result = await parse_document(sandbox, suffix[1:], path)
        elif suffix in {".eml", ".txt", ".csv", ".tsv", ".md"}:
            result = await sandbox.execute(f"cat -- {shlex.quote(path)}")
        else:
            raise ValueError(f"Unsupported source format: {name}")
        if result.exit_code or not result.stdout.strip():
            raise RuntimeError(
                f"Could not extract {name}: {result.stderr.strip() or 'empty source'}"
            )
        sources.append((name, result.stdout))
        if log is not None:
            log.read.add(name)
    return sources


async def source_blocks(task, sandbox, log):
    """Link extracted passages before the single drafting call."""
    return linked_sources(await extract_sources(task, sandbox, log))


def generate(agent, instructions, blocks, limits):
    """Run one H5 turn and reject empty completed drafts before rendering."""
    result = agent([{"text": instructions}, *blocks], limits=limits)
    markdown = str(result).strip() if result.stop_reason == "end_turn" else None
    if markdown == "":
        raise ValueError("Model returned an empty draft")
    return result, markdown


def draft(agent, task, sandbox, log, limits):
    """Supply the assignment and all sources, then render a completed text response."""
    if len(task.deliverables) != 1 or not task.deliverables[0].lower().endswith(
        ".docx"
    ):
        raise ValueError("Direct drafting requires one Word deliverable")
    start = monotonic()
    blocks = asyncio.run(source_blocks(task, sandbox, log))
    log.document_parse_seconds += monotonic() - start
    result, markdown = generate(agent, task.instructions, blocks, limits)
    if markdown is not None:
        path = "/workspace/draft.md"
        asyncio.run(sandbox.write_file(path, markdown.encode()))
        asyncio.run(
            haiku.local_tools.render_markdown(sandbox, task, path, task.deliverables[0])
        )
    return result


SETTINGS = haiku.HarnessSettings(
    result_id=RESULT_ID,
    prompt=PROMPT,
    tool_names=(),
    build_tools=lambda *_: [],
    invoke=draft,
    reasoning_effort="low",
)
run_task = partial(haiku.run_task, settings=SETTINGS)


if __name__ == "__main__":
    raise SystemExit(haiku.main(SETTINGS))

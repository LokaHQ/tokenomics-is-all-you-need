"""Tools for h3-reader-subagent."""

import asyncio
import shlex
from pathlib import Path, PurePosixPath
from time import monotonic

from strands import Agent, tool
from strands.models import Model
from strands.multiagent.spec import Fixed, Preset
from strands.tools.executors import SequentialToolExecutor
from strands.vended_tools.edit import make_edit
from strands.vended_tools.read import make_read
from strands.vended_tools.subagent import make_subagent
from strands.vended_tools.write import make_write

from evaluation.agent_records import RunLog
from sandbox.sandbox import (
    DOCUMENTS,
    OUTPUT,
    WORKSPACE,
    check_deliverables,
    parse_document,
)

TOOL_NAMES = ("write", "edit", "glob", "finish", "render_docx", "read_sources")


PARSER_FORMATS = frozenset({"docx", "pdf", "pptx", "xlsx"})


class DocumentCache:
    """Preserve the baseline's extraction, line wrapping, and source-only caching."""

    def __init__(self, sandbox, log):
        self.sandbox = sandbox
        self.log = log
        self.sources: dict[str, list[str]] = {}

    def is_source(self, path: str) -> bool:
        document = PurePosixPath(path)
        return (
            document.is_relative_to(DOCUMENTS)
            and path.removeprefix(f"{DOCUMENTS}/") in self.log.sources
        )

    async def lines(self, path: str) -> list[str]:
        document = PurePosixPath(path)
        if not document.is_relative_to(WORKSPACE) or ".." in document.parts:
            raise ValueError(
                "Use an absolute path under /workspace without parent segments"
            )
        path = document.as_posix()
        extension = document.suffix.lower().lstrip(".")
        if extension not in PARSER_FORMATS:
            raise ValueError("Use read for plain text and .eml files")
        lines = self.sources.get(path)
        self.log.pending_document_cache = lines is not None
        if lines is None:
            self.log.document_cache_misses += 1
            if path in self.log.parsed_paths:
                self.log.repeated_parses += 1
            self.log.parsed_paths.add(path)
            start = monotonic()
            try:
                result = await parse_document(self.sandbox, extension, path)
            finally:
                self.log.document_parse_seconds += monotonic() - start
            if result.exit_code != 0:
                raise RuntimeError(f"Could not parse {path}: {result.stderr.strip()}")
            lines = [
                line[start : start + 1000]
                for line in result.stdout.splitlines()
                for start in range(0, max(1, len(line)), 1000)
            ]
            if self.is_source(path):
                self.sources[path] = lines
        else:
            self.log.document_cache_hits += 1
        return lines


SCRIPTS = "/workspace/skills/docx/scripts"


async def render_markdown(sandbox, task, markdown_path: str, filename: str) -> str:
    """Convert one Markdown file to a validated Word deliverable in the sandbox."""
    source = PurePosixPath(markdown_path)
    if (
        not source.is_relative_to(WORKSPACE)
        or source.is_relative_to(DOCUMENTS)
        or ".." in source.parts
        or source.suffix.lower() != ".md"
    ):
        raise ValueError(
            "Use an absolute .md path under /workspace, outside the source folder"
        )
    if filename not in task.deliverables:
        raise ValueError(f"Expected one of the deliverables: {list(task.deliverables)}")
    if not filename.lower().endswith(".docx"):
        raise ValueError("render_docx only creates .docx deliverables")
    target = shlex.quote(f"{OUTPUT}/{filename}")
    result = await sandbox.execute(
        f"python {SCRIPTS}/generate_from_md.py {shlex.quote(source.as_posix())} "
        f"{target} && python {SCRIPTS}/validate.py {target}",
        timeout=60,
    )
    if result.exit_code != 0:
        raise RuntimeError(
            (result.stderr or result.stdout).strip() or "Rendering failed"
        )
    return f"Rendered and validated {OUTPUT}/{filename}."


def render_docx_tool(sandbox, task) -> object:
    """Bind the Markdown-to-Word renderer to one sandbox and task."""

    @tool
    async def render_docx(markdown_path: str, filename: str) -> str:
        """Convert a Markdown file to a validated Word deliverable in the output folder.

        Args:
            markdown_path: Absolute path to a Markdown file under /workspace.
            filename: Exact deliverable filename, such as `memo.docx`.
        """
        return await render_markdown(sandbox, task, markdown_path, filename)

    return render_docx


READER_TOOL_NAMES = ("read", "read_document", "glob", "grep")
READER_PROMPT = Path(__file__).with_name("reader_prompt.md")


def reader_tools(sandbox, task, log) -> list:
    """Bind this harness's tools to the task and sandbox."""
    document_cache = DocumentCache(sandbox, log)

    @tool
    async def read_document(path: str, offset: int = 1, limit: int = 120) -> str:
        """Extract numbered text from a benchmark DOCX, XLSX, PDF, or PPTX file.

        Args:
            path: Absolute path to a source, scratch, or output file under /workspace.
            offset: First line to return, starting at 1.
            limit: Number of lines to return, from 1 to 200.
        """
        if offset < 1 or not 1 <= limit <= 200:
            raise ValueError(
                "Offset must be positive and limit must be between 1 and 200"
            )
        lines = await document_cache.lines(path)
        path = PurePosixPath(path).as_posix()
        if not lines:
            raise ValueError(f"Parser returned no text for {path}")
        end = min(len(lines), offset + limit - 1)
        if end < offset:
            raise ValueError(f"Offset is past the end of {path} ({len(lines)} lines).")
        excerpt = "\n".join(
            f"{index}: {lines[index - 1]}" for index in range(offset, end + 1)
        )
        return f"Lines {offset}-{end} of {len(lines)} in {path}\n{excerpt}"

    @tool
    def glob(pattern: str = "**/*") -> list[str]:
        """List source documents matching a glob pattern relative to the source folder.

        Args:
            pattern: Glob such as `**/*.docx` or `*.eml`.
        """
        matches = {
            path.relative_to(task.documents).as_posix()
            for path in task.documents.glob(pattern)
        }
        return [f"{DOCUMENTS}/{source}" for source in task.sources if source in matches]

    @tool
    async def grep(pattern: str, file_glob: str = "*") -> str:
        """Search text and email sources with a regular expression.

        Args:
            pattern: Regular expression to search for.
            file_glob: Optional filename glob such as `*.eml`.
        """
        result = await sandbox.execute(
            f"rg --color=never --with-filename --line-number --max-count=20 "
            f"--max-columns=500 --glob {shlex.quote(file_glob)} "
            f"-- {shlex.quote(pattern)} {DOCUMENTS}",
            timeout=15,
        )
        if result.exit_code not in {0, 1}:
            raise ValueError(result.stderr.strip())
        return (
            result.stdout[:24_000]
            or "No matches. Use read_document for Office or PDF sources."
        )

    return [
        make_read(
            sandbox=sandbox,
            media=False,
            max_bytes=48_000,
            description="Read UTF-8 text and .eml files by absolute path. Use read_document for Office and PDF source files.",
        ),
        read_document,
        glob,
        grep,
    ]


def writer_tools(sandbox, task, log) -> list:
    """Bind this harness's tools to the task and sandbox."""

    @tool
    def glob(pattern: str = "**/*") -> list[str]:
        """List source documents matching a glob pattern relative to the source folder.

        Args:
            pattern: Glob such as `**/*.docx` or `*.eml`.
        """
        matches = {
            path.relative_to(task.documents).as_posix()
            for path in task.documents.glob(pattern)
        }
        return [f"{DOCUMENTS}/{source}" for source in task.sources if source in matches]

    @tool
    async def finish(summary: str) -> str:
        """Finish the benchmark run after writing every requested deliverable.

        Args:
            summary: Briefly describe the deliverables produced.
        """
        if not summary.strip():
            raise ValueError("Give a short summary of the work completed")
        invalid, infrastructure = await asyncio.to_thread(
            check_deliverables, sandbox, task.deliverables
        )
        if infrastructure:
            raise RuntimeError(f"Could not validate deliverables: {infrastructure}")
        if invalid:
            raise ValueError(f"Fix the deliverables under {OUTPUT}: {invalid}")
        log.finish_summary = summary
        return summary

    return [
        make_write(sandbox=sandbox),
        make_edit(sandbox=sandbox),
        glob,
        finish,
        render_docx_tool(sandbox, task),
    ]


DESCRIPTION = (
    "Ask a reader agent with its own context a question about the source files. "
    "Name what to find or extract and from which files. The reader returns the "
    "relevant clauses verbatim with their file and line, sheet or cell, or an "
    "outline when asked about a whole document, and says when something is not "
    "in the sources. It does not return full document text."
)


class ReaderLog(RunLog):
    """Count reader tool calls in the run's metrics apart from the main agent's."""

    run_calls = None

    def tool_called(self, event) -> None:
        super().tool_called(event)
        self.run_calls[f"read_sources.{event.tool_use['name']}"] += 1


def reader_tool(sandbox, task, log, model: Model, model_id: str):
    """Build the read_sources subagent, recording its calls in the run's metrics."""
    reader_log = ReaderLog(
        log.path.with_name("reader_transcript.jsonl"),
        task.sources,
        model_id,
        log.rate_card,
        READER_PROMPT.read_text(encoding="utf-8"),
        "",
    )
    # Share the run's ledgers so reader calls are priced and source reads counted.
    reader_log.model_calls = log.model_calls
    reader_log.read = log.read
    reader_log.run_calls = log.calls
    reader_log.path.touch()
    tools = reader_tools(sandbox, task, reader_log)

    def build(_spec) -> Agent:
        # A fresh child per call: no parent history, fixed prompt, read-only tools.
        return Agent(
            model=model,
            system_prompt=reader_log.system_prompt,
            tools=tools,
            hooks=[reader_log],
            tool_executor=SequentialToolExecutor(),
            callback_handler=None,
            context_manager=False,
            background_tasks=False,
        )

    return make_subagent(
        builder=build,
        presets={"reader": Preset(instructions=reader_log.system_prompt)},
        instructions=Fixed(reader_log.system_prompt),
        tools=Fixed(READER_TOOL_NAMES),
        model=Fixed(model_id),
        context=Fixed("none"),
        max_depth=1,
        name="read_sources",
        description=DESCRIPTION,
    )


def tools(sandbox, task, log, reader: Model, reader_model_id: str) -> list:
    """Bind the writer tools and the read-only Haiku subagent."""
    return [
        *writer_tools(sandbox, task, log),
        reader_tool(sandbox, task, log, reader, reader_model_id),
    ]

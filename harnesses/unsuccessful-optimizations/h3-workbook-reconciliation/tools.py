"""Tools for h3-workbook-reconciliation."""

import asyncio
import json
import shlex
from pathlib import Path, PurePosixPath
from time import monotonic

from strands import tool
from strands.vended_tools.edit import make_edit
from strands.vended_tools.read import make_read
from strands.vended_tools.write import make_write

from sandbox.sandbox import (
    DOCUMENTS,
    OUTPUT,
    WORKSPACE,
    check_deliverables,
    parse_document,
)

TOOL_NAMES = (
    "read",
    "write",
    "edit",
    "read_document",
    "glob",
    "grep",
    "finish",
    "render_docx",
    "reconcile_workbook",
)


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


HERE = Path(__file__).resolve().parent


def reconciliation_tool(sandbox, task, log):
    script = (HERE / "reconciliation.py").read_text(encoding="utf-8")

    @tool
    async def reconcile_workbook(
        path: str,
        operation: str,
        options: dict,
        other_path: str = "",
        limit: int = 30,
        offset: int = 0,
    ) -> str:
        """Compare XLSX source tables or cross-check detail aggregates against a Summary.

        Use this for keyed row joins, arithmetic and date/amount normalization in
        one sandbox call, instead of manually counting rows. Inspect source sheets
        with read_document first. No workbook is modified; formulas use
        cached results and missing results are reported, never recalculated.
        Returns compact findings with file, sheet and cell references; paginate
        with next_offset. Missing and duplicate keys are explicit. Interpret
        discrepancies yourself; the tool does not decide which source is correct.

        For compare_rows, options has left and right table objects, each containing
        sheet, keys (column names), values (aligned column names), optional
        header_row/start_row/end_row, filters (column: exact value), and formats
        (column: normalization). Lists align positionally between left and right.
        Example: {"left":{"sheet":"Before","keys":["ID"],"values":["Amount"],
        "formats":{"Amount":"amount"}},"right":{"sheet":"After","keys":["ID"],
        "values":["Balance"],"formats":{"Balance":"amount"}}}.

        For compare_aggregates, options has detail (sheet and optional row bounds)
        and checks: [{label, operation: count or sum, filters: {column: value},
        column: name for sum, summary_sheet, summary_cell, format}]. Each check
        compares selected detail rows against one source Summary cell. Counts use
        format number; monetary sums can use amount. No task-specific rules exist.

        Formats: exact, text, number, amount (1,234.50), amount_comma (1.234,50),
        percent (12% becomes 0.12), date (ISO/native Excel date) or date:%m/%d/%Y.
        Blank is distinct from zero. Declare ambiguous date/number formats.

        Args:
            path: Absolute XLSX task-source path under /workspace/documents.
            operation: compare_rows or compare_aggregates.
            options: Tables or detail/checks specification described above.
            other_path: Optional second XLSX source; defaults to the same workbook.
            limit: Findings per page, from one to 100.
            offset: Findings to skip; use the returned next_offset.
        """
        for candidate in (path, other_path or path):
            pure = PurePosixPath(candidate)
            if (
                ".." in pure.parts
                or not pure.is_relative_to(DOCUMENTS)
                or candidate.removeprefix(f"{DOCUMENTS}/") not in task.sources
            ):
                raise ValueError(
                    "Reconcile only declared read-only task source workbooks"
                )
        request = {
            "path": path,
            "other_path": other_path,
            "operation": operation,
            "options": options,
            "limit": limit,
            "offset": offset,
        }
        payload = json.dumps(request, ensure_ascii=False)
        if len(payload) > 24000:
            raise ValueError("Reconciliation specification exceeds 24,000 characters")
        result = await sandbox.execute(
            f"python -c {shlex.quote(script)} {shlex.quote(payload)}", timeout=60
        )
        if result.exit_code:
            raise ValueError(
                (result.stderr or result.stdout).strip()[-2000:]
                or "Reconciliation failed"
            )
        output = json.loads(result.stdout)
        log.read.update(
            p.removeprefix(f"{DOCUMENTS}/") for p in (path, other_path or path)
        )
        log.pending_tool_metadata = {
            "operation": operation,
            "findings": output["total_findings"],
            "returned": len(output["differences"]),
            "truncated": output["truncated"],
        }
        return result.stdout

    return reconcile_workbook


def tools(sandbox, task, log) -> list:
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
        make_read(
            sandbox=sandbox,
            media=False,
            max_bytes=48_000,
            description="Read UTF-8 text and .eml files by absolute path. Use read_document for Office and PDF source files.",
        ),
        make_write(sandbox=sandbox),
        make_edit(sandbox=sandbox),
        read_document,
        glob,
        grep,
        finish,
        render_docx_tool(sandbox, task),
        reconciliation_tool(sandbox, task, log),
    ]

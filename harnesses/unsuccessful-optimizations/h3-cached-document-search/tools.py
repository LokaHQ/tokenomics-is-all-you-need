"""Tools for h3-cached-document-search."""

import asyncio
import json
import shlex
from pathlib import PurePosixPath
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
    "search_documents",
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


def _line_bytes(line):
    """Include JSON escaping when budgeting a verbatim extracted line."""
    return len(json.dumps(line, ensure_ascii=False).encode("utf-8")) + 20


def search_tool(cache, log):
    @tool
    async def search_documents(
        paths: list[str],
        queries: list[str],
        context_lines: int = 2,
        max_passages_per_document: int = 3,
        offset: int = 0,
    ) -> str:
        """Find clauses or terms in source DOCX/PDF/PPTX/XLSX documents in one call.

        Search both documents of a comparison together, using short literal terms
        or section numbers. Matching is case-insensitive; queries are alternatives,
        not regular expressions. Returns verbatim parsed-text passages with file
        and line references, per-file hit totals and pagination. Line numbers refer
        to read_document's extracted text, not visual Word lines. Extraction shares
        the reader's task-local cache and happens on demand. Use read_document for
        definitions, exceptions, cross-references and misses; a failed literal
        search does not prove the concept is absent. No semantic paraphrasing.
        Plain text and email sources remain accessible through read.

        Args:
            paths: One to six absolute source paths under /workspace/documents.
            queries: One to eight literal terms, each at most 200 characters.
            context_lines: Surrounding lines, from zero to four.
            max_passages_per_document: One to five excerpts per document.
            offset: Number of matching passages to skip in each document.
        """
        if not 1 <= len(paths) <= 6 or len(set(paths)) != len(paths):
            raise ValueError("Choose one to six distinct source paths")
        if not 1 <= len(queries) <= 8 or any(
            not isinstance(q, str) or not q.strip() or len(q) > 200 for q in queries
        ):
            raise ValueError(
                "Choose one to eight nonempty literal queries, at most 200 characters each"
            )
        if (
            not 0 <= context_lines <= 4
            or not 1 <= max_passages_per_document <= 5
            or offset < 0
        ):
            raise ValueError("Invalid context, passage limit or offset")
        for path in paths:
            if ".." in PurePosixPath(path).parts or not cache.is_source(path):
                raise ValueError("Search only the declared read-only task sources")
        documents = []
        total_returned = 0
        for path in paths:
            remaining = 16000 // len(paths)
            lines = await cache.lines(path)
            hit = cache.log.pending_document_cache
            windows = []
            for index, line in enumerate(lines):
                if any(query.casefold() in line.casefold() for query in queries):
                    start, end = (
                        max(0, index - context_lines),
                        min(len(lines), index + context_lines + 1),
                    )
                    if (
                        windows
                        and start <= windows[-1][1]
                        and max(end, windows[-1][1]) - windows[-1][0] <= 9
                    ):
                        windows[-1] = (
                            windows[-1][0],
                            max(end, windows[-1][1]),
                            windows[-1][2],
                        )
                    else:
                        windows.append((start, end, index))
            passages = []
            for original_start, end, anchor in windows[
                offset : offset + max_passages_per_document
            ]:
                start = original_start
                while (
                    start < anchor
                    and sum(_line_bytes(line) for line in lines[start : anchor + 1])
                    > remaining
                ):
                    start += 1
                if _line_bytes(lines[anchor]) > remaining:
                    if not passages:
                        raise ValueError(
                            "A matching line exceeds this document's response budget; search fewer paths"
                        )
                    break
                # Large merged windows must not defeat the per-call bound. Return
                # a faithful prefix, explicitly mark it, and retain reader access.
                end = min(end, start + 9)
                text_lines = []
                for number in range(start, end):
                    if remaining < _line_bytes(lines[number]):
                        break
                    text_lines.append(lines[number])
                    remaining -= _line_bytes(lines[number])
                if not text_lines:
                    break
                actual_end = start + len(text_lines)
                passages.append(
                    {
                        "start_line": start + 1,
                        "end_line": actual_end,
                        "text": "\n".join(text_lines),
                        "window_truncated": start > original_start or actual_end < end,
                    }
                )
            total_returned += len(passages)
            if passages:
                log.read.add(path.removeprefix(f"{DOCUMENTS}/"))
            documents.append(
                {
                    "path": path,
                    "parse_cache_hit": hit,
                    "total_passages": len(windows),
                    "passages": passages,
                    "next_offset": offset + len(passages)
                    if offset + len(passages) < len(windows)
                    else None,
                }
            )
        log.pending_tool_metadata = {
            "documents": len(documents),
            "queries": len(queries),
            "passages_returned": total_returned,
            "parse_cache_hits": sum(d["parse_cache_hit"] for d in documents),
        }
        return json.dumps(
            {"line_reference": "read_document parsed text", "documents": documents},
            ensure_ascii=False,
        )

    return search_documents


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
        search_tool(document_cache, log),
    ]

"""Offline reconciliation, cache-sharing, source-reference and isolation checks."""

import json
from datetime import date
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from evaluation.agent_records import RunLog

SEARCH = import_module(
    "harnesses.unsuccessful-optimizations.h3-cached-document-search.tools"
)
RECONCILIATION = import_module(
    "harnesses.unsuccessful-optimizations.h3-workbook-reconciliation.tools"
)
RENDERED = import_module("harnesses.harness-3.tools")
reconciliation_script = import_module(
    "harnesses.unsuccessful-optimizations.h3-workbook-reconciliation.reconciliation"
)
normalize = reconciliation_script.normalize
reconcile = reconciliation_script.reconcile
DocumentCache = SEARCH.DocumentCache
search_tool = SEARCH.search_tool
reconciliation_tool = RECONCILIATION.reconciliation_tool


def book(tmp_path, sheets):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    path = tmp_path / "source.xlsx"
    workbook.save(path)
    workbook.close()
    return path


@pytest.mark.parametrize(
    ("raw", "kind", "expected"),
    [
        ("$1,234.50", "amount", Decimal("1234.50")),
        ("(£1,234.50)", "amount", Decimal("-1234.50")),
        ("€1.234,50", "amount_comma", Decimal("1234.50")),
        ("12%", "percent", Decimal("0.12")),
        (None, "number", None),
        ("", "number", None),
        (0, "amount", Decimal(0)),
        (date(2025, 4, 3), "date", "2025-04-03"),
        ("03/04/2025", "date:%d/%m/%Y", "2025-04-03"),
    ],
)
def test_normalization(raw, kind, expected):
    assert normalize(raw, kind) == expected


@pytest.mark.parametrize(
    ("raw", "kind"),
    [("1,23", "amount"), ("03/04/2025", "date"), ("NaN", "number"), (True, "amount")],
)
def test_normalization_does_not_guess(raw, kind):
    with pytest.raises(ValueError):
        normalize(raw, kind)


def row_options():
    return {
        side: {
            "sheet": sheet,
            "keys": ["ID"],
            "values": ["Amount"],
            "formats": {"Amount": "amount"},
        }
        for side, sheet in [("left", "Before"), ("right", "After")]
    }


def test_row_join_duplicates_missing_keys_blanks_and_references(tmp_path):
    path = book(
        tmp_path,
        {
            "Before": [
                ["ID", "Amount"],
                ["A", "$1,000.00"],
                ["B", 10],
                ["D", 1],
                ["D", 2],
                [None, 5],
                ["Z", None],
            ],
            "After": [["ID", "Amount"], ["A", 1000], ["B", 20], ["C", 4], ["Z", 0]],
        },
    )
    original = path.read_bytes()
    result = reconcile(
        {"path": str(path), "operation": "compare_rows", "options": row_options()}
    )
    assert result["findings_by_kind"] == {
        "missing_key": 1,
        "duplicate_key": 1,
        "value_difference": 2,
        "unmatched_key": 1,
    }
    differences = [d for d in result["differences"] if d["kind"] == "value_difference"]
    assert (
        differences[0]["left"]["cell"] == "B3"
        and differences[0]["right"]["sheet"] == "After"
    )
    assert path.read_bytes() == original


def test_missing_formula_result_is_flagged(tmp_path):
    path = book(
        tmp_path,
        {
            "Before": [["ID", "Amount"], ["A", "=1+1"]],
            "After": [["ID", "Amount"], ["A", None]],
        },
    )
    result = reconcile(
        {"path": str(path), "operation": "compare_rows", "options": row_options()}
    )
    assert result["findings_by_kind"] == {"normalization_error": 1}
    assert "cached result" in result["differences"][0]["message"]


def test_aggregate_cross_checks_do_not_choose_an_authoritative_source(tmp_path):
    path = book(
        tmp_path,
        {
            "Detail": [
                ["ID", "Status", "Amount"],
                ["A", "Active", "0.10"],
                ["B", "Active", "0.20"],
                ["C", "Pending", 5],
            ],
            "Summary": [
                ["Metric", "Claim"],
                ["Active count", 5],
                ["Active amount", 0.3],
            ],
        },
    )
    checks = [
        {
            "label": "Active count",
            "operation": "count",
            "filters": {"Status": "Active"},
            "summary_sheet": "Summary",
            "summary_cell": "B2",
        },
        {
            "label": "Active amount",
            "operation": "sum",
            "column": "Amount",
            "filters": {"Status": "Active"},
            "summary_sheet": "Summary",
            "summary_cell": "B3",
        },
    ]
    result = reconcile(
        {
            "path": str(path),
            "operation": "compare_aggregates",
            "options": {"detail": {"sheet": "Detail"}, "checks": checks},
        }
    )
    assert result["findings_by_kind"] == {
        "aggregate_difference": 1,
        "aggregate_match": 1,
    }
    assert result["differences"][0]["computed"] == "2"
    assert result["differences"][0]["summary"]["value"] == "5"
    assert result["differences"][1]["computed"] == "0.30"
    assert result["differences"][0]["detail"]["example_cells"][0]["cell"] == "A2"


def test_pagination_and_empty_table(tmp_path):
    path = book(
        tmp_path,
        {
            "Before": [["ID", "Amount"]],
            "After": [["ID", "Amount"], *[[str(i), i] for i in range(5)]],
        },
    )
    request = {
        "path": str(path),
        "operation": "compare_rows",
        "options": row_options(),
        "limit": 2,
    }
    pages, offset = [], 0
    while offset is not None:
        result = reconcile({**request, "offset": offset})
        pages.extend(result["differences"])
        offset = result["next_offset"]
    assert len(pages) == 5 and len({p["key"][0] for p in pages}) == 5
    assert result["stats"]["left_rows"] == 0


def test_duplicate_headers_and_path_escape_are_rejected(tmp_path):
    path = book(
        tmp_path,
        {
            "Before": [["ID", "ID", "Amount"], ["A", "A", 1]],
            "After": [["ID", "Amount"], ["A", 1]],
        },
    )
    request = {"path": str(path), "operation": "compare_rows", "options": row_options()}
    with pytest.raises(ValueError, match="Duplicate column"):
        reconcile(request)
    with pytest.raises(ValueError, match="read-only"):
        reconcile(request, tmp_path / "other")


class RecordingSandbox:
    def __init__(self, texts):
        self.texts, self.commands = texts, []

    async def execute(self, command, timeout=None, **kwargs):
        self.commands.append(command)
        path = next(path for path in self.texts if path in command)
        return SimpleNamespace(exit_code=0, stdout=self.texts[path], stderr="")


def log_for(tmp_path, sources):
    return RunLog(
        tmp_path / "trace.jsonl", tuple(sources), "local", None, "system", "task"
    )


async def test_search_shares_reader_cache_and_verbatim_line_references(tmp_path):
    paths = ["/workspace/documents/a.docx", "/workspace/documents/b.docx"]
    sandbox = RecordingSandbox(
        {
            paths[0]: "Definitions\nEquity Cure: cure terms.\nException follows.",
            paths[1]: "Terms\nEquity cure is limited.",
        }
    )
    log = log_for(tmp_path, ["a.docx", "b.docx"])
    tools = {
        item.tool_name: item
        for item in SEARCH.tools(
            sandbox, SimpleNamespace(sources=("a.docx", "b.docx")), log
        )
    }
    reader = tools["read_document"]
    first = await reader(path=paths[0], offset=1, limit=3)
    assert (
        first
        == f"Lines 1-3 of 3 in {paths[0]}\n1: Definitions\n2: Equity Cure: cure terms.\n3: Exception follows."
    )
    result = json.loads(
        await tools["search_documents"](
            paths=paths, queries=["equity cure"], context_lines=0
        )
    )
    assert len(sandbox.commands) == 2
    assert [d["parse_cache_hit"] for d in result["documents"]] == [True, False]
    assert result["documents"][0]["passages"][0] == {
        "start_line": 2,
        "end_line": 2,
        "text": "Equity Cure: cure terms.",
        "window_truncated": False,
    }
    assert log.read == {"a.docx", "b.docx"}
    await reader(path=paths[1], offset=1, limit=2)
    assert len(sandbox.commands) == 2


async def test_search_misses_isolation_and_access_controls(tmp_path):
    path = "/workspace/documents/a.docx"
    sandbox = RecordingSandbox({path: "No such clause."})
    log = log_for(tmp_path, ["a.docx"])
    result = json.loads(
        await search_tool(DocumentCache(sandbox, log), log)(
            paths=[path], queries=[".*"]
        )
    )
    assert result["documents"][0]["passages"] == [] and log.read == set()
    other = log_for(tmp_path, ["a.docx"])
    await search_tool(DocumentCache(sandbox, other), other)(
        paths=[path], queries=["clause"]
    )
    assert len(sandbox.commands) == 2
    with pytest.raises(ValueError, match="read-only"):
        await search_tool(DocumentCache(sandbox, log), log)(
            paths=["/workspace/output/a.docx"], queries=["x"]
        )


async def test_search_pages_match_reader_lines_without_reparsing(tmp_path):
    path = "/workspace/documents/a.docx"
    lines = ["Match A", "spacing", "match B", "spacing", "MATCH C"]
    sandbox = RecordingSandbox({path: "\n".join(lines)})
    log = log_for(tmp_path, ["a.docx"])
    search = search_tool(DocumentCache(sandbox, log), log)
    excerpts, offset = [], 0
    while offset is not None:
        result = json.loads(
            await search(
                paths=[path],
                queries=["match"],
                context_lines=0,
                max_passages_per_document=1,
                offset=offset,
            )
        )["documents"][0]
        assert result["total_passages"] == 3
        for passage in result["passages"]:
            assert passage["text"] == "\n".join(
                lines[passage["start_line"] - 1 : passage["end_line"]]
            )
            excerpts.append(passage["text"])
        offset = result["next_offset"]
    assert excerpts == ["Match A", "match B", "MATCH C"]
    assert len(sandbox.commands) == 1
    assert log.document_cache_misses == 1 and log.document_cache_hits == 2


async def test_dense_search_keeps_hits_and_bounds_each_document(tmp_path):
    paths = [f"/workspace/documents/{i}.docx" for i in range(6)]
    texts = {
        path: "\n".join(["x" * 990] * 4 + ["CLAUSE " + "x" * 990] * 20)
        for path in paths
    }
    log = log_for(tmp_path, [f"{i}.docx" for i in range(6)])
    result = await search_tool(DocumentCache(RecordingSandbox(texts), log), log)(
        paths=paths, queries=["CLAUSE"], context_lines=4, max_passages_per_document=5
    )
    assert len(result) < 25000
    for document in json.loads(result)["documents"]:
        assert document["passages"] and all(
            "CLAUSE" in p["text"] for p in document["passages"]
        )
        assert document["next_offset"] is not None


async def test_large_unicode_search_can_retry_with_fewer_documents(tmp_path):
    paths = [f"/workspace/documents/{i}.docx" for i in range(6)]
    texts = {path: "CLAUSE " + "界" * 990 for path in paths}
    log = log_for(tmp_path, [f"{i}.docx" for i in range(6)])
    search = search_tool(DocumentCache(RecordingSandbox(texts), log), log)
    with pytest.raises(ValueError, match="fewer paths"):
        await search(paths=paths, queries=["CLAUSE"])
    result = json.loads(await search(paths=paths[:1], queries=["CLAUSE"]))
    assert result["documents"][0]["passages"][0]["text"] == texts[paths[0]]
    assert result["documents"][0]["next_offset"] is None


async def test_search_response_budget_includes_json_escaping(tmp_path):
    paths = [f"/workspace/documents/{i}.docx" for i in range(6)]
    texts = {path: "\n".join(["CLAUSE " + '\\"' * 450] * 20) for path in paths}
    log = log_for(tmp_path, [f"{i}.docx" for i in range(6)])
    result = await search_tool(DocumentCache(RecordingSandbox(texts), log), log)(
        paths=paths,
        queries=["CLAUSE"],
        max_passages_per_document=5,
    )
    assert len(result.encode("utf-8")) < 24000
    assert all(d["passages"] for d in json.loads(result)["documents"])


def test_candidate_tool_sets_extend_the_renderer_independently(tmp_path):
    task = SimpleNamespace(sources=("a.xlsx",), deliverables=("memo.docx",))
    sandbox = RecordingSandbox({})
    log = log_for(tmp_path, task.sources)
    inherited = {
        tool.tool_name: tool.tool_spec for tool in RENDERED.tools(sandbox, task, log)
    }
    for candidate, extra in (
        (RECONCILIATION, "reconcile_workbook"),
        (SEARCH, "search_documents"),
    ):
        specs = {
            tool.tool_name: tool.tool_spec
            for tool in candidate.tools(sandbox, task, log)
        }
        assert tuple(specs) == (*inherited, extra)
        assert {name: specs[name] for name in inherited} == inherited


async def test_reconciliation_wrapper_checks_sources_before_execution(tmp_path):
    task = SimpleNamespace(sources=("a.xlsx",))
    sandbox = RecordingSandbox({})
    bound = reconciliation_tool(sandbox, task, log_for(tmp_path, task.sources))
    with pytest.raises(ValueError, match="read-only"):
        await bound(
            path="/workspace/output/a.xlsx", operation="compare_rows", options={}
        )
    assert sandbox.commands == []

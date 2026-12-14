"""Deterministic read-only XLSX reconciliation; also executable inside the sandbox."""

import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter

MAX_ROWS = 20000
MAX_COLUMNS = 200
MAX_CELLS = 200000


def normalize(value, kind="text"):
    """Normalize only as explicitly requested; blanks never become numeric zero."""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if kind == "text":
        return str(value).strip()
    if kind == "exact":
        return (type(value).__name__, str(value))
    if kind == "date" or kind.startswith("date:"):
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        try:
            return (
                datetime.strptime(str(value).strip(), kind[5:]).date()
                if kind.startswith("date:")
                else date.fromisoformat(str(value).strip())
            ).isoformat()
        except ValueError as exc:
            raise ValueError(
                f"Ambiguous or invalid date; supply date:<strptime format>: {str(value)[:100]}"
            ) from exc
    if kind not in {"number", "amount", "amount_comma", "percent"}:
        raise ValueError(f"Unknown normalization: {kind}")
    if isinstance(value, bool):
        raise ValueError("Boolean is not an amount")
    text = str(value).strip()
    if len(text) > 100:
        raise ValueError("Numeric value is too long")
    if isinstance(value, str):
        negative = text.startswith("(") and text.endswith(")")
        if negative:
            text = text[1:-1].strip()
        percent = kind == "percent" and text.endswith("%")
        if percent:
            text = text[:-1].strip()
        if kind.startswith("amount"):
            text = re.sub(r"^[$€£]\s*", "", text)
        if kind == "amount_comma":
            if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?", text):
                raise ValueError("Invalid decimal-comma amount")
            text = text.replace(".", "").replace(",", ".")
        elif "," in text:
            if not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
                raise ValueError(
                    "Ambiguous numeric separators; declare amount_comma if appropriate"
                )
            text = text.replace(",", "")
        if negative:
            text = "-" + text
    else:
        percent = False
    try:
        result = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric value: {str(value)[:100]}") from exc
    if not result.is_finite():
        raise ValueError("Non-finite amount")
    if result and abs(result.adjusted()) > 100:
        raise ValueError("Numeric magnitude exceeds supported range")
    with localcontext() as context:
        context.prec = 256
        return result / 100 if percent else result


def display(value):
    return None if value is None else str(value)[:300]


class Findings:
    def __init__(self, offset, limit):
        self.offset, self.limit, self.total = offset, limit, 0
        self.items = []
        self.categories = Counter()

    def add(self, category, **details):
        self.categories[category] += 1
        if self.offset <= self.total < self.offset + self.limit:
            self.items.append({"kind": category, **details})
        self.total += 1


class Workbook:
    def __init__(self, path):
        self.path = str(path)
        self.formulas = load_workbook(path, read_only=True, data_only=False)
        try:
            self.values = load_workbook(path, read_only=True, data_only=True)
        except Exception:
            self.formulas.close()
            raise

    def close(self):
        self.formulas.close()
        self.values.close()

    def sheet(self, name):
        if name not in self.values.sheetnames:
            raise ValueError(
                f"Unknown sheet {name!r}; available: {self.values.sheetnames}"
            )
        sheet = self.values[name]
        if (
            (sheet.max_row or 0) > MAX_ROWS
            or (sheet.max_column or 0) > MAX_COLUMNS
            or (sheet.max_row or 0) * (sheet.max_column or 0) > MAX_CELLS
        ):
            raise ValueError(
                "Sheet exceeds reconciliation size limits; use a smaller source table"
            )
        return sheet

    def cell(self, sheet, address):
        worksheet = self.sheet(sheet)
        if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,4}", address):
            raise ValueError("Use one cell address such as B2")
        row, column = coordinate_to_tuple(address)
        if row > MAX_ROWS or column > MAX_COLUMNS:
            raise ValueError("Cell exceeds reconciliation limits")
        cell = worksheet[address]
        formula = self.formulas[sheet][address]
        return {
            "file": self.path,
            "sheet": sheet,
            "cell": address,
            "value": cell.value,
            "missing_formula_result": formula.data_type == "f" and cell.value is None,
            "formula": formula.value if formula.data_type == "f" else None,
        }

    def table(self, spec):
        sheet = self.sheet(spec["sheet"])
        header = spec.get("header_row", 1)
        start, end = (
            spec.get("start_row", header + 1),
            spec.get("end_row", sheet.max_row),
        )
        if not all(
            isinstance(x, int) and not isinstance(x, bool) for x in (header, start, end)
        ) or not (
            1 <= header < start <= sheet.max_row + 1
            and start - 1 <= end <= sheet.max_row
        ):
            raise ValueError(
                "Expected header_row < start_row <= end_row within the sheet"
            )
        headings = [
            str(c.value).strip() if c.value is not None else ""
            for c in next(sheet.iter_rows(min_row=header, max_row=header))
        ]
        nonempty = [h for h in headings if h]
        if len(set(nonempty)) != len(nonempty):
            raise ValueError(
                "Duplicate column headers; use a table with unique column names"
            )
        columns = {name: index for index, name in enumerate(headings) if name}
        filters = spec.get("filters", {})
        required = (
            set(spec.get("keys", [])) | set(spec.get("values", [])) | set(filters)
        )
        if unknown := required - columns.keys():
            raise ValueError(
                f"Unknown columns: {sorted(unknown)}; available: {list(columns)}"
            )
        if end < start:
            return []
        rows = []
        # Zip the two streaming readers once; random per-cell lookups on a
        # read-only worksheet would repeatedly scan XML and become quadratic.
        values = sheet.iter_rows(min_row=start, max_row=end)
        formulas = self.formulas[spec["sheet"]].iter_rows(min_row=start, max_row=end)
        for row_number, (row, formula_row) in enumerate(
            zip(values, formulas, strict=True), start
        ):
            if not any(c.value is not None for c in row):
                # A row of formulas with missing cached results is not empty.
                if not any(c.data_type == "f" for c in formula_row):
                    continue
            mapped = {}
            for name, index in columns.items():
                cell, formula = row[index], formula_row[index]
                mapped[name] = {
                    "file": self.path,
                    "sheet": spec["sheet"],
                    "cell": f"{get_column_letter(index + 1)}{row_number}",
                    "value": cell.value,
                    "missing_formula_result": formula.data_type == "f"
                    and cell.value is None,
                    "formula": formula.value if formula.data_type == "f" else None,
                }
            # Missing formula results in filter columns must not silently remove
            # rows. Reject the requested operation rather than publish a count.
            for name in filters:
                if mapped[name]["missing_formula_result"]:
                    raise ValueError(f"Filter cell {name} has no cached formula result")
            if all(
                normalize(mapped[name]["value"]) == normalize(value)
                for name, value in filters.items()
            ):
                rows.append(mapped)
        return rows


def reference(cell):
    return {**cell, "value": display(cell["value"])}


def value(cell, kind):
    if cell["missing_formula_result"]:
        raise ValueError("Formula has no cached result; it was not evaluated")
    return normalize(cell["value"], kind)


def compare_rows(left_book, right_book, options, findings):
    specs = [options["left"], options["right"]]
    for spec in specs:
        if (
            not 1 <= len(spec.get("keys", [])) <= 8
            or not 1 <= len(spec.get("values", [])) <= 32
        ):
            raise ValueError(
                "Specify one to eight key columns and one to 32 value columns per table"
            )
    if len(specs[0]["keys"]) != len(specs[1]["keys"]) or len(specs[0]["values"]) != len(
        specs[1]["values"]
    ):
        raise ValueError("Left and right key/value lists must align in the same order")
    indexes = []
    row_counts = []
    for side, book, spec in zip(
        ("left", "right"), (left_book, right_book), specs, strict=True
    ):
        rows = book.table(spec)
        row_counts.append(len(rows))
        index = defaultdict(list)
        for row in rows:
            try:
                key = tuple(
                    value(row[col], spec.get("formats", {}).get(col, "text"))
                    for col in spec["keys"]
                )
                if any(v is None for v in key):
                    findings.add(
                        "missing_key",
                        side=side,
                        cells=[reference(row[c]) for c in spec["keys"]],
                    )
                    continue
            except ValueError as exc:
                findings.add(
                    "normalization_error",
                    side=side,
                    message=str(exc),
                    cells=[reference(row[c]) for c in spec["keys"]],
                )
                continue
            index[key].append(row)
        for key, duplicates in index.items():
            if len(duplicates) > 1:
                findings.add(
                    "duplicate_key",
                    side=side,
                    key=[display(v) for v in key],
                    count=len(duplicates),
                    cells=[reference(r[spec["keys"][0]]) for r in duplicates[:8]],
                )
        indexes.append(index)
    matched = 0
    for key in sorted(indexes[0].keys() | indexes[1].keys(), key=str):
        a, b = indexes[0].get(key, []), indexes[1].get(key, [])
        if len(a) > 1 or len(b) > 1:
            continue
        if not a or not b:
            side, row, spec = (
                ("left", a[0], specs[0]) if a else ("right", b[0], specs[1])
            )
            findings.add(
                "unmatched_key",
                present_on=side,
                key=[display(v) for v in key],
                cells=[reference(row[c]) for c in spec["keys"]],
            )
            continue
        matched += 1
        for lc, rc in zip(specs[0]["values"], specs[1]["values"], strict=True):
            left, right = a[0][lc], b[0][rc]
            try:
                lv = value(left, specs[0].get("formats", {}).get(lc, "exact"))
                rv = value(right, specs[1].get("formats", {}).get(rc, "exact"))
                if lv != rv:
                    findings.add(
                        "value_difference",
                        key=[display(v) for v in key],
                        left=reference(left),
                        right=reference(right),
                        normalized_left=display(lv),
                        normalized_right=display(rv),
                    )
            except ValueError as exc:
                findings.add(
                    "normalization_error",
                    message=str(exc),
                    left=reference(left),
                    right=reference(right),
                )
    return {
        "left_rows": row_counts[0],
        "right_rows": row_counts[1],
        "matched_unique_keys": matched,
    }


def compare_aggregates(book, summary_book, options, findings):
    checks = options.get("checks", [])
    if not 1 <= len(checks) <= 100:
        raise ValueError("Supply one to 100 explicitly defined aggregate checks")
    examined = 0
    for check in checks:
        spec = {**options["detail"], "filters": check.get("filters", {})}
        operation = check.get("operation", "count")
        if operation not in {"count", "sum"}:
            raise ValueError("Aggregate operation must be count or sum")
        if operation == "sum":
            spec["values"] = [check["column"]]
        rows = book.table(spec)
        examined += len(rows)
        claimed = summary_book.cell(check["summary_sheet"], check["summary_cell"])
        detail = {
            "file": book.path,
            "sheet": spec["sheet"],
            "header_row": spec.get("header_row", 1),
            "start_row": spec.get("start_row", spec.get("header_row", 1) + 1),
            "end_row": spec.get("end_row", book.sheet(spec["sheet"]).max_row),
            "filters": check.get("filters", {}),
            "matched_rows": len(rows),
            "example_cells": [reference(row[next(iter(row))]) for row in rows[:3]],
        }
        try:
            actual = Decimal(len(rows)) if operation == "count" else Decimal(0)
            if operation == "sum":
                for row in rows:
                    part = value(row[check["column"]], check.get("format", "number"))
                    if part is None:
                        raise ValueError(
                            "Blank sum input; no assumption that blank means zero"
                        )
                    with localcontext() as context:
                        context.prec = 256
                        actual += part
            expected = value(claimed, check.get("format", "number"))
            if expected is None:
                raise ValueError("Summary cell is blank")
            findings.add(
                "aggregate_match" if actual == expected else "aggregate_difference",
                label=str(check.get("label", ""))[:200],
                operation=operation,
                computed=display(actual),
                summary=reference(claimed),
                normalized_summary=display(expected),
                detail=detail,
            )
        except ValueError as exc:
            findings.add(
                "normalization_error",
                message=str(exc),
                summary=reference(claimed),
                detail=detail,
            )
    return {"checks": len(checks), "matched_rows_across_checks": examined}


def reconcile(request, source_root=None):
    operation = request["operation"]
    if operation not in {"compare_rows", "compare_aggregates"}:
        raise ValueError("Choose compare_rows or compare_aggregates")
    limit, offset = request.get("limit", 30), request.get("offset", 0)
    if (
        not isinstance(limit, int)
        or not 1 <= limit <= 100
        or not isinstance(offset, int)
        or offset < 0
    ):
        raise ValueError("Limit must be 1..100 and offset nonnegative")
    paths = [Path(request["path"]), Path(request.get("other_path") or request["path"])]
    for path in paths:
        if path.suffix.lower() != ".xlsx" or not path.is_file():
            raise ValueError("Use an existing XLSX source")
        if source_root is not None and not path.resolve().is_relative_to(
            Path(source_root).resolve()
        ):
            raise ValueError("Only read-only task source workbooks may be reconciled")
    findings = Findings(offset, limit)
    left = Workbook(paths[0])
    right = left
    try:
        if paths[1] != paths[0]:
            right = Workbook(paths[1])
        stats = (compare_rows if operation == "compare_rows" else compare_aggregates)(
            left, right, request["options"], findings
        )
    finally:
        left.close()
        if right is not left:
            right.close()
    items = findings.items
    result = {
        "operation": operation,
        "stats": stats,
        "findings_by_kind": dict(findings.categories),
        "total_findings": findings.total,
        "differences": items,
        "offset": offset,
        "formula_policy": "cached values only; formulas are never executed",
        "interpretation": "Differences are evidence, not conclusions about which source is authoritative",
    }
    while len(json.dumps(result, default=str)) > 22000 and items:
        items.pop()
    if findings.total > offset and not items:
        raise ValueError(
            "One finding exceeds the output limit; choose a simpler key or comparison"
        )
    result["next_offset"] = (
        offset + len(items) if offset + len(items) < findings.total else None
    )
    result["truncated"] = result["next_offset"] is not None
    return result


if __name__ == "__main__":
    try:
        print(
            json.dumps(
                reconcile(json.loads(sys.argv[1]), "/workspace/documents"),
                default=str,
                ensure_ascii=False,
            )
        )
    except (ValueError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)

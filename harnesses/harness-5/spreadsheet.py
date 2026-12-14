"""Print populated Excel cells with their worksheet coordinates inside Docker."""

import json
import sys

from openpyxl import load_workbook


def extract(path: str) -> None:
    """Emit one row per line, retaining formulas and available cached values."""
    book = load_workbook(path, read_only=True)
    values = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in book:
            print("Sheet", json.dumps(sheet.title, ensure_ascii=False))
            for row, cached in zip(sheet.rows, values[sheet.title].rows, strict=True):
                entries = []
                for cell, value in zip(row, cached, strict=True):
                    if cell.value is None:
                        continue
                    text = json.dumps(cell.value, default=str, ensure_ascii=False)
                    if cell.data_type == "f" and value.value is not None:
                        text += " (cached " + str(value.value) + ")"
                    entries.append(f"{cell.coordinate}={text}")
                if entries:
                    print(" | ".join(entries))
    finally:
        book.close()
        values.close()


if __name__ == "__main__":
    extract(sys.argv[1])

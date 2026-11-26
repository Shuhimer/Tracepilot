"""Inspect Excel layout before selecting ranges for analysis. Usage: python -m service.excel_layout FILE"""
import json
import sys
from itertools import groupby
from pathlib import Path
from zipfile import ZipFile, is_zipfile

from openpyxl.utils import get_column_letter


def address(top, left, bottom, right):
    return f"{get_column_letter(left)}{top}:{get_column_letter(right)}{bottom}"


def regions(rows):
    """Connect occupied horizontal runs that overlap on consecutive rows."""
    parent = []
    bounds = []
    previous = []

    def root(index):
        while index != parent[index]:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for number, values in enumerate(rows, 1):
        current = []
        columns = (col for col, value in enumerate(values, 1) if value is not None and value != "")
        offset = 0
        for _, cells in groupby(enumerate(columns), key=lambda pair: pair[1] - pair[0]):
            span = [col for _, col in cells]
            left, right = span[0], span[-1]
            while offset < len(previous) and previous[offset][1] < left:
                offset += 1
            index = len(parent)
            parent.append(index)
            box = [number, left, number, right]
            bounds.append(box)
            for pos in range(offset, len(previous)):
                start, _, old = previous[pos]
                if start > right:
                    break
                old = root(old)
                if old != index:
                    other = bounds[old]
                    box[0] = min(box[0], other[0])
                    box[1] = min(box[1], other[1])
                    box[3] = max(box[3], other[3])
                    parent[old] = index
            current.append((left, right, index))
        previous = current
    return sorted(box for index, box in enumerate(bounds) if parent[index] == index)


def describe(name, rows, value_at, merges, tables):
    candidates = []
    for top, left, bottom, right in regions(rows):
        sample = [[value_at(row, col) for col in range(left, min(right, left + 4) + 1)]
                  for row in range(top, min(bottom, top + 2) + 1)]
        candidates.append({"range": address(top, left, bottom, right), "sample": sample})
    return {"sheet": name, "tables": tables, "merged": merges, "occupied_regions": candidates}


def inspect(path):
    if is_zipfile(path):
        from openpyxl import load_workbook
        with open(path, "rb") as source:
            book = load_workbook(source, data_only=False)
            result = []
            for sheet in book.worksheets:
                tables = dict(sheet.tables.items())
                merges = [str(area) for area in sheet.merged_cells.ranges]
                if sheet.max_row * sheet.max_column > 2_000_000:
                    result.append({"sheet": sheet.title, "tables": tables, "merged": merges,
                                   "scan_skipped": "Large used range. Inspect selected ranges or stream worksheet XML."})
                    continue
                result.append(describe(sheet.title, sheet.values, lambda r,c: sheet.cell(r,c).value, merges, tables))
            book.close()
        with ZipFile(path) as archive:
            objects = [name for name in archive.namelist() if name.startswith(("xl/charts/chart","xl/media/"))]
        return {"sheets": result, "chart_and_media_parts": objects}
    import xlrd
    book = xlrd.open_workbook(path, formatting_info=True, on_demand=True, ragged_rows=True)
    result = []
    try:
        for name in book.sheet_names():
            sheet = book.sheet_by_name(name)
            merges = [address(r1+1,c1+1,r2,c2) for r1,r2,c1,c2 in sheet.merged_cells]
            def cell(row,col):
                return sheet.cell_value(row-1,col-1) if col<=sheet.row_len(row-1) else None
            result.append(describe(name,(sheet.row_values(r) for r in range(sheet.nrows)),cell,merges,{}))
            book.unload_sheet(name)
    finally:
        book.release_resources()
    return {"sheets": result, "drawing_inventory": "Unavailable for legacy XLS"}


if __name__ == "__main__":
    json.dump(inspect(Path(sys.argv[1])), sys.stdout, ensure_ascii=False, default=str)
    print()

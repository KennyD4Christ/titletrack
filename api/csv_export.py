"""CSV text for the exports (Phase 4D-2): one place that decides how a value becomes a cell.

  - text is passed through importer.reports.safe_cell (a cell starting = + - @ gets a leading apostrophe, so a buyer
    name, estate name or identifier typed as a spreadsheet formula is not executed when the file is opened), and the
    same guard also covers a leading newline;
  - numbers are written as numbers, never through the text guard: a Decimal as two decimals, an int as is, so a
    negative or zero amount is not turned into text;
  - dates are ISO (2026-12-14); None is an empty cell;
  - the file starts with a UTF-8 byte-order mark so a spreadsheet opens names such as "Chukwuemeka" or "Adébáyò"
    correctly, and lines end with CRLF as the csv module writes them.
"""
import csv
import io
from datetime import date, datetime
from decimal import Decimal

from importer.reports import safe_cell

BOM = "\ufeff"


def cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = safe_cell(value)
    return "'" + text if text.startswith("\n") else text


def to_csv(columns, rows):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([cell(value) for value in row])
    return BOM + out.getvalue()

"""Reads spreadsheets into SQLite and runs read-only queries on them.

RAG can't add up a column: the model only sees a few passages. So a CSV or Excel
file is loaded as database tables, a model writes the SQL (see
table_question_service.py), and SQLite does the arithmetic over every row.

The SQL comes from a model that has read untrusted text, so it isn't trusted
either. It runs in a throwaway in-memory database that holds only files the
user may read, and may do nothing but SELECT, for a limited time.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import time
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as clock
from functools import lru_cache

from app.core.aws_clients import get_s3_client
from app.core.config import settings

TABLE_EXTENSIONS = (".csv", ".xlsx")
MAX_ROWS = 100_000  # per file
MAX_COLUMNS = 100
MAX_SHEETS = 10
# An .xlsx is a zip file; a small one can hide gigabytes.
MAX_UNZIPPED_BYTES = 300 * 1024 * 1024
MAX_RESULT_ROWS = 50
QUERY_TIME_LIMIT_SECONDS = 3.0
MAX_CELL_CHARS = 2000
SAMPLE_ROWS = 3
# SQLite can attach this many databases to one connection.
MAX_FILES_PER_QUERY = 10

_EMPTY = {"", "-", "–", "n/a", "na", "null", "none", "nan", "#n/a"}
_TOTAL_ROW = re.compile(r"(grand\s+|sub\s*-?)?total|sum|kul|कुल", re.IGNORECASE)
_NUMBER = re.compile(r"[-+]?(\d+|\d{1,3}(,\d{2,3})+)(\.\d+)?|[-+]?\.\d+")
_CURRENCY = re.compile(r"^(?:₹|\$|€|£|rs\.?|inr|usd)\s*|\s*(?:₹|€|inr|usd)$", re.IGNORECASE)
# Day before month: where every date in a column fits both, the first match is used, and the user is told.
_DATE_FORMATS = {
    "%Y-%m-%d": None,
    "%Y/%m/%d": None,
    "%Y-%m-%d %H:%M:%S": None,
    "%Y-%m-%dT%H:%M:%S": None,
    "%d %b %Y": None,
    "%d-%b-%Y": None,
    "%d %B %Y": None,
    "%b %d, %Y": None,
    "%B %d, %Y": None,
    "%d/%m/%Y": "day/month/year",
    "%d-%m-%Y": "day-month-year",
    "%d.%m.%Y": "day.month.year",
    "%m/%d/%Y": "month/day/year",
    "%m-%d-%Y": "month-day-year",
}


class TableError(Exception):
    """The file can't be used as a table. The message is for the person who uploads it."""


class QueryError(Exception):
    """The SQL was refused or failed. The message is for the model that wrote it."""


@dataclass(frozen=True)
class Column:
    name: str
    header: str
    kind: str  # "number", "percent", "date" or "text"


@dataclass(frozen=True)
class Table:
    name: str
    title: str  # the sheet's name; empty for a CSV
    columns: tuple[Column, ...]
    row_count: int
    sample: tuple[tuple, ...]
    # What was changed or assumed while reading, for the user to check.
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Workbook:
    tables: tuple[Table, ...]
    database: bytes = field(repr=False)  # a serialized SQLite database


@dataclass(frozen=True)
class QueryResult:
    columns: list[str]
    rows: list[tuple]
    is_cut: bool  # there were more rows than are returned


def is_table_file(filename: str) -> bool:
    return filename.lower().endswith(TABLE_EXTENSIONS)


# --- reading a file ---


def _decode(contents: bytes) -> str:
    if contents.startswith((b"\xff\xfe", b"\xfe\xff")):
        return contents.decode("utf-16")
    try:
        return contents.decode("utf-8-sig")
    except UnicodeDecodeError:
        return contents.decode("cp1252", errors="replace")  # what Excel writes on Windows


def _csv_rows(contents: bytes) -> Iterator[list]:
    text = _decode(contents)
    first_lines = "\n".join(text.splitlines()[:20])
    # Not csv.Sniffer: it takes letters for the separator in some one-column files.
    delimiter = max(",;\t|", key=first_lines.count)
    return csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)


def _excel_sheets(contents: bytes) -> Iterator[tuple[str, Iterable]]:
    import openpyxl  # slow to import, and most requests don't need it

    with zipfile.ZipFile(io.BytesIO(contents)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > MAX_UNZIPPED_BYTES:
            raise TableError("This Excel file is too large when opened.")
    # data_only: the results Excel saved, not the formulas.
    workbook = openpyxl.load_workbook(io.BytesIO(contents), read_only=True, data_only=True)
    try:
        sheets = [sheet for sheet in workbook.worksheets if sheet.sheet_state == "visible"]
        if len(sheets) > MAX_SHEETS:
            raise TableError(f"This Excel file has more than {MAX_SHEETS} sheets.")
        for sheet in sheets:
            sheet.reset_dimensions()  # some programs write a wrong size, which would hide rows
            yield sheet.title, sheet.iter_rows(values_only=True)
    finally:
        workbook.close()


def _clean(value: object) -> object:
    if isinstance(value, str):
        value = value.strip()
        return None if value.casefold() in _EMPTY else value
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == clock.min else value.isoformat(" ", "seconds")
    if isinstance(value, (date, clock)):
        return value.isoformat()
    if value is None or isinstance(value, (int, float)):
        return value
    return str(value)


def _parse_number(text: str) -> float | int | None:
    text = _CURRENCY.sub("", text.strip()).strip()
    is_negative = text.startswith("(") and text.endswith(")")  # accounting style
    if is_negative:
        text = text[1:-1]
    text = text.removesuffix("%").strip()
    digits = text.lstrip("+-")
    # "00123" is a code, and so is a number too long for a float.
    if not _NUMBER.fullmatch(text) or (len(digits) > 1 and digits[0] == "0" and digits[1].isdigit()):
        return None
    if len(re.sub(r"\D", "", digits)) > 15:
        return None
    number = float(text.replace(",", ""))
    number = -number if is_negative else number
    return int(number) if number.is_integer() else number


def _date_format(values: list[str]) -> tuple[str, str | None] | None:
    """(format, the note it needs) if every value is a date in one format."""
    fitting = []
    for date_format, order in _DATE_FORMATS.items():
        try:
            for value in values:
                datetime.strptime(value, date_format)
        except ValueError:
            continue
        fitting.append((date_format, order))
    if not fitting:
        return None
    return fitting[0][0], fitting[0][1] if len(fitting) > 1 else None


def _convert_column(values: list) -> tuple[str, list, str | None]:
    """(kind, converted values, note). A column is a number or date only if every value in it is."""
    present = [value for value in values if value is not None]
    if not present:
        return "text", values, None
    if all(isinstance(value, (int, float)) for value in present):
        return "number", values, None
    if all(isinstance(value, str) for value in present):
        dates = _date_format(present)
        if dates:
            date_format, order = dates
            has_time = "%H" in date_format

            def to_iso(text: str) -> str:
                parsed = datetime.strptime(text, date_format)
                return parsed.isoformat(" ", "seconds") if has_time else parsed.date().isoformat()

            return "date", [value and to_iso(value) for value in values], order
    numbers = [value if value is None or isinstance(value, (int, float)) else _parse_number(value) for value in values]
    if all(number is not None for number, value in zip(numbers, values) if value is not None):
        is_percent = all(isinstance(value, str) and value.endswith("%") for value in present)
        return "percent" if is_percent else "number", numbers, None
    return "text", [None if value is None else str(value) for value in values], None


def _identifier(text: str, taken: set[str], fallback: str) -> str:
    name = re.sub(r"\W+", "_", text.casefold()).strip("_")[:50] or fallback
    if name[0].isdigit():
        name = f"{fallback}_{name}"
    unique, number = name, 2
    while unique in taken:
        unique, number = f"{name}_{number}", number + 1
    taken.add(unique)
    return unique


def _find_header(rows: list[list]) -> int:
    """Skips titles above the table: the header is the first row about as wide as the table."""
    widths = [sum(value is not None for value in row) for row in rows[:20]]
    # The common width, so that one long note doesn't decide it.
    typical = Counter(width for width in widths if width > 1).most_common(1)
    needed = typical[0][0] * 0.6 if typical else 1
    return next(index for index, width in enumerate(widths) if width >= needed and width)


def _is_total_row(row: list) -> bool:
    label = next((value for value in row if value is not None), None)
    return isinstance(label, str) and _TOTAL_ROW.fullmatch(label.strip().rstrip(":")) is not None


def _add_table(db: sqlite3.Connection, name: str, title: str, raw_rows: Iterable, rows_left: int) -> Table | None:
    rows: list[list] = []
    for raw in raw_rows:
        row = [_clean(value) for value in raw]
        if any(value is not None for value in row):
            rows.append(row)
            if len(rows) > rows_left + 20:  # room for titles and the header
                raise TableError(f"This file has more than {MAX_ROWS:,} rows.")
    if not rows:
        return None
    start = _find_header(rows)
    header, rows = rows[start], rows[start + 1 :]
    if not rows:
        return None
    if len(rows) > rows_left:
        raise TableError(f"This file has more than {MAX_ROWS:,} rows.")

    notes = []
    kept = [row for row in rows if not _is_total_row(row)]
    if kept and len(kept) < len(rows):
        # They would be counted twice in every sum.
        notes.append(f"Left out {len(rows) - len(kept)} total row{'s' if len(rows) - len(kept) > 1 else ''}.")
        rows = kept

    width = max(len(row) for row in [header, *rows])
    by_column = [[row[i] if i < len(row) else None for row in rows] for i in range(width)]
    headers = [header[i] if i < len(header) else None for i in range(width)]
    used = [i for i in range(width) if headers[i] is not None or any(value is not None for value in by_column[i])]
    if len(used) > MAX_COLUMNS:
        raise TableError(f"This file has more than {MAX_COLUMNS} columns.")

    columns, converted, taken = [], [], set()
    for position, index in enumerate(used, 1):
        text = str(headers[index]) if headers[index] is not None else f"Column {position}"
        kind, values, date_order = _convert_column(by_column[index])
        if date_order:
            notes.append(f'Read the dates in "{text}" as {date_order}.')
        columns.append(Column(_identifier(text, taken, "column"), " ".join(text.split())[:100], kind))
        converted.append(values)

    declared = ", ".join(f'"{c.name}" {"NUMERIC" if c.kind in ("number", "percent") else "TEXT"}' for c in columns)
    db.execute(f'CREATE TABLE "{name}" ({declared})')
    data = list(zip(*converted))
    db.executemany(f'INSERT INTO "{name}" VALUES ({", ".join("?" * len(columns))})', data)
    return Table(name, title, tuple(columns), len(data), tuple(data[:SAMPLE_ROWS]), tuple(notes))


def read_workbook(filename: str, contents: bytes) -> Workbook:
    """Raises TableError when the file can't be used."""
    if filename.lower().endswith(".csv"):
        sheets: Iterable = [("", _csv_rows(contents))]
    else:
        sheets = _excel_sheets(contents)
    db = sqlite3.connect(":memory:")
    try:
        tables: list[Table] = []
        taken: set[str] = set()
        rows_left = MAX_ROWS
        for title, rows in sheets:
            name = _identifier(title or filename.rsplit(".", 1)[0], taken, "table")
            table = _add_table(db, name, title, rows, rows_left)
            if table:
                tables.append(table)
                rows_left -= table.row_count
        if not tables:
            raise TableError("No table was found in this file. It needs a header row and at least one row of data.")
        db.commit()
        return Workbook(tuple(tables), db.serialize())
    except TableError:
        raise
    except Exception as exc:  # openpyxl and csv raise many types for damaged files
        raise TableError("This file couldn't be read. It may be damaged or protected with a password.") from exc
    finally:
        db.close()


@lru_cache(maxsize=16)
def _load(key: str, etag: str) -> Workbook:
    # The ETag is part of the cache key, so a replaced file is read again.
    contents = get_s3_client().get_object(Bucket=settings.s3_bucket_name, Key=key, IfMatch=etag)["Body"].read()
    return read_workbook(key.rsplit("/", 1)[-1], contents)


def load_workbook(file: dict) -> Workbook:
    """file: an entry of document_store.list_tenant_files."""
    return _load(file["Key"], file["ETag"])


# --- running a query ---

_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}


def _authorize(action: int, first: str | None, second: str | None, *_: object) -> int:
    is_allowed = action in _ALLOWED_ACTIONS and "load_extension" not in (first, second)
    return sqlite3.SQLITE_OK if is_allowed else sqlite3.SQLITE_DENY


_QUOTED_NAME = re.compile(
    r"""'(?:[^']|'')*' | --[^\n]* | /\*.*?\*/ | `(?:[^`]|``)*` | \[[^\]]*\] | "(?P<name>(?:[^"]|"")*)\"""",
    re.VERBOSE | re.DOTALL,
)


def _strict_names(sql: str) -> str:
    """Writes "name" as `name`. SQLite takes an unknown "name" for text, so SUM("wrong name") would be 0, not an error."""

    def backticks(match: re.Match) -> str:
        name = match["name"]
        return match[0] if name is None else "`" + name.replace('""', '"').replace("`", "``") + "`"

    return _QUOTED_NAME.sub(backticks, sql)


def run_query(sql: str, workbooks: dict[str, Workbook]) -> QueryResult:
    """Runs one SELECT. workbooks: by the name their tables are prefixed with, such as d1."""
    db = sqlite3.connect(":memory:")
    try:
        for name, workbook in workbooks.items():
            db.execute(f"ATTACH ':memory:' AS {name}")
            db.deserialize(workbook.database, name=name)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)  # no giant strings from printf or replace
        db.set_authorizer(_authorize)
        deadline = time.monotonic() + QUERY_TIME_LIMIT_SECONDS
        db.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
        cursor = db.execute(_strict_names(sql))
        if cursor.description is None:
            raise QueryError("Write one SELECT statement.")
        rows = cursor.fetchmany(MAX_RESULT_ROWS + 1)
        cells = [
            tuple(value[:MAX_CELL_CHARS] if isinstance(value, str) else value for value in row)
            for row in rows[:MAX_RESULT_ROWS]
        ]
        return QueryResult([column[0] for column in cursor.description], cells, len(rows) > MAX_RESULT_ROWS)
    except (sqlite3.Error, sqlite3.Warning, OverflowError, UnicodeError, ValueError) as exc:
        message = str(exc)
        if message == "interrupted":
            message = "The query took too long. Write a simpler one."
        raise QueryError(message) from exc
    finally:
        db.close()

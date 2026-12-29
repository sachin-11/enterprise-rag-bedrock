"""Questions about spreadsheets: reading files, running untrusted SQL, access, and the chat answer."""

import asyncio
import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import openpyxl
import pytest

import test_chat_endpoint as chat
from app.evaluation.dataset import CORPUS_DIR
from app.services import table_question_service as questions
from app.services import table_service as tables
from app.services.table_service import QueryError, TableError, read_workbook, run_query
from tests.test_tickets import _context

_mock_pipeline = chat._mock_pipeline  # the same autouse stubs

SALES = b"Name,Amount\nAsha,100\nRavi,250\nAsha,50\n"
SUM_SQL = 'SELECT "name", SUM("amount") AS total FROM d1.sales GROUP BY 1 ORDER BY 2 DESC LIMIT 1'
NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)


def _csv(text, name="sales.csv"):
    return read_workbook(name, text.encode())


def _rows(workbook, sql):
    return run_query(sql, {"d1": workbook}).rows


def _xlsx(sheets) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


# --- reading ---


def test_titles_and_total_rows_are_not_data():
    workbook = _csv("Sales 2026,,\n,,\nName,City,Amount\nAsha,Pune,100\nRavi,Delhi,250\nTotal,,350\n")
    (table,) = workbook.tables
    assert [column.name for column in table.columns] == ["name", "city", "amount"]
    assert table.notes == ("Left out 1 total row.",)
    assert _rows(workbook, "SELECT SUM(amount) FROM d1.sales") == [(350,)]


@pytest.mark.parametrize(
    "cell, value",
    [
        ("1200", 1200),
        ('"1,20,000"', 120000),
        ('"₹1,20,000.50"', 120000.5),
        ('"$1,234"', 1234),
        ("(500)", -500),
        ("-3.5", -3.5),
        ("12%", 12),
        ("00123", "00123"),  # a code
        ("12345678901234567", "12345678901234567"),
    ],
)
def test_numbers(cell, value):
    assert _rows(_csv(f"Name,Value\na,{cell}\n"), "SELECT value FROM d1.sales") == [(value,)]


def test_one_word_keeps_a_whole_column_as_text():
    workbook = _csv("Name,Value\na,10\nb,about 20\n")
    assert _rows(workbook, "SELECT value FROM d1.sales") == [("10",), ("about 20",)]


@pytest.mark.parametrize(
    "dates, first, has_note",
    [
        (["2026-03-04", "2026-03-05"], "2026-03-04", False),
        (["03/04/2026", "25/04/2026"], "2026-04-03", False),
        (["03/04/2026", "04/25/2026"], "2026-03-04", False),
        (["03/04/2026", "05/04/2026"], "2026-04-03", True),  # could be either order
    ],
)
def test_dates(dates, first, has_note):
    workbook = _csv("Name,Day\n" + "".join(f"x,{day}\n" for day in dates))
    assert _rows(workbook, "SELECT day FROM d1.sales LIMIT 1") == [(first,)]
    assert bool(workbook.tables[0].notes) is has_note


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_other_encodings_and_separators(encoding):
    workbook = read_workbook("sales.csv", "Name;Amount\nप्रिया;5\n".encode(encoding))
    assert _rows(workbook, "SELECT * FROM d1.sales") == [("प्रिया", 5)]


def test_every_visible_excel_sheet_is_a_table():
    contents = _xlsx({"Sales 2026": [["Day", "Amount"], [datetime(2026, 3, 4), 5]], "Empty": [], "2025": [["A", "B"], [1, 2]]})
    workbook = read_workbook("book.xlsx", contents)
    assert [(table.name, table.title) for table in workbook.tables] == [("sales_2026", "Sales 2026"), ("table_2025", "2025")]
    assert _rows(workbook, "SELECT day, amount FROM d1.sales_2026") == [("2026-03-04", 5)]


@pytest.mark.parametrize(
    "name, contents, message",
    [
        ("a.csv", b"Name,Amount\n", "No table"),
        ("a.csv", b"\n\n", "No table"),
        ("a.xlsx", b"not a zip file", "couldn't be read"),
        ("a.csv", ("a," * 101 + "a\n" + "1," * 101 + "1\n").encode(), "100 columns"),
    ],
)
def test_unusable_files_say_why(name, contents, message):
    with pytest.raises(TableError, match=message):
        read_workbook(name, contents)


def test_size_limits(monkeypatch):
    monkeypatch.setattr(tables, "MAX_ROWS", 2)
    with pytest.raises(TableError, match="more than 2 rows"):
        read_workbook("sales.csv", SALES)
    monkeypatch.setattr(tables, "MAX_UNZIPPED_BYTES", 10)
    with pytest.raises(TableError, match="too large"):
        read_workbook("a.xlsx", _xlsx({"A": [["x"], [1]]}))


# --- SQL ---


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM d1.sales",
        "UPDATE d1.sales SET amount = 0",
        "DROP TABLE d1.sales",
        "CREATE TABLE x (a)",
        "ATTACH 'stolen.db' AS other",
        "VACUUM INTO 'copy.db'",
        "PRAGMA database_list",
        "SELECT load_extension('evil')",
        "SELECT 1; DELETE FROM d1.sales",
        "SELECT * FROM d2.other",
        "SELECT nothing FROM d1.sales",
        'SELECT SUM("Amount (USD)") FROM d1.sales',  # SQLite alone would return 0
        "SELECT zeroblob(900000000)",
        "",
    ],
)
def test_only_a_select_on_the_given_files_runs(sql):
    workbook = read_workbook("sales.csv", SALES)
    with pytest.raises(QueryError):
        run_query(sql, {"d1": workbook})
    assert _rows(workbook, "SELECT COUNT(*) FROM d1.sales") == [(3,)]


@pytest.mark.parametrize(
    "sql, rows",
    [
        ('SELECT SUM("amount") AS "The ""total"" `x`" FROM d1."sales"', [(400,)]),
        ("SELECT 'say \"hi\"', 'it''s' -- \"note\"", [('say "hi"', "it's")]),
        ('SELECT /* "a" */ [amount], `name` FROM d1.sales WHERE "name" = \'Ravi\'', [(250, "Ravi")]),
    ],
)
def test_quotes_keep_their_meaning(sql, rows):
    assert _rows(read_workbook("sales.csv", SALES), sql) == rows


def test_an_endless_query_is_stopped(monkeypatch):
    monkeypatch.setattr(tables, "QUERY_TIME_LIMIT_SECONDS", 0.1)
    rows = "".join(f"n,{number}\n" for number in range(3000))
    with pytest.raises(QueryError, match="too long"):
        run_query("SELECT COUNT(*) FROM d1.sales a, d1.sales b, d1.sales c", {"d1": _csv("Name,Amount\n" + rows)})


def test_long_results_are_cut():
    workbook = _csv("Name,Amount\n" + "x,1\n" * 60)
    result = run_query("SELECT * FROM d1.sales", {"d1": workbook})
    assert (len(result.rows), result.is_cut) == (50, True)


# --- choosing files and writing SQL ---


class FakePlanner:
    """Replies with each SQL statement in turn; None is a reply without a tool call."""

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    async def ainvoke(self, messages):
        self.prompts.append(messages[-1].content)
        sql = self.replies.pop(0)
        if isinstance(sql, Exception):
            raise sql
        return SimpleNamespace(tool_calls=[] if sql is None else [{"name": "query", "id": "1", "args": {"sql": sql}}])


@pytest.fixture
def planner(monkeypatch):
    def use(*replies):
        fake = FakePlanner(*replies)
        monkeypatch.setattr(questions, "_get_planner_llm", lambda: fake)
        return fake

    return use


@pytest.fixture
def stored(monkeypatch):
    """Files in S3: name -> (contents, who may read it). Newer ones come later."""
    files, loaded = {}, []

    def add(name, contents=SALES, reader="test-user", tenant="tenant-a"):
        files[f"{tenant}/doc-{len(files)}/{name}"] = (contents, reader)

    def list_files(tenant_id):
        return [
            {"Key": key, "LastModified": NOW + timedelta(minutes=age), "ETag": key}
            for age, key in enumerate(files)
            if key.startswith(f"{tenant_id}/")
        ]

    def load(file):
        loaded.append(file["Key"].rsplit("/", 1)[-1])
        return read_workbook(loaded[-1], files[file["Key"]][0])

    monkeypatch.setattr(questions, "list_tenant_files", list_files)
    monkeypatch.setattr(questions, "load_workbook", load)
    def current_acl(sidecar_key):
        _, owner = files.get(sidecar_key.removesuffix(".metadata.json"), (b"", "test-user"))  # else a chat.FAKE_KB document
        return {"tenant_id": sidecar_key.split("/")[0], "uploaded_by": owner, "shared_with": []}

    monkeypatch.setattr("app.services.retrieval.authorizer._current_acl", current_acl)
    return SimpleNamespace(add=add, loaded=loaded, files=files)


def _query(question="Who sold the most?", document_key=None):
    return asyncio.run(questions.query_spreadsheets(question, _context("test-user"), document_key))


def test_without_spreadsheets_no_model_is_called(stored, planner):
    fake = planner()
    stored.add("report.pdf")
    assert _query() == [] and fake.prompts == []


def test_only_readable_files_reach_the_model(stored, planner):
    stored.add("mine.csv")
    stored.add("salaries.csv", b"Name,Salary\nAsha,999\n", reader="hr")
    stored.add("theirs.csv", tenant="tenant-b")
    fake = planner(None)
    assert _query() == []
    assert stored.loaded == ["mine.csv"]
    assert "mine.csv" in fake.prompts[0] and "alar" not in fake.prompts[0] and "theirs" not in fake.prompts[0]


def test_the_newest_files_are_used(stored, planner):
    for number in range(12):
        stored.add(f"f{number}.csv")
    planner(None)
    _query()
    assert stored.loaded == [f"f{number}.csv" for number in range(11, 1, -1)]


def test_one_unreadable_file_does_not_hide_the_others(stored, planner):
    stored.add("sales.csv")
    stored.add("broken.xlsx", b"broken")
    planner(SUM_SQL)
    assert [chunk.doc_name for chunk in _query()] == ["sales.csv"]


def test_a_failed_query_is_corrected(stored, planner):
    stored.add("sales.csv")
    fake = planner('SELECT "wrong" FROM d1.sales LIMIT', SUM_SQL)
    (evidence,) = _query()
    assert "Error" in fake.prompts[1]
    assert "Ravi | 250" in evidence.text
    assert evidence.metadata["summary"] == "Calculated from 3 rows." and evidence.metadata["sql"] == SUM_SQL


def test_failures_leave_the_documents_to_answer(stored, planner):
    stored.add("sales.csv")
    planner("bad", "bad", "bad", SUM_SQL)
    assert _query() == []
    planner(RuntimeError("provider is down"))
    assert _query() == []


# --- chat ---


def _ask(query="Who sold the most?", **body):
    response = chat.client.post("/chat/query", json={"query": query, **body})
    return chat._parse_sse(response.text)


def _sources(events):
    return next(event["sources"] for event in events if event["type"] == "sources")


@pytest.fixture
def answer_llm(monkeypatch):
    llm = MagicMock()
    llm.astream.side_effect = lambda messages, **_: chat._FakeAstream("Ravi, with 250 [1].")
    monkeypatch.setattr("app.api.chat._get_answer_llm", lambda: llm)
    chat._as_user("tenant-a")
    return llm


def test_the_answer_cites_the_calculation_beside_documents(stored, planner, answer_llm):
    stored.add("sales.csv")
    planner(SUM_SQL)
    calculated, document = _sources(_ask())
    assert (calculated["doc_name"], calculated["sql"], calculated["excerpt"]) == ("sales.csv", SUM_SQL, "Calculated from 3 rows.")
    assert calculated["document_id"] == "doc-0"
    assert (document["doc_name"], document["sql"]) == ("acme-q1-report.pdf", None)
    assert "Ravi | 250" in str(answer_llm.astream.call_args)


def test_a_document_question_is_answered_as_before(stored, planner, answer_llm):
    stored.add("sales.csv")
    planner(None)
    assert [source["doc_name"] for source in _sources(_ask())] == ["acme-q1-report.pdf"]


def test_indexed_rows_of_a_spreadsheet_are_not_evidence(stored, planner, answer_llm, monkeypatch):
    chunk = chat.replace(chat.FAKE_KB["tenant-a"][0], doc_name="sales.csv")
    monkeypatch.setitem(chat.FAKE_KB, "tenant-a", [chunk])
    assert _sources(_ask()) == []


def test_a_picked_spreadsheet_is_not_searched_as_text(stored, planner, answer_llm, monkeypatch):
    stored.add("sales.csv")
    stored.add("other.csv")
    key = next(iter(stored.files))
    monkeypatch.setattr("app.api.chat.find_document_key", lambda *_: key)
    search = MagicMock()
    monkeypatch.setattr("app.api.chat.retrieve_authorized_evidence", search)
    planner(SUM_SQL)
    events = _ask(document_id="11111111-1111-4111-8111-111111111111")
    assert [source["doc_name"] for source in _sources(events)] == ["sales.csv"]
    assert stored.loaded == ["sales.csv"] and not search.called


# --- upload ---


def test_an_unusable_spreadsheet_is_refused_at_upload():
    chat._as_user("tenant-a", is_admin=True)
    response = chat.client.post("/documents/upload", files={"file": ("a.xlsx", b"broken", "application/octet-stream")})
    assert response.status_code == 400 and "couldn't be read" in response.json()["detail"]


def test_a_spreadsheet_is_ready_without_indexing(monkeypatch):
    chat._as_user("tenant-a", is_admin=True)
    files = [{"Key": "tenant-a/11111111-1111-4111-8111-111111111111/sales.csv", "LastModified": NOW}]
    monkeypatch.setattr("app.api.documents._list_tenant_files", lambda _: files)
    monkeypatch.setattr("app.api.documents.get_document_statuses", lambda _: {})
    assert chat.client.get("/documents").json()["documents"][0]["status"] == "ready"


# --- the sample files and their questions ---


def test_sample_questions_match_the_sample_files():
    folder = CORPUS_DIR.parent
    sales = read_workbook("robot-sales-2026.csv", (folder / "tables/robot-sales-2026.csv").read_bytes())
    expenses = read_workbook("travel-expenses-2026.xlsx", (folder / "tables/travel-expenses-2026.xlsx").read_bytes())
    cases = {case["question"]: case["expected"] for case in json.loads((folder / "table_cases.json").read_text("utf-8"))}
    assert _rows(sales, "SELECT SUM(amount_usd) FROM d1.robot_sales_2026") == [
        tuple(cases["What are our total sales for all orders?"])
    ]
    march = "SELECT salesperson, SUM(amount_usd) FROM d1.robot_sales_2026 WHERE order_date LIKE '2026-03%' GROUP BY 1 ORDER BY 2 DESC LIMIT 1"
    assert list(_rows(sales, march)[0]) == cases["Who had the most sales in March 2026, and how much?"]
    over = """SELECT b.employee FROM d1.budget b JOIN d1.expenses e ON e.employee = b.employee
              GROUP BY 1 HAVING SUM(e.amount_usd) > MAX(b.travel_budget_usd)"""
    assert {row[0] for row in _rows(expenses, over)} == set(cases["Who went over their travel budget?"])

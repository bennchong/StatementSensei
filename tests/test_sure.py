import csv
import io
import json
import subprocess
import sys
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from monopoly.pdf import PdfDocument
from monopoly.statements import Transaction
from streamlit.testing.v1 import AppTest

from tests.test_app import create_uploaded_file
from webapp.models import SafetyCheck
from webapp.parsing import parse_document
from webapp.categorization import CategorizerConfiguration, categorize_transactions
from webapp.categorizer_form import create_default_rules
from webapp.sure import SureAccount, SureClient, SureError, send_statement
from webapp.sure_export import get_accounts, get_categories, label_accounts

API_KEY = "secret-key"
STATEMENT = "tests/fixtures/example_statement.pdf"
ACCOUNTS = [
    {"id": "bank-1", "name": "Savings", "currency": "SGD", "account_type": "depository", "subtype": "savings"},
    {"id": "bank-2", "name": "Everyday", "currency": "SGD", "account_type": "depository", "subtype": "checking"},
    {"id": "card-1", "name": "Blue Card", "currency": "SGD", "account_type": "credit_card"},
    {"id": "card-2", "name": "Red Card", "currency": "SGD", "account_type": "credit_card"},
]


CATEGORIES = [{"id": "cat-1", "name": "Groceries"}, {"id": "cat-2", "name": "Dining"}]


class FakeSure(ThreadingHTTPServer):
    """Serves one record per page, and stores the transactions of published imports without their categories."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeSureHandler)
        self.imports = []
        self.transactions = []
        self.import_status = "complete"
        self.override = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}"


class FakeSureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        resource = url.path.removeprefix("/api/v1/")
        if resource.startswith("imports/"):
            self.reply(200, {"data": {"status": self.server.import_status}})
            return
        page = int(parse_qs(url.query)["page"][0])
        records = {
            "accounts": ACCOUNTS,
            "categories": CATEGORIES,
            "transactions": self.server.transactions,
        }[resource]
        self.reply(200, {resource: records[page - 1 : page], "pagination": {"total_pages": len(records)}})

    def do_PATCH(self):
        category_id = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["transaction"]["category_id"]
        transaction = self.server.transactions[int(self.path.split("/")[-1])]
        transaction["category"] = {"id": category_id}
        self.reply(200, transaction)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.imports.append(payload)
        rows = list(csv.DictReader(io.StringIO(payload["raw_file_content"])))
        rows_count = len(rows)
        if payload["publish"] == "true":
            for row in rows:
                self.server.transactions.append(
                    {
                        "id": str(len(self.server.transactions)),
                        "date": row["date"],
                        "name": row["name"],
                        "amount_decimal": str(-float(row["amount"])),
                        "category": None,
                    }
                )
        # like Sure, only the string "true" publishes
        status = "importing" if payload["publish"] == "true" else "pending"
        self.reply(201, {"data": {"id": "import-1", "status": status, "stats": {"rows_count": rows_count}}})

    def reply(self, status, body):
        headers = {}
        if self.headers["X-Api-Key"] != API_KEY:
            status, body = 401, {"error": "unauthorized", "message": "nope"}
        elif self.server.override:
            status, body, headers = self.server.override
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body.encode() if isinstance(body, str) else json.dumps(body).encode())

    def log_message(self, *args):
        pass


@pytest.fixture()
def sure():
    server = FakeSure()
    Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture()
def client(sure):
    return SureClient(sure.url + "/", API_KEY)


@pytest.fixture()
def statement():
    return parse_document(PdfDocument(file_path=Path(STATEMENT)))


def test_previous_balance_is_separated(statement):
    assert [tx.description for tx in statement.previous_balances] == ["LAST MONTH'S BALANCE"]
    assert statement.new_transactions == statement.transactions[1:]


def test_list_accounts_reads_every_page(client):
    assert [account.id for account in client.list_accounts()] == ["bank-1", "bank-2", "card-1", "card-2"]


def test_send_statement(sure, client, statement):
    result = send_statement(client, statement, "card-1", publish=True)

    (payload,) = sure.imports
    rows = list(csv.DictReader(io.StringIO(payload["raw_file_content"])))
    assert rows[0] == {"date": "2023-07-02", "name": "PAYMENT BY INTERNET", "amount": "412.16"}
    assert rows[1]["amount"] == "-4.20"
    assert "LAST MONTH'S BALANCE" not in payload["raw_file_content"]
    assert payload["account_id"] == "card-1"
    assert payload["signage_convention"] == "inflows_positive"
    assert payload["publish"] == "true"  # Sure ignores a JSON boolean
    assert result.rows_count == len(statement.new_transactions)
    assert result.published


def test_failed_safety_check_is_not_published_by_default(sure, client, statement):
    statement.metadata.safety_check = SafetyCheck.FAILED
    result = send_statement(client, statement, "card-1", publish=True)
    assert sure.imports[0]["publish"] == "false"
    assert not result.published


def test_failed_safety_check_can_be_published(sure, client, statement):
    statement.metadata.safety_check = SafetyCheck.FAILED
    assert send_statement(client, statement, "card-1", publish=True, publish_failed_checks=True).published
    assert not send_statement(client, statement, "card-1", publish_failed_checks=True).published


def test_import_left_as_draft_by_sure_is_not_reported_as_published(sure, client, statement):
    rows_count = len(statement.new_transactions)
    sure.override = (201, {"data": {"id": "a", "status": "pending", "stats": {"rows_count": rows_count}}}, {})
    assert not send_statement(client, statement, "card-1", publish=True).published


def test_statement_with_only_previous_balance(sure, client, statement):
    statement.transactions = statement.previous_balances
    with pytest.raises(SureError, match="no transactions"):
        send_statement(client, statement, "card-1")
    assert not sure.imports


def test_categories_of_a_draft_are_sent_with_the_import(sure, client, statement):
    count = len(statement.transactions)
    statement.categories = ["Dining", "Groceries", "Not in Sure", *["Uncategorized"] * (count - 3)]
    result = send_statement(client, statement, "card-1")

    (payload,) = sure.imports
    rows = list(csv.DictReader(io.StringIO(payload["raw_file_content"])))
    # the first one belongs to the previous balance, which isn't sent
    assert [row["category"] for row in rows[:3]] == ["Groceries", "", ""]
    assert payload["category_col_label"] == "category"
    assert result.categories_count == 1


def test_categories_are_set_after_publishing(sure, client, statement):
    statement.categories = ["Uncategorized", "Groceries", "Dining", *["Uncategorized"] * 50]
    # the same transaction in another import, that was already categorized
    first = statement.new_transactions[0]
    sure.transactions.append(
        {
            "id": "0",
            "date": first.date,
            "name": first.description,
            "amount_decimal": str(-first.amount),
            "category": {"id": "cat-9"},
        }
    )
    result = send_statement(client, statement, "card-1", publish=True)

    assert (result.published, result.categories_count, result.categories_error) == (True, 2, "")
    assert [tx["category"] and tx["category"]["id"] for tx in sure.transactions[:4]] == [
        "cat-9",
        "cat-1",
        "cat-2",
        None,
    ]


def test_failed_import_is_reported_without_losing_the_result(sure, client, statement):
    statement.categories = ["Groceries"] * len(statement.transactions)
    sure.import_status = "failed"
    result = send_statement(client, statement, "card-1", publish=True)
    assert result.published
    assert "status: failed" in result.categories_error


def test_default_rules_use_the_names_in_sure():
    rules = create_default_rules(["groceries", "Rent"])
    assert list(rules) == ["groceries"]


def test_ai_categorizers_pick_from_the_categories_in_sure():
    configuration = CategorizerConfiguration(name="gemini", rules=(), categories=("Rent", "Dining"))
    with patch("webapp.categorization.GeminiCategorizer") as categorizer:
        categorizer.return_value.categorize.return_value = []
        categorizer.return_value.name = "gemini"
        categorize_transactions([], configuration=configuration)
    categorizer.assert_called_once_with(categories=["Rent", "Dining"])


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ((422, {"message": "Import could not be created", "errors": ["Account not found"]}, {}), "Account not found"),
        ((500, "<html>", {}), "500"),
        ((200, "<html>", {}), "did not respond like a Sure server"),
        ((301, {}, {"Location": "https://elsewhere"}), "redirected to https://elsewhere"),
        ((201, {"data": {"id": "import-1", "stats": {"rows_count": 0}}}, {}), "only read 0 of"),
    ],
)
def test_errors(sure, client, statement, override, message):
    sure.override = override
    with pytest.raises(SureError, match=message):
        send_statement(client, statement, "card-1")


def test_wrong_api_key(sure):
    with pytest.raises(SureError, match="SURE_API_KEY"):
        SureClient(sure.url, "wrong").list_accounts()


def test_unreachable():
    with pytest.raises(SureError, match="Could not connect"):
        SureClient("http://127.0.0.1:1", API_KEY).list_accounts()


def test_scripts_do_not_need_streamlit():
    code = "import sys, webapp.parsing, webapp.sure; sys.exit('streamlit' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


@pytest.mark.parametrize(
    ("account_type", "subtype", "expected"),
    [
        ("depository", "checking", True),
        ("depository", None, True),
        ("depository", "savings", False),
        ("credit_card", None, False),
    ],
)
def test_is_checking(account_type, subtype, expected):
    account = SureAccount(id="a", name="A", currency="SGD", account_type=account_type, subtype=subtype)
    assert account.is_checking is expected


def test_accounts_with_the_same_name_get_different_labels():
    cards = [SureAccount(id=id_, name="Visa", currency="SGD", account_type="credit_card") for id_ in ("a", "b")]
    assert label_accounts(cards) == {
        "Visa (credit card, SGD) - a": cards[0],
        "Visa (credit card, SGD) - b": cards[1],
    }


def run_app():
    from webapp.app import app

    app()


@pytest.fixture()
def app_test(monkeypatch, sure):
    get_accounts.clear()
    get_categories.clear()
    monkeypatch.setenv("SURE_URL", sure.url)
    monkeypatch.setenv("SURE_API_KEY", API_KEY)
    files = [create_uploaded_file("example_statement.pdf")]
    with patch("webapp.app.get_files", return_value=files):
        yield AppTest.from_function(run_app, default_timeout=60)


def test_app_sends_to_picked_card(sure, app_test):
    app_test.run()
    assert not app_test.exception
    assert app_test.selectbox[1].options == [
        "Blue Card (credit card, SGD)",
        "Red Card (credit card, SGD)",
        "Everyday (checking, SGD)",
    ]

    # nothing is sent until an account is picked
    app_test.button[0].click().run()
    assert not sure.imports

    app_test.selectbox[1].select_index(1)
    app_test.button[0].click().run()
    assert sure.imports[0]["account_id"] == "card-2"
    assert sure.imports[0]["publish"] == "false"
    assert "as a draft" in app_test.success[0].value

    # sending the same statement to the same card again would create a second draft
    app_test.button[0].click().run()
    assert len(sure.imports) == 1


def test_app_sends_debit_statement_to_checking_account(sure, app_test, statement):
    statement.metadata.statement_type = "debit"
    statement.previous_balance_count = 0
    statement.transactions = [
        Transaction(description="SALARY", amount="1,500.00", transaction_date="2023-07-02", polarity="CR"),
        Transaction(description="ATM", amount="50.00", transaction_date="2023-07-03", polarity="DR"),
    ]
    with patch("webapp.app.process_files", return_value=[statement]):
        app_test.run()
        assert not app_test.exception
        # checking accounts come first for bank account statements
        assert app_test.selectbox[1].options[0] == "Everyday (checking, SGD)"

        app_test.selectbox[1].select_index(0)
        app_test.checkbox[0].check()
        app_test.button[0].click().run()

    (payload,) = sure.imports
    assert payload["account_id"] == "bank-2"
    assert payload["publish"] == "true"
    rows = list(csv.DictReader(io.StringIO(payload["raw_file_content"])))
    assert [row["amount"] for row in rows] == ["1500.00", "-50.00"]
    assert "Sure is importing them now" in app_test.success[0].value


@pytest.fixture()
def three_statements(statement):
    statements = []
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        copy = deepcopy(statement)
        copy.metadata.file_name = name
        copy.transactions[-1].description = name  # identical statements are only sent once
        statements.append(copy)
    with patch("webapp.app.process_files", return_value=statements):
        yield statements


def test_app_sends_every_statement_to_one_account(sure, app_test, three_statements):
    app_test.run()
    assert not app_test.exception
    assert app_test.selectbox[1].label == "Account for all 3 statements"

    app_test.selectbox[1].select_index(1)
    app_test.button[0].click().run()
    assert [payload["account_id"] for payload in sure.imports] == ["card-2"] * 3
    assert len(app_test.success) == 3


def test_app_overrides_the_account_for_some_statements(sure, app_test, three_statements):
    app_test.run()
    app_test.selectbox[1].select("Red Card (credit card, SGD)")
    app_test.selectbox[2].select("Don't send")
    app_test.selectbox[3].select("Everyday (checking, SGD)")
    app_test.button[0].click().run()
    assert not app_test.exception
    assert [payload["account_id"] for payload in sure.imports] == ["bank-2", "card-2"]
    assert "b.pdf" in sure.imports[0]["raw_file_content"]


def test_app_imports_failed_checks_only_when_asked(sure, app_test, three_statements):
    three_statements[0].metadata.safety_check = SafetyCheck.FAILED
    app_test.run()
    app_test.selectbox[1].select_index(0)
    app_test.checkbox[0].check()
    app_test.button[0].click().run()
    assert [payload["publish"] for payload in sure.imports] == ["false", "true", "true"]
    assert "as a draft because it failed the safety check" in app_test.success[0].value

    app_test.selectbox[1].select_index(1)
    app_test.checkbox[1].check()
    app_test.button[0].click().run()
    assert not app_test.exception
    assert [payload["publish"] for payload in sure.imports[3:]] == ["true"] * 3


def test_app_hides_sure_when_not_configured(monkeypatch, app_test):
    monkeypatch.setenv("SURE_API_KEY", "")
    app_test.run()
    assert not app_test.exception
    assert [box.label for box in app_test.selectbox] == ["Categorizer"]

import datetime
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest
from monopoly.pdf import PdfDocument
from streamlit.testing.v1 import AppTest

from webapp.editor import apply_edits, create_table, file_keys
from webapp.parsing import parse_document


@pytest.fixture(scope="module")
def parsed():
    return parse_document(PdfDocument(file_path=Path("tests/fixtures/example_statement.pdf")))


@pytest.fixture()
def files(parsed):
    first, second = deepcopy(parsed), deepcopy(parsed)
    second.metadata.file_name = "second.pdf"
    return [first, second]


def test_no_edits_changes_nothing(files):
    assert apply_edits(files, create_table(files)) == files


def test_edits_and_removals_reach_the_right_file(files):
    original = deepcopy(files)
    size = len(files[0].transactions)
    table = create_table(files).drop(index=[1, size])  # a transaction, and the second file's previous balance
    table.loc[size + 1, ["description", "amount"]] = ["EDITED", -1.5]
    table.loc[size + 1, "date"] = datetime.date(2024, 2, 3)

    first, second = apply_edits(files, table)

    assert first.transactions == files[0].transactions[:1] + files[0].transactions[2:]
    assert first.previous_balances == files[0].previous_balances
    assert len(second.transactions) == size - 1
    assert second.previous_balances == []
    edited = second.new_transactions[0]
    assert (edited.date, edited.description, edited.amount) == ("2024-02-03", "EDITED", -1.5)
    assert files == original


def test_same_file_uploaded_twice_gets_different_keys(parsed):
    assert len(set(file_keys([parsed, parsed]))) == 2


def run_app():
    from webapp.app import app

    app()


def run_with_editor(files, editor):
    app_test = AppTest.from_function(run_app, default_timeout=60)
    with (
        patch("webapp.app.get_files", return_value=["file"]),
        patch("webapp.app.process_files", return_value=files),
        patch("webapp.editor.st.data_editor", side_effect=lambda table, **_: editor(table)),
    ):
        app_test.run()
    assert not app_test.exception
    return app_test


def test_app_uses_edited_transactions(files):
    app_test = run_with_editor(files, lambda table: table.drop(index=0))
    assert len(app_test.session_state["df"]) == sum(len(file.transactions) for file in files) - 1
    assert "Undo all edits" in [button.label for button in app_test.button]


def test_app_with_every_row_removed(files):
    app_test = run_with_editor(files, lambda table: table.iloc[:0])
    assert app_test.session_state["df"].empty
    assert "Total Balance: $0.00" in [markdown.value for markdown in app_test.markdown]


def test_undo_is_hidden_without_edits(files):
    app_test = run_with_editor(files, lambda table: table)
    assert "Undo all edits" not in [button.label for button in app_test.button]

import datetime
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest
from monopoly.pdf import PdfDocument
from streamlit.testing.v1 import AppTest

from webapp.editor import apply_edits, apply_to_table, create_table, file_keys, find_edits
from webapp.parsing import parse_document


@pytest.fixture(scope="module")
def parsed():
    return parse_document(PdfDocument(file_path=Path("tests/fixtures/example_statement.pdf")))


@pytest.fixture()
def files(parsed):
    first, second = deepcopy(parsed), deepcopy(parsed)
    for file in (first, second):
        file.categories = ["Uncategorized"] * len(file.transactions)
    second.metadata.file_name = "second.pdf"
    return [first, second]


def edit(files, table):
    keys = file_keys(files)
    all_edits = find_edits(create_table(files, keys), table)
    return [apply_edits(file, all_edits[key]) for key, file in zip(keys, files)]


def test_no_edits_changes_nothing(files):
    assert edit(files, create_table(files, file_keys(files))) == files


def test_edits_and_removals_reach_the_right_file(files):
    original = deepcopy(files)
    size = len(files[0].transactions)
    table = create_table(files, file_keys(files)).drop(
        index=[1, size]
    )  # a transaction, and the second file's previous balance
    table.loc[size + 1, ["description", "amount", "category"]] = ["EDITED", -1.5, "Dining"]
    table.loc[size + 1, "date"] = datetime.date(2024, 2, 3)

    first, second = edit(files, table)

    assert first.transactions == files[0].transactions[:1] + files[0].transactions[2:]
    assert first.previous_balances == files[0].previous_balances
    assert len(second.transactions) == size - 1
    assert second.previous_balances == []
    edited = second.new_transactions[0]
    assert (edited.date, edited.description, edited.amount) == ("2024-02-03", "EDITED", -1.5)
    assert second.new_categories[:2] == ["Dining", "Uncategorized"]
    assert files == original


def test_edits_are_kept_when_the_categorizer_changes(files):
    keys = file_keys(files)
    original = create_table(files, keys)
    table = original.drop(index=1)
    table.loc[2, "category"] = "Dining"
    all_edits = find_edits(original, table)

    files[0].categories = ["Shopping"] * len(files[0].transactions)
    assert file_keys(files) == keys
    recategorized = create_table(files, keys)
    shown = apply_to_table(recategorized, all_edits)

    assert 1 not in shown.index
    assert list(shown["category"][:3]) == ["Shopping", "Dining", "Shopping"]
    assert find_edits(recategorized, shown) == all_edits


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

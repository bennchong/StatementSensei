import hashlib
from collections import Counter
from copy import copy
from dataclasses import replace

import pandas as pd
import streamlit as st

from webapp.categorizer.constants import DEFAULT_CATEGORY
from webapp.models import ProcessedFile
from webapp.sure import to_csv

EDITABLE_COLUMNS = ["date", "description", "amount", "category"]

# The user's changes to a file: the new values of each changed transaction by its position, or None if it was removed
Edits = dict[int, dict | None]


def edit_transactions(files: list[ProcessedFile], categories: list[str]) -> list[ProcessedFile]:
    """
    Show an editable table of transactions, and return the files with the user's edits applied.

    The files passed in are never changed, so that the edits can be undone.
    """
    keys = file_keys(files)
    all_edits: dict[str, Edits] = st.session_state.setdefault("edits", {})
    original = create_table(files, keys)

    # Streamlit tracks edits relative to the table that it was first given, so keep passing the same table
    # until the transactions change, or the widget's state is lost (e.g. by visiting another page)
    source = st.session_state.get("editor_source")
    if source is None or not source.equals(original) or editor_key() not in st.session_state:
        st.session_state["editor_source"] = original
        st.session_state["editor_table"] = apply_to_table(original, all_edits)
        st.session_state["editor_version"] = st.session_state.get("editor_version", 0) + 1

    st.caption("Double-click a cell to edit it. To remove rows, select them on the left, then press the bin icon.")
    table = st.data_editor(
        st.session_state["editor_table"],
        key=editor_key(),
        num_rows="delete",
        hide_index=True,
        width="stretch",
        disabled=["bank"],
        column_order=["date", "description", "amount", "bank", "category"],
        column_config={
            "date": st.column_config.DateColumn("Date", required=True),
            "description": st.column_config.TextColumn("Description", required=True),
            "amount": st.column_config.NumberColumn("Amount", required=True, format="%.2f", step=0.01),
            "bank": st.column_config.TextColumn("Bank"),
            "category": st.column_config.SelectboxColumn(
                "Category",
                options=list(dict.fromkeys([DEFAULT_CATEGORY, *categories, *original["category"]])),
                required=True,
            ),
        },
    )
    all_edits.update(find_edits(original, table))

    if any(all_edits[key] for key in keys):
        st.button("Undo all edits", on_click=undo_edits, args=[keys])
    return [apply_edits(file, all_edits[key]) for key, file in zip(keys, files, strict=True)]


def editor_key() -> str:
    return f"transactions_{st.session_state.get('editor_version', 0)}"


def undo_edits(keys: list[str]) -> None:
    for key in keys:
        st.session_state["edits"].pop(key, None)
    st.session_state.pop("editor_source", None)


def file_keys(files: list[ProcessedFile]) -> list[str]:
    """
    Identify files by name and content, numbering the ones that were uploaded more than once.

    Categories are left out, so that edits are kept when the categorizer changes.
    """
    seen = Counter()
    keys = []
    for file in files:
        content = f"{file.metadata.file_name}\n{to_csv(file.transactions)}"
        digest = hashlib.sha256(content.encode()).hexdigest()
        keys.append(f"{digest}_{seen[digest]}")
        seen[digest] += 1
    return keys


def create_table(files: list[ProcessedFile], keys: list[str]) -> pd.DataFrame:
    """Create a table with a row for each transaction. The file and position columns aren't shown to the user."""
    table = pd.DataFrame(
        [
            (key, position, tx.date, tx.description, tx.amount, file.metadata.bank_name, category)
            for key, file in zip(keys, files, strict=True)
            for position, (tx, category) in enumerate(
                zip(file, file.categories or [DEFAULT_CATEGORY] * len(file.transactions), strict=True)
            )
        ],
        columns=["file", "position", "date", "description", "amount", "bank", "category"],
    )
    table["date"] = pd.to_datetime(table["date"]).dt.date
    return table.astype({"amount": float})


def apply_to_table(table: pd.DataFrame, all_edits: dict[str, Edits]) -> pd.DataFrame:
    table = table.copy()
    removed = []
    for row in table.itertuples():
        edits = all_edits.get(row.file, {})
        if row.position not in edits:
            continue
        changes = edits[row.position]
        if changes is None:
            removed.append(row.Index)
            continue
        for column, value in changes.items():
            table.at[row.Index, column] = value  # noqa: PD008 (loc can't set dates)
    return table.drop(index=removed)


def find_edits(original: pd.DataFrame, table: pd.DataFrame) -> dict[str, Edits]:
    """Compare the table to the original, which has the same index apart from removed rows."""
    all_edits: dict[str, Edits] = {key: {} for key in original["file"]}
    rows = {row.Index: row for row in table.itertuples()}
    for old in original.itertuples():
        new = rows.get(old.Index)
        if new is None:
            all_edits[old.file][old.position] = None
            continue
        changes = {
            column: getattr(new, column) for column in EDITABLE_COLUMNS if getattr(new, column) != getattr(old, column)
        }
        if changes:
            all_edits[old.file][old.position] = changes
    return all_edits


def apply_edits(file: ProcessedFile, edits: Edits) -> ProcessedFile:
    """Copy the file, with the edits applied."""
    kept = [position for position in range(len(file.transactions)) if edits.get(position, {}) is not None]
    transactions = []
    categories = []
    for position in kept:
        changes = edits.get(position, {})
        transaction = copy(file.transactions[position])
        if "date" in changes:
            transaction.date = pd.Timestamp(changes["date"]).date().isoformat()
        transaction.description = changes.get("description", transaction.description)
        transaction.amount = float(changes.get("amount", transaction.amount))
        transactions.append(transaction)
        original_category = file.categories[position] if file.categories else DEFAULT_CATEGORY
        categories.append(changes.get("category", original_category))
    return replace(
        file,
        transactions=transactions,
        categories=categories,
        previous_balance_count=sum(position < file.previous_balance_count for position in kept),
    )

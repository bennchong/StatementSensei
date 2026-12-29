import hashlib
from collections import Counter
from copy import copy
from dataclasses import replace

import pandas as pd
import streamlit as st

from webapp.models import ProcessedFile
from webapp.sure import to_csv


def edit_transactions(files: list[ProcessedFile]) -> list[ProcessedFile]:
    """
    Show an editable table of transactions, and return the files with the user's edits applied.

    The files passed in are never changed, so that the edits can be undone.
    """
    keys = file_keys(files)
    edits: dict[str, ProcessedFile] = st.session_state.setdefault("edits", {})

    # Streamlit tracks edits relative to the table that it was first given, so keep passing the same
    # table until the uploads change, or the widget's state is lost (e.g. by visiting another page)
    if st.session_state.get("editor_files") != keys or editor_key() not in st.session_state:
        st.session_state["editor_files"] = keys
        st.session_state["editor_base"] = [edits.get(key, file) for key, file in zip(keys, files, strict=True)]
        st.session_state["editor_version"] = st.session_state.get("editor_version", 0) + 1
    base: list[ProcessedFile] = st.session_state["editor_base"]

    st.caption("Double-click a cell to edit it. To remove rows, select them on the left, then press the bin icon.")
    table = st.data_editor(
        create_table(base),
        key=editor_key(),
        num_rows="delete",
        hide_index=True,
        width="stretch",
        disabled=["bank"],
        column_config={
            "date": st.column_config.DateColumn("Date", required=True),
            "description": st.column_config.TextColumn("Description", required=True),
            "amount": st.column_config.NumberColumn("Amount", required=True, format="%.2f", step=0.01),
            "bank": st.column_config.TextColumn("Bank"),
        },
    )
    edited = apply_edits(base, table)
    edits.update(zip(keys, edited, strict=True))

    if any(new.transactions != old.transactions for new, old in zip(edited, files, strict=True)):
        st.button("Undo all edits", on_click=undo_edits, args=[keys])
    return edited


def editor_key() -> str:
    return f"transactions_{st.session_state.get('editor_version', 0)}"


def undo_edits(keys: list[str]) -> None:
    for key in keys:
        st.session_state["edits"].pop(key, None)
    st.session_state.pop("editor_files", None)


def file_keys(files: list[ProcessedFile]) -> list[str]:
    """Identify files by name and content, numbering the ones that were uploaded more than once."""
    seen = Counter()
    keys = []
    for file in files:
        content = f"{file.metadata.file_name}\n{to_csv(file.transactions)}"
        digest = hashlib.sha256(content.encode()).hexdigest()
        keys.append(f"{digest}_{seen[digest]}")
        seen[digest] += 1
    return keys


def create_table(files: list[ProcessedFile]) -> pd.DataFrame:
    """Create a table with a row for each transaction, numbered in order across all files."""
    table = pd.DataFrame(
        [(tx.date, tx.description, tx.amount, file.metadata.bank_name) for file in files for tx in file],
        columns=["date", "description", "amount", "bank"],
    )
    table["date"] = pd.to_datetime(table["date"]).dt.date
    return table.astype({"amount": float})


def apply_edits(files: list[ProcessedFile], table: pd.DataFrame) -> list[ProcessedFile]:
    """Copy the files, with the transactions as they are in the table. Rows missing from the table are removed."""
    rows = {row.Index: row for row in table.itertuples()}
    edited_files = []
    position = 0
    for file in files:
        transactions = []
        previous_balance_count = 0
        for index, original in enumerate(file.transactions):
            row = rows.get(position)
            position += 1
            if row is None:
                continue
            transaction = copy(original)
            transaction.date = pd.Timestamp(row.date).date().isoformat()
            transaction.description = row.description
            transaction.amount = float(row.amount)
            transactions.append(transaction)
            previous_balance_count += index < file.previous_balance_count
        edited_files.append(replace(file, transactions=transactions, previous_balance_count=previous_balance_count))
    return edited_files

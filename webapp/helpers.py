# pylint: disable=unsubscriptable-object

import pandas as pd
import streamlit as st
from monopoly.pdf import MissingOCRError, PdfDocument

from webapp.categorizer.constants import DEFAULT_CATEGORY
from webapp.models import ProcessedFile, SafetyCheck, TransactionMetadata
from webapp.parsing import add_ocr_layer, parse_document


def parse_bank_statement(document: PdfDocument, password: str | None = None) -> ProcessedFile:
    try:
        file = parse_document(document, password)
    except MissingOCRError:
        file_name = document.name
        st.info(f"No text found - {file_name}. Attempting to apply OCR.")
        with st.spinner(f"Adding OCR layer for {file_name}"):
            file = parse_document(add_ocr_layer(document), password)
        file.metadata.file_name = file_name

    show_parsing_warnings(file.metadata)
    return file


def show_parsing_warnings(metadata: TransactionMetadata) -> None:
    if metadata.safety_check is SafetyCheck.FAILED:
        st.error(
            f"Safety check failed for {metadata.file_name}, transactions are incorrect or missing",
            icon="❗",
        )
    if metadata.safety_check is SafetyCheck.UNSUPPORTED:
        st.warning(
            f"{metadata.bank_name} {metadata.statement_type} statements have no safety check, "
            "please review your transactions and proceed with caution",
            icon="⚠️",
        )

    if metadata.bank_name == "GenericBank":
        st.warning("Unrecognized bank - using generic parser", icon="⚠️")


def create_df(processed_files: list[ProcessedFile]) -> pd.DataFrame:
    dataframes = []
    for file in processed_files:
        # every row may have been removed
        if not file.transactions:
            continue
        df = pd.DataFrame(file)
        df["date"] = pd.to_datetime(df["date"]).dt.date
        df["bank"] = file.metadata.bank_name
        df["category"] = file.categories or DEFAULT_CATEGORY

        df = df.drop(columns="polarity")
        dataframes.append(df)

    if dataframes:
        concat_df = pd.concat(dataframes)
    else:
        concat_df = pd.DataFrame(columns=["description", "amount", "date", "bank", "category"]).astype(
            {"amount": float}
        )
    st.session_state["df"] = concat_df
    return concat_df


def format_df(df: pd.DataFrame) -> pd.DataFrame:
    desired_order = ["date", "description", "amount", "bank", "category"]
    columns_to_use = [col for col in desired_order if col in df.columns]
    df = df[columns_to_use]
    df.columns = [col.title() for col in df.columns]
    return df


def show_df(df: pd.DataFrame) -> None:
    st.dataframe(
        format_df(df).style.format({"Amount": "{:,.2f}"}),
        width="stretch",
        hide_index=True,
    )
    show_summary(df)


def show_summary(df: pd.DataFrame) -> None:
    """Show the total and download button that go below the transactions."""
    df = format_df(df)
    total_balance = df["Amount"].sum()
    st.write(f"Total Balance: ${total_balance:,.2f}")
    csv = df.to_csv(index=False).encode("utf-8")
    st.download_button(
        label="Download CSV",
        data=csv,
        mime="text/csv",
    )

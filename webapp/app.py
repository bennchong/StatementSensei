from dataclasses import replace

import pandas as pd
import streamlit as st
from monopoly.pdf import MissingPasswordError, PdfDocument
from streamlit.runtime.uploaded_file_manager import UploadedFile

from webapp.categorization import CategorizationError, CategorizerConfiguration, categorize_transactions
from webapp.categorizer_form import CATEGORIZER_LABELS, get_categorizer_configuration
from webapp.constants import APP_DESCRIPTION
from webapp.editor import edit_transactions
from webapp.helpers import create_df, parse_bank_statement, show_df, show_summary
from webapp.logo import logo
from webapp.models import ProcessedFile
from webapp.sure_export import show_sure_export

# number of files that need to be added before progress bar appears
PBAR_MIN_FILES = 4


def app() -> pd.DataFrame:
    st.set_page_config(page_title="Statement Sensei", layout="wide")
    st.image(logo, width=450)
    st.markdown(APP_DESCRIPTION)

    configuration = get_categorizer_configuration()
    files = get_files()

    df = None
    if "df" in st.session_state:
        df = st.session_state["df"]

    processed_files = None
    if files and configuration:
        processed_files = process_files(files, configuration)

    if processed_files:
        processed_files = edit_transactions(processed_files, configuration.permitted_categories())
        df = create_df(processed_files)
        show_summary(df)
        show_sure_export(processed_files)
    elif df is not None:
        show_df(df)

    return df


def process_files(
    uploaded_files: list[UploadedFile], configuration: CategorizerConfiguration
) -> list[ProcessedFile] | None:
    num_files = len(uploaded_files)
    show_pbar = num_files > PBAR_MIN_FILES

    pbar = st.progress(0, text="Processing PDFs") if show_pbar else None

    processed_files = []
    for i, file in enumerate(uploaded_files):
        if pbar:
            pbar.progress(i / num_files, text=f"Processing {file.name}")

        file_bytes = file.getvalue()
        document = PdfDocument(file_bytes=file_bytes)
        document._name = file.name

        # attempt to use passwords stored in environment to unlock
        # if no passwords in environment, then ask user for password
        if document.is_encrypted:  # pylint: disable=no-member
            try:
                document = document.unlock_document()

            except MissingPasswordError:
                document = handle_encrypted_document(document)

        if document:
            try:
                processed_files.append(handle_file(document, configuration))
            except CategorizationError as error:
                st.error(str(error), icon="❗")

    if pbar:
        pbar.empty()

    return processed_files


def handle_file(document: PdfDocument, configuration: CategorizerConfiguration) -> ProcessedFile:
    document_id = document.xref_get_key(-1, "ID")[-1]
    uuid = document.name + document_id
    if uuid not in st.session_state:
        st.session_state[uuid] = parse_bank_statement(document)

    # cached separately, so that changing the categorizer doesn't parse the statement again
    categorized_uuid = f"{uuid}:{configuration.cache_signature()}"
    if categorized_uuid not in st.session_state:
        try:
            st.session_state[categorized_uuid] = categorize_file(st.session_state[uuid], configuration)
        except CategorizationError as error:
            # don't repeat the request each time the page updates, since it can be slow or cost money
            st.session_state[categorized_uuid] = error

    result = st.session_state[categorized_uuid]
    if isinstance(result, CategorizationError):
        st.button("Try again", key=f"retry_{categorized_uuid}", on_click=st.session_state.pop, args=[categorized_uuid])
        raise result
    return result


def categorize_file(file: ProcessedFile, configuration: CategorizerConfiguration) -> ProcessedFile:
    try:
        with st.spinner(f"Categorizing {file.metadata.file_name}"):
            result = categorize_transactions(file.transactions, configuration=configuration)
    except (ImportError, ValueError) as error:
        msg = f"{CATEGORIZER_LABELS[configuration.name]} categorization failed: {error}"
        raise CategorizationError(msg) from error
    return replace(
        file,
        categories=result.categories,
        metadata=replace(file.metadata, categorizer=result.categorizer),
    )


def handle_encrypted_document(document: PdfDocument) -> PdfDocument | None:
    passwords: list[str] = st.session_state.setdefault("pdf_passwords", [])

    # Try existing passwords first
    for password in passwords:
        document.authenticate(password)
        if not document.is_encrypted:  # pylint: disable=no-member
            return document

    # Prompt user for password if none of the existing passwords work
    password_container = st.empty()
    password = password_container.text_input(
        label="Password",
        type="password",
        placeholder=f"Enter password for {document.name}",
        key=document.name,
    )

    if not password:
        return None

    document.authenticate(password)

    if not document.is_encrypted:  # pylint: disable=no-member
        passwords.append(password)
        password_container.empty()
        return document

    st.error("Wrong password. Please try again.")
    return None


def get_files() -> list[UploadedFile]:
    return st.file_uploader(
        label="Upload a bank statement",
        type="pdf",
        label_visibility="hidden",
        accept_multiple_files=True,
    )


if __name__ == "__main__":
    app()

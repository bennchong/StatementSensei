import hashlib
from collections import Counter

import streamlit as st

from webapp.models import ProcessedFile, SafetyCheck
from webapp.sure import SureAccount, SureClient, SureError, SureSettings, send_statement, to_csv

DONT_SEND = "Don't send"


def show_sure_export(files: list[ProcessedFile]) -> None:
    """Show a form that sends each statement to a credit card or checking account in Sure, if Sure is configured."""
    settings = SureSettings()
    if not settings.is_configured:
        return

    client = SureClient.from_settings(settings)
    st.subheader("Send to Sure")
    try:
        accounts = get_accounts(client, client.url)
    except SureError as err:
        st.error(str(err))
        return

    if not accounts:
        st.info("No credit card or checking accounts found in Sure. Add one there first, then reload this page.")
        return

    with st.form("sure_export"):
        choices = pick_accounts(files, accounts)
        publish = st.checkbox(
            "Import immediately",
            help="Otherwise, the transactions are sent as a draft for you to review and publish in Sure.",
        )
        failed_count = sum(file.metadata.safety_check is SafetyCheck.FAILED for file in files)
        publish_failed_checks = failed_count > 0 and st.checkbox(
            f"Also import the {failed_count} that failed the safety check",
            help="Their totals don't match the PDF, so transactions may be missing or wrong. "
            "Only applies together with “Import immediately”.",
        )
        submitted = st.form_submit_button("Send to Sure")

    if not submitted:
        return

    chosen = [(file, account) for file, account in zip(files, choices, strict=True) if account]
    if not chosen:
        st.warning("Pick an account for at least one statement")
    for file, account in chosen:
        send_file(client, file, account, publish=publish, publish_failed_checks=publish_failed_checks)


@st.cache_data(ttl=60, show_spinner="Loading accounts from Sure")
def get_accounts(_client: SureClient, url: str) -> list[SureAccount]:  # noqa: ARG001 (url is the cache key)
    return [account for account in _client.list_accounts() if account.is_credit_card or account.is_checking]


@st.cache_data(ttl=60, show_spinner="Loading categories from Sure")
def get_categories(_client: SureClient, url: str) -> tuple[list[str], str]:  # noqa: ARG001 (url is the cache key)
    """Return the names of the categories in Sure, and an error if they could not be loaded."""
    try:
        return [category.name for category in _client.list_categories()], ""
    except SureError as err:
        return [], str(err)


def get_sure_categories() -> list[str]:
    """Return the names of the categories in Sure, or nothing if Sure isn't configured or available."""
    settings = SureSettings()
    if not settings.is_configured:
        return []
    client = SureClient.from_settings(settings)
    categories, error = get_categories(client, client.url)
    if error:
        st.warning(f"Using the default categories, since the ones in Sure could not be loaded. {error}", icon="⚠️")
    return categories


def label_accounts(accounts: list[SureAccount]) -> dict[str, SureAccount]:
    """Give each account a unique label, since streamlit can't tell apart options with the same label."""
    names = [
        f"{account.name} ({'checking' if account.is_checking else 'credit card'}, {account.currency})"
        for account in accounts
    ]
    counts = Counter(names)
    return {
        name if counts[name] == 1 else f"{name} - {account.id}": account
        for name, account in zip(names, accounts, strict=True)
    }


def pick_accounts(files: list[ProcessedFile], accounts: list[SureAccount]) -> list[SureAccount | None]:
    """Pick one account for every statement, with the option to override it for some of them."""
    # the statement type can be misdetected, so list the likely accounts first instead of hiding the others
    debit_count = sum(is_debit(file) for file in files)
    mostly_debit = debit_count > len(files) / 2
    accounts_by_label = label_accounts(sorted(accounts, key=lambda account: account.is_checking != mostly_debit))
    labels = list(accounts_by_label)

    has_many = len(files) > 1
    shared_label = st.selectbox(
        f"Account for all {len(files)} statements" if has_many else f"Account for {files[0].metadata.file_name}",
        options=labels,
        index=None,
        placeholder=DONT_SEND,
        key="sure_account",
    )
    if 0 < debit_count < len(files):
        st.caption("⚠️ These look like a mix of credit card and bank account statements")
    for file in files:
        show_notes(file)
    if not has_many:
        return [accounts_by_label.get(shared_label)]

    with st.expander("Use a different account for some statements"):
        overrides = [
            st.selectbox(
                f"Account for {file.metadata.file_name}",
                options=[DONT_SEND, *labels],
                index=None,
                placeholder="Same as above",
                key=f"sure_account_{index}_{file.metadata.file_name}",
            )
            for index, file in enumerate(files)
        ]
    return [accounts_by_label.get(override or shared_label) for override in overrides]


def is_debit(file: ProcessedFile) -> bool:
    return file.metadata.statement_type == "debit"


def show_notes(file: ProcessedFile) -> None:
    notes = [
        f"{file.metadata.file_name}: {'bank account' if is_debit(file) else 'credit card'} statement",
        f"{len(file.new_transactions)} transactions",
    ]
    notes += [f"leaving out “{tx.description}” ({tx.amount:,.2f})" for tx in file.previous_balances]
    st.caption(", ".join(notes))
    if file.metadata.safety_check is SafetyCheck.FAILED:
        st.caption(
            f"⚠️ The safety check failed for {file.metadata.file_name}, so it will be sent as a draft unless you choose otherwise below"
        )


def send_file(
    client: SureClient, file: ProcessedFile, account: SureAccount, *, publish: bool, publish_failed_checks: bool
) -> None:
    file_name = file.metadata.file_name
    # drafts aren't deduplicated by Sure, so remember what was sent in this session
    sent = st.session_state.setdefault("sure_sent", set())
    fingerprint = (account.id, hashlib.sha256(to_csv(file.new_transactions).encode()).hexdigest())
    if fingerprint in sent:
        st.info(f"{file_name} was already sent to {account.name}")
        return

    try:
        with st.spinner(f"Sending {file_name}"):
            result = send_statement(
                client, file, account.id, publish=publish, publish_failed_checks=publish_failed_checks
            )
    except SureError as err:
        st.error(f"{file_name}: {err}")
        return

    sent.add(fingerprint)
    has_categories = result.categories_count and not result.categories_error
    if result.categories_error:
        st.warning(f"{file_name} was sent, but some categories could not be set: {result.categories_error}")
    if result.published:
        st.success(
            f"Sent {result.rows_count} transactions from {file_name} to {account.name}. "
            + (f"{result.categories_count} have a category." if has_categories else "Sure is importing them now.")
        )
    else:
        held_back = publish and file.metadata.safety_check is SafetyCheck.FAILED and not publish_failed_checks
        reason = " because it failed the safety check" if held_back else ""
        st.success(
            f"Sent {result.rows_count} transactions from {file_name} to {account.name} as a draft{reason}. "
            + (
                f"To keep its {result.categories_count} categories, [open it in Sure]"
                f"({client.configuration_url(result.id)}) and press “Apply configuration” before publishing it."
                if has_categories
                else f"[Review and publish it in Sure]({client.imports_url})"
            )
        )

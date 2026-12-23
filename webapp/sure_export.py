import hashlib
from collections import Counter

import streamlit as st

from webapp.models import ProcessedFile, SafetyCheck
from webapp.sure import SureAccount, SureClient, SureError, SureSettings, send_statement, to_csv


def show_sure_export(files: list[ProcessedFile]) -> None:
    """Show a form that sends each statement to a credit card in Sure, if Sure is configured."""
    settings = SureSettings()
    if not settings.is_configured:
        return

    client = SureClient.from_settings(settings)
    st.subheader("Send to Sure")
    try:
        cards = get_credit_cards(client, client.url)
    except SureError as err:
        st.error(str(err))
        return

    if not cards:
        st.info("No credit card accounts found in Sure. Add one there first, then reload this page.")
        return

    with st.form("sure_export"):
        choices = [pick_card(index, file, cards) for index, file in enumerate(files)]
        publish = st.checkbox(
            "Import immediately",
            help="Otherwise, the transactions are sent as a draft for you to review and publish in Sure.",
        )
        submitted = st.form_submit_button("Send to Sure")

    if not submitted:
        return

    chosen = [(file, card) for file, card in zip(files, choices, strict=True) if card]
    if not chosen:
        st.warning("Pick a credit card for at least one statement")
    for file, card in chosen:
        send_file(client, file, card, publish=publish)


@st.cache_data(ttl=60, show_spinner="Loading cards from Sure")
def get_credit_cards(_client: SureClient, url: str) -> list[SureAccount]:  # noqa: ARG001 (url is the cache key)
    return [account for account in _client.list_accounts() if account.is_credit_card]


def label_cards(cards: list[SureAccount]) -> dict[str, SureAccount]:
    """Give each card a unique label, since streamlit can't tell apart options with the same label."""
    names = [f"{card.name} ({card.currency})" for card in cards]
    counts = Counter(names)
    return {name if counts[name] == 1 else f"{name} - {card.id}": card for name, card in zip(names, cards, strict=True)}


def pick_card(index: int, file: ProcessedFile, cards: list[SureAccount]) -> SureAccount | None:
    cards_by_label = label_cards(cards)
    label = st.selectbox(
        f"Credit card for {file.metadata.file_name}",
        options=list(cards_by_label),
        index=None,
        placeholder="Don't send",
        key=f"sure_card_{index}_{file.metadata.file_name}",
    )
    notes = [f"{len(file.new_transactions)} transactions"]
    notes += [f"leaving out “{tx.description}” ({tx.amount:,.2f})" for tx in file.previous_balances]
    st.caption(", ".join(notes))
    if file.metadata.statement_type == "debit":
        st.caption("⚠️ This looks like a bank account statement, not a credit card statement")
    if file.metadata.safety_check is SafetyCheck.FAILED:
        st.caption("⚠️ The safety check failed, so this will be sent as a draft")
    return cards_by_label.get(label)


def send_file(client: SureClient, file: ProcessedFile, card: SureAccount, *, publish: bool) -> None:
    file_name = file.metadata.file_name
    # drafts aren't deduplicated by Sure, so remember what was sent in this session
    sent = st.session_state.setdefault("sure_sent", set())
    fingerprint = (card.id, hashlib.sha256(to_csv(file.new_transactions).encode()).hexdigest())
    if fingerprint in sent:
        st.info(f"{file_name} was already sent to {card.name}")
        return

    try:
        with st.spinner(f"Sending {file_name}"):
            result = send_statement(client, file, card.id, publish=publish)
    except SureError as err:
        st.error(f"{file_name}: {err}")
        return

    sent.add(fingerprint)
    if result.published:
        st.success(
            f"Sent {result.rows_count} transactions from {file_name} to {card.name}. Sure is importing them now."
        )
    else:
        st.success(
            f"Sent {result.rows_count} transactions from {file_name} to {card.name} as a draft. "
            f"[Review and publish it in Sure]({client.imports_url})"
        )

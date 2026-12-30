import hashlib

import pandas as pd
import streamlit as st

from webapp.categorization import CategorizationError, CategorizerConfiguration
from webapp.categorizer.constants import DEFAULT_CLAUDE_MODEL, DEFAULT_OPENAI_MODEL, DEFAULT_RULES
from webapp.sure_export import get_sure_categories

CATEGORIZER_LABELS = {
    "rules": "Rules",
    "claude": "Claude",
    "openai": "OpenAI",
    "gemini": "Google Gemini",
    "lmstudio": "LM Studio",
}


def get_categorizer_configuration() -> CategorizerConfiguration | None:
    """Show the categorizer settings, limited to the categories in Sure if it's configured."""
    st.session_state.setdefault("categorizer_name", "rules")
    st.session_state.setdefault("lm_studio_url", "http://localhost:1234/v1")
    st.session_state.setdefault("lm_studio_model", "")
    st.session_state.setdefault("claude_model", DEFAULT_CLAUDE_MODEL)
    st.session_state.setdefault("openai_model", DEFAULT_OPENAI_MODEL)

    categories = get_sure_categories()
    default_rules = create_default_rules(categories)
    rules = tuple(default_rules.items())

    name = st.selectbox(
        "Categorizer",
        options=list(CATEGORIZER_LABELS),
        format_func=CATEGORIZER_LABELS.__getitem__,
        key="categorizer_name",
    )
    if name == "lmstudio":
        st.text_input("LM Studio server URL", key="lm_studio_url")
        st.text_input("LM Studio model", key="lm_studio_model")
    elif name == "claude":
        st.text_input("Claude model", key="claude_model", help="claude-haiku-5-5 is a cheaper option")
        st.caption("Sends each description, and whether money came in or went out, to Anthropic.")
    elif name == "openai":
        st.text_input("OpenAI model", key="openai_model", help="gpt-6-luna is a cheaper option")
        st.caption("Sends each description, and whether money came in or went out, to OpenAI.")
    elif name == "rules":
        rules = edit_rules(default_rules, categories)

    configuration = CategorizerConfiguration(
        name=name,
        lm_studio_url=st.session_state["lm_studio_url"],
        lm_studio_model=st.session_state["lm_studio_model"],
        claude_model=st.session_state["claude_model"],
        openai_model=st.session_state["openai_model"],
        rules=rules,
        categories=tuple(categories),
    )
    try:
        configuration.validate()
    except CategorizationError as error:
        st.error(str(error), icon="❗")
        return None
    return configuration


def create_default_rules(categories: list[str]) -> dict[str, tuple[str, ...]]:
    """Return the default rules for the given categories, or all of them if there are no categories."""
    if not categories:
        return DEFAULT_RULES
    names = {category.lower(): category for category in categories}
    return {names[name.lower()]: keywords for name, keywords in DEFAULT_RULES.items() if name.lower() in names}


def edit_rules(rules: dict[str, tuple[str, ...]], categories: list[str]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    # start over with a new table if the categories change
    version = hashlib.sha256("\n".join(categories).encode()).hexdigest()[:8]
    category_column = (
        st.column_config.SelectboxColumn("Category", options=categories, required=True)
        if categories
        else st.column_config.TextColumn("Category", required=True)
    )
    with st.expander("Rules"):
        table = st.data_editor(
            pd.DataFrame(
                [(category, ", ".join(keywords)) for category, keywords in rules.items()],
                columns=["Category", "Keywords"],
                dtype="object",
            ),
            column_config={
                "Category": category_column,
                "Keywords": st.column_config.TextColumn(help="Comma-separated keywords", required=True),
            },
            hide_index=True,
            width="stretch",
            key=f"rule_editor_{version}",
            num_rows="dynamic",
        )
    return tuple(
        (row.Category, tuple(keyword.strip() for keyword in row.Keywords.split(",")))
        for row in table.dropna().itertuples()
    )

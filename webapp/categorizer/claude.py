from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import anthropic

from .batch import INSTRUCTIONS, MAX_OUTPUT_TOKENS, categorize_in_batches
from .constants import DEFAULT_CLAUDE_MODEL, CategorizationError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from webapp.categorization import TransactionLike


@dataclass(frozen=True)
class ClaudeCategorizer:
    model: str = DEFAULT_CLAUDE_MODEL
    categories: list[str] | None = None
    name: str = "claude"

    def categorize(self, transactions: Sequence[TransactionLike]) -> list[str]:
        client = anthropic.Anthropic()

        def request(prompt: str, schema: dict) -> str:
            response = client.messages.create(
                model=self.model,
                max_tokens=MAX_OUTPUT_TOKENS,
                system=INSTRUCTIONS,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            )
            if response.stop_reason != "end_turn":
                msg = f"Claude did not finish its response ({response.stop_reason})"
                raise CategorizationError(msg)
            return next((block.text for block in reversed(response.content) if block.type == "text"), "")

        try:
            return categorize_in_batches(transactions, self.categories, request)
        except TypeError as error:
            # raised by the SDK if there are no credentials
            if "authentication" not in str(error):
                raise
            msg = "Set the ANTHROPIC_API_KEY environment variable"
            raise CategorizationError(msg) from error
        except anthropic.AuthenticationError as error:
            msg = "Claude rejected the API key. Check ANTHROPIC_API_KEY"
            raise CategorizationError(msg) from error
        except anthropic.NotFoundError as error:
            msg = f"Claude model '{self.model}' was not found"
            raise CategorizationError(msg) from error
        except anthropic.RateLimitError as error:
            msg = "Claude's rate limit was reached. Try again later"
            raise CategorizationError(msg) from error
        except anthropic.APIStatusError as error:
            msg = f"Claude returned an error ({error.status_code}): {error.message}"
            raise CategorizationError(msg) from error
        except anthropic.APIConnectionError as error:
            msg = "Could not connect to Claude"
            raise CategorizationError(msg) from error

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

import openai

from .batch import INSTRUCTIONS, MAX_OUTPUT_TOKENS, categorize_in_batches
from .constants import DEFAULT_OPENAI_MODEL, CategorizationError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from webapp.categorization import TransactionLike


@dataclass(frozen=True)
class OpenAICategorizer:
    model: str = DEFAULT_OPENAI_MODEL
    categories: list[str] | None = None
    name: str = "openai"

    def categorize(self, transactions: Sequence[TransactionLike]) -> list[str]:
        if not os.getenv("OPENAI_API_KEY"):
            msg = "Set the OPENAI_API_KEY environment variable"
            raise CategorizationError(msg)
        client = openai.OpenAI()

        def request(prompt: str, schema: dict) -> str:
            response = client.responses.create(
                model=self.model,
                max_output_tokens=MAX_OUTPUT_TOKENS,
                instructions=INSTRUCTIONS,
                input=prompt,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": "categorized_transactions",
                        "schema": schema,
                        "strict": True,
                    }
                },
                store=False,
            )
            # a refusal is also completed, but has no text
            if response.status != "completed" or not response.output_text:
                msg = f"OpenAI did not return any categories ({response.status})"
                raise CategorizationError(msg)
            return response.output_text

        try:
            return categorize_in_batches(transactions, self.categories, request)
        except openai.AuthenticationError as error:
            msg = "OpenAI rejected the API key. Check OPENAI_API_KEY"
            raise CategorizationError(msg) from error
        except openai.NotFoundError as error:
            msg = f"OpenAI model '{self.model}' was not found"
            raise CategorizationError(msg) from error
        except openai.RateLimitError as error:
            msg = "OpenAI's rate limit or quota was reached. Check your plan, or try again later"
            raise CategorizationError(msg) from error
        except openai.APIStatusError as error:
            msg = f"OpenAI returned an error ({error.status_code}): {error.message}"
            raise CategorizationError(msg) from error
        except openai.APIConnectionError as error:
            msg = "Could not connect to OpenAI"
            raise CategorizationError(msg) from error

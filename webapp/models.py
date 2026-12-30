from dataclasses import dataclass
from enum import Enum

from monopoly.statements import Transaction


class SafetyCheck(Enum):
    PASSED = "passed"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


@dataclass
class TransactionMetadata:
    bank_name: str
    file_name: str = ""
    statement_type: str = ""
    safety_check: SafetyCheck = SafetyCheck.UNSUPPORTED
    categorizer: str | None = None


@dataclass
class ProcessedFile:
    transactions: list[Transaction]
    metadata: TransactionMetadata
    # monopoly inserts the balance carried over from last month at the front of the
    # transactions, so a count is enough to tell those rows apart from real ones
    previous_balance_count: int = 0
    # one for each transaction, if they were categorized
    categories: list[str] | None = None

    def __iter__(self):
        return iter(self.transactions)

    @property
    def previous_balances(self) -> list[Transaction]:
        return self.transactions[: self.previous_balance_count]

    @property
    def new_transactions(self) -> list[Transaction]:
        """Transactions made in this statement period, without previous balance rows."""
        return self.transactions[self.previous_balance_count :]

    @property
    def new_categories(self) -> list[str] | None:
        """Categories of `new_transactions`."""
        return None if self.categories is None else self.categories[self.previous_balance_count :]

"""
Client for sending statements to Sure (https://github.com/we-promise/sure).

Nothing here may import streamlit, so that scripts can reuse it.
"""

import csv
import io
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from http import HTTPStatus

import requests
from monopoly.statements import Transaction
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from webapp.models import ProcessedFile, SafetyCheck

TIMEOUT_SECONDS = 30
RECORDS_PER_PAGE = 100
IMPORT_WAIT_SECONDS = 30
IMPORT_POLL_SECONDS = 0.5


class SureError(Exception):
    """Raised with a user-readable message when Sure can't be reached, or rejects a request."""


class SureSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SURE_", extra="ignore")

    url: str = ""
    api_key: SecretStr = SecretStr("")

    @property
    def is_configured(self) -> bool:
        return bool(self.url and self.api_key.get_secret_value())


@dataclass(frozen=True)
class SureAccount:
    id: str
    name: str
    currency: str
    account_type: str | None
    subtype: str | None = None

    @property
    def is_credit_card(self) -> bool:
        return self.account_type == "credit_card"

    @property
    def is_checking(self) -> bool:
        # Sure's own default for bank accounts without a subtype is checking
        return self.account_type == "depository" and self.subtype in ("checking", None)


@dataclass(frozen=True)
class SureCategory:
    id: str
    name: str


@dataclass(frozen=True)
class SureImport:
    id: str
    rows_count: int
    published: bool
    categories_count: int = 0
    # why the categories could not be set, even though the transactions were sent
    categories_error: str = ""


class SureClient:
    def __init__(self, url: str, api_key: str):
        self.url = url.rstrip("/")
        self._headers = {"X-Api-Key": api_key, "Accept": "application/json"}

    @classmethod
    def from_settings(cls, settings: SureSettings) -> "SureClient":
        return cls(settings.url, settings.api_key.get_secret_value())

    @property
    def imports_url(self) -> str:
        return f"{self.url}/imports"

    def configuration_url(self, import_id: str) -> str:
        return f"{self.url}/imports/{import_id}/configuration"

    def list_accounts(self) -> list[SureAccount]:
        return [
            SureAccount(
                id=account["id"],
                name=account["name"],
                currency=account["currency"],
                account_type=account["account_type"],
                subtype=account.get("subtype") or None,
            )
            for account in self._list("accounts")
        ]

    def list_categories(self) -> list[SureCategory]:
        return [SureCategory(id=category["id"], name=category["name"]) for category in self._list("categories")]

    def import_transactions(
        self,
        account_id: str,
        transactions: Iterable[Transaction],
        *,
        categories: Sequence[str] | None = None,
        publish: bool = False,
    ) -> SureImport:
        """
        Create an import, which stays a draft to be reviewed in Sure unless `publish` is set.

        Sure only applies the categories of a draft once its configuration is applied in Sure,
        and ignores them if it's published straight away. Use `set_categories` in that case.
        """
        transactions = list(transactions)
        if not transactions:
            msg = "There are no transactions to send"
            raise SureError(msg)

        category_column = {"category_col_label": "category"} if categories else {}
        body = self._request(
            "POST",
            "imports",
            json={
                **category_column,
                "type": "TransactionImport",
                "account_id": account_id,
                "raw_file_content": to_csv(transactions, categories),
                "date_col_label": "date",
                "name_col_label": "name",
                "amount_col_label": "amount",
                "date_format": "%Y-%m-%d",
                "number_format": "1,234.56",
                "signage_convention": "inflows_positive",
                # Sure compares this to the string "true", and ignores a JSON boolean
                "publish": "true" if publish else "false",
            },
        )
        data = body["data"]
        rows_count = data["stats"]["rows_count"]
        # Sure still reports success if it couldn't read the rows
        if rows_count != len(transactions):
            msg = (
                f"Sure only read {rows_count} of {len(transactions)} transactions. "
                f"Check import {data['id']} in Sure before trying again"
            )
            raise SureError(msg)

        # trust Sure's status over what was asked for, since it can leave an import as a draft
        return SureImport(id=data["id"], rows_count=rows_count, published=data["status"] != "pending")

    def wait_for_import(self, import_id: str) -> None:
        deadline = time.monotonic() + IMPORT_WAIT_SECONDS
        while time.monotonic() < deadline:
            status = self._request("GET", f"imports/{import_id}")["data"]["status"]
            if status == "complete":
                return
            if status != "importing":
                msg = f"Sure could not finish the import (status: {status})"
                raise SureError(msg)
            time.sleep(IMPORT_POLL_SECONDS)
        msg = "Sure is still importing"
        raise SureError(msg)

    def set_categories(self, account_id: str, transactions: Sequence[Transaction], category_ids: Sequence[str]) -> int:
        """
        Categorize transactions that are already in Sure, and return how many were changed.

        `category_ids` has one id for each transaction, which is empty to leave it uncategorized.
        Transactions that already have a category in Sure are left alone.
        """
        wanted = defaultdict(list)
        for tx, category_id in zip(transactions, category_ids, strict=True):
            if category_id:
                wanted[tx.date, tx.description, to_cents(tx.amount)].append(category_id)
        if not wanted:
            return 0

        dates = [date for date, *_ in wanted]
        changed = 0
        params = {"account_id": account_id, "start_date": min(dates), "end_date": max(dates)}
        # read every page first, since the order could change while updating
        for found in list(self._list("transactions", **params)):
            # in Sure, positive amounts are outflows
            key = (found["date"], found["name"], to_cents(-Decimal(found["amount_decimal"])))
            if found["category"] or not wanted[key]:
                continue
            category_id = wanted[key].pop(0)
            self._request("PATCH", f"transactions/{found['id']}", json={"transaction": {"category_id": category_id}})
            changed += 1
        return changed

    def _list(self, resource: str, **params) -> Iterable[dict]:
        page = total_pages = 1
        while page <= total_pages:
            body = self._request("GET", resource, params={**params, "page": page, "per_page": RECORDS_PER_PAGE})
            yield from body[resource]
            total_pages = body["pagination"]["total_pages"]
            page += 1

    def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            # requests would forward the API key to the redirect target, and turn a POST into a GET
            response = requests.request(
                method,
                f"{self.url}/api/v1/{path}",
                headers=self._headers,
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
                **kwargs,
            )
        except requests.ReadTimeout as err:
            msg = "Sure took too long to respond. Check whether it received the import before trying again"
            raise SureError(msg) from err
        except requests.RequestException as err:
            msg = f"Could not connect to Sure at {self.url}"
            raise SureError(msg) from err

        if response.is_redirect:
            msg = f"Sure redirected to {response.headers['Location']}. Update SURE_URL to its final address"
            raise SureError(msg)
        if not response.ok:
            raise SureError(describe_error(response))
        try:
            return response.json()
        except requests.JSONDecodeError as err:
            msg = f"{self.url} did not respond like a Sure server. Check SURE_URL"
            raise SureError(msg) from err


def send_statement(
    client: SureClient,
    file: ProcessedFile,
    account_id: str,
    *,
    publish: bool = False,
    publish_failed_checks: bool = False,
) -> SureImport:
    """
    Send the transactions of a statement to an account, leaving out previous balance rows.

    Statements that failed the safety check are sent as drafts, since their
    transactions may be wrong, unless `publish_failed_checks` is also set.

    Categories that don't exist in Sure are left out, instead of being created.
    """
    category_ids = {}
    if any(file.new_categories or []):
        category_ids = {category.name: category.id for category in client.list_categories()}
    categories = [category if category in category_ids else "" for category in file.new_categories or []]

    if file.metadata.safety_check is SafetyCheck.FAILED:
        publish = publish and publish_failed_checks
    result = client.import_transactions(
        account_id, file.new_transactions, categories=categories if any(categories) else None, publish=publish
    )
    if not any(categories):
        return result

    result = replace(result, categories_count=sum(map(bool, categories)))
    if result.published:
        # the transactions were sent by now, so don't report that sending them failed
        try:
            client.wait_for_import(result.id)
            client.set_categories(
                account_id, file.new_transactions, [category_ids.get(category, "") for category in categories]
            )
        except SureError as err:
            return replace(result, categories_error=str(err))
    return result


def to_csv(transactions: Iterable[Transaction], categories: Sequence[str] | None = None) -> str:
    rows = [[tx.date, tx.description, f"{tx.amount:.2f}"] for tx in transactions]
    header = ["date", "name", "amount"]
    if categories:
        header.append("category")
        rows = [[*row, category] for row, category in zip(rows, categories, strict=True)]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


def to_cents(amount: float | Decimal) -> int:
    return round(Decimal(str(amount)) * 100)


def describe_error(response: requests.Response) -> str:
    if response.status_code == HTTPStatus.UNAUTHORIZED:
        return "Sure rejected the API key. Check SURE_API_KEY"
    try:
        body = response.json()
        details = body.get("errors") or [body["message"]]
        reason = ", ".join(str(detail) for detail in details)
    except (requests.JSONDecodeError, AttributeError, KeyError, TypeError):
        reason = response.reason
    return f"Sure returned an error ({response.status_code}): {reason}"

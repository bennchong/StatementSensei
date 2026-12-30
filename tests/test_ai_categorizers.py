"""Tests the real SDKs against a local server, to make sure that the requests are valid."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from webapp.app import handle_file
from webapp.categorization import CategorizationError, CategorizerConfiguration, categorize_transactions
from webapp.models import ProcessedFile, TransactionMetadata

CATEGORIES = ("Dining", "Income")


def answer(transactions):
    return [{"id": tx["id"], "category": "Income" if tx["direction"] == "in" else "Dining"} for tx in transactions]


class FakeAI(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(body)
        is_claude = self.path.startswith("/v1/messages")
        prompt = body["messages"][0]["content"] if is_claude else body["input"]
        text = json.dumps({"transactions": self.server.answer(json.loads(prompt))})
        if is_claude:
            reply = {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": text}],
                "stop_reason": self.server.stop_reason,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        else:
            reply = {
                "id": "resp_1",
                "object": "response",
                "status": "completed" if self.server.stop_reason == "end_turn" else "incomplete",
                "model": body["model"],
                "output": [
                    {
                        "id": "m",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": text, "annotations": []}],
                    }
                ],
            }
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())

    def log_message(self, *args):
        pass


@pytest.fixture()
def ai(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAI)
    server.requests, server.answer, server.status, server.stop_reason = [], answer, 200, "end_turn"
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("OPENAI_BASE_URL", f"{url}/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    yield server
    server.shutdown()
    server.server_close()


def run(name, transactions):
    configuration = CategorizerConfiguration(name=name, categories=CATEGORIES)
    return categorize_transactions(transactions, configuration=configuration).categories


def tx(description, amount):
    return SimpleNamespace(description=description, amount=amount)


both = pytest.mark.parametrize("name", ["claude", "openai"])


@both
def test_batches_and_deduplicates(ai, name):
    transactions = [tx(f"Shop {index}", -1) for index in range(150)] + [tx("Shop 1", -9), tx("Shop 1", 9)]
    assert run(name, transactions) == ["Dining"] * 151 + ["Income"]
    assert len(ai.requests) == 2
    request = ai.requests[0]
    assert "amount" not in json.dumps(request)
    output_format = request["output_config"]["format"] if name == "claude" else request["text"]["format"]
    items = output_format["schema"]["properties"]["transactions"]["items"]
    assert items["properties"]["category"]["enum"] == ["Dining", "Income", "Uncategorized"]


@both
@pytest.mark.parametrize(
    ("bad_answer", "message"),
    [
        (lambda txs: answer(txs)[:-1], "one category for every"),
        (lambda txs: [{**item, "category": "Rent"} for item in answer(txs)], "unsupported"),
    ],
)
def test_invalid_answers_are_rejected(ai, name, bad_answer, message):
    ai.answer = bad_answer
    with pytest.raises(CategorizationError, match=message):
        run(name, [tx("a", -1), tx("b", -1)])


@both
@pytest.mark.parametrize(("status", "message"), [(401, "rejected the API key"), (404, "not found")])
def test_errors(ai, name, status, message):
    ai.status = status
    with pytest.raises(CategorizationError, match=message):
        run(name, [tx("a", -1)])


@both
def test_unfinished_response(ai, name):
    ai.stop_reason = "max_tokens"
    with pytest.raises(CategorizationError, match="did not"):
        run(name, [tx("a", -1)])


@pytest.mark.parametrize(("name", "variable"), [("claude", "ANTHROPIC_API_KEY"), ("openai", "OPENAI_API_KEY")])
def test_missing_key(ai, name, variable, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    # docker compose passes unset variables as empty
    for value in (None, ""):
        monkeypatch.delenv(variable) if value is None else monkeypatch.setenv(variable, value)
        with pytest.raises(CategorizationError, match=f"Set the {variable}"):
            run(name, [tx("a", -1)])
    assert not ai.requests


def test_failed_requests_are_not_repeated_until_asked(ai):
    ai.status = 404
    document = SimpleNamespace(name="a.pdf", xref_get_key=lambda *_: (None, "id"))
    parsed = ProcessedFile([tx("a", -1)], TransactionMetadata("Bank"))
    configuration = CategorizerConfiguration(name="claude", categories=CATEGORIES)
    with (
        patch("webapp.app.st.session_state", {}),
        patch("webapp.app.parse_bank_statement", return_value=parsed),
        patch("webapp.app.st.button") as button,
    ):
        for _ in range(2):
            with pytest.raises(CategorizationError):
                handle_file(document, configuration)
        assert len(ai.requests) == 1

        ai.status = 200
        button.call_args.kwargs["on_click"](*button.call_args.kwargs["args"])
        assert handle_file(document, configuration).categories == ["Dining"]

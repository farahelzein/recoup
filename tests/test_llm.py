"""Check the real SDK request and response handling against a local server that speaks the Messages API."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from recoup.agent import tool_specs
from recoup.llm import Claude, ModelStopped
from recoup.tracing import Tracing


@pytest.fixture
def server(monkeypatch):
    seen, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers["content-length"])))))
            stop, content = replies.pop(0)
            body = json.dumps({"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "content": content,
                               "stop_reason": stop, "usage": {"input_tokens": 9, "output_tokens": 5,
                                                             "cache_creation_input_tokens": 7}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield seen, replies
    srv.shutdown()


def test_request_shape_and_history_round_trip(server, tmp_path):
    seen, replies = server
    thinking = {"type": "thinking", "thinking": "", "signature": "sig"}
    replies += [("tool_use", [thinking, {"type": "tool_use", "id": "t1", "name": "list_documents", "input": {}}]),
                ("end_turn", [{"type": "text", "text": "done"}])]
    model, messages = Claude(Tracing(tmp_path)), [{"role": "user", "content": "go"}]
    first = model("investigate", "system", messages, tools=tool_specs())
    messages += [{"role": "assistant", "content": first.content},
                 {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "[]", "is_error": False}]}]
    model("investigate", "system", messages, tools=tool_specs())
    headers, body = seen[1]
    assert body["model"] == "claude-opus-5-6" and body["fallbacks"] == "default" and body["output_config"] == {"effort": "medium"}
    assert headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert not {"temperature", "tool_choice", "thinking"} & set(body)
    assert body["messages"][1]["content"][0] == thinking  # thinking blocks go back unchanged
    spans = [json.loads(row) for row in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert [s["attributes"]["gen_ai.usage.cache_write_tokens"] for s in spans] == [7, 7]  # needed to work out the real cost
    assert {t["name"] for t in body["tools"]} >= {"set_plan", "dispute", "clear_line", "ask_owner"}


def test_a_refusal_stops_the_run(server, tmp_path):
    _, replies = server
    replies.append(("refusal", []))
    with pytest.raises(ModelStopped):
        Claude(Tracing(tmp_path))("investigate", "s", [{"role": "user", "content": "go"}])


def test_haiku_is_called_without_the_fallback_it_does_not_have(server, tmp_path):
    seen, replies = server
    replies.append(("end_turn", [{"type": "text", "text": "done"}]))
    Claude(Tracing(tmp_path), model="claude-haiku-5-5")("investigate", "system", [{"role": "user", "content": "go"}])
    headers, body = seen[0]
    assert body["model"] == "claude-haiku-5-5" and "fallbacks" not in body and "anthropic-beta" not in headers

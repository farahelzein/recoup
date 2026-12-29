"""Check the real SDK request and response handling against a local server that speaks the Messages API."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from evals.cases import CASES
from recoup.agent import TOOLS, Audit
from recoup.llm import Claude, ModelStopped
from recoup.prompts import INVESTIGATOR
from recoup.tracing import Tracing
from tests.scripted import Scripted
from tests.test_gate import library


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


def test_what_python_asks_claude_itself(server, tmp_path):
    seen, replies = server
    replies.append(("end_turn", [{"type": "text", "text": "done"}]))
    Claude(Tracing(tmp_path))("review", "system", [{"role": "user", "content": "go"}])
    headers, body = seen[0]
    assert body["model"] == "claude-opus-5-6" and body["fallbacks"] == "default" and body["output_config"] == {"effort": "medium"}
    assert headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert not {"temperature", "tool_choice", "thinking", "tools"} & set(body)
    span = json.loads((tmp_path / "trace.jsonl").read_text())
    assert span["attributes"]["gen_ai.usage.cache_write_tokens"] == 7  # needed to work out the real cost


def test_what_omega_asks_claude(tmp_path):
    claude, case = Scripted(CASES[0]), CASES[0]
    Audit(library(case), case.invoice, [], claude, Tracing(tmp_path)).run()
    first, second = claude.requests[:2]
    assert first["model"] == "claude-opus-5-6" and first["output_config"] == {"effort": "medium"} and first["system"][0]["text"] == INVESTIGATOR
    assert [t["name"] for t in first["tools"]] == list(TOOLS)  # only Recoup's own tools: no web, no files, no shell
    assert not {"temperature", "tool_choice", "mcp_servers"} & set(first)
    said = second["messages"][1]["content"]
    assert said[0] == {"type": "thinking", "thinking": "", "signature": "signed-1"}  # thinking blocks go back unchanged
    listed = second["messages"][2]["content"][0]["content"]
    assert json.loads(listed)[0]["doc_id"] == "INV-2041"  # the text itself, not a string inside a string
    spans = [json.loads(row)["attributes"] for row in (tmp_path / "trace.jsonl").read_text().splitlines() if '"investigate"' in row]
    assert len(spans) == len(claude.requests) and all(s["gen_ai.usage.cache_read_tokens"] == 7 for s in spans)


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

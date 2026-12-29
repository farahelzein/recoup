"""A stand-in for Claude that submits a case's known proof, so everything can be tested without a key.

It is only used by tests. Omega calls it over HTTP, through its real Anthropic provider, exactly as it calls Claude.
"""
from __future__ import annotations

import json
import threading
from functools import cached_property
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS

from evals.cases import Case, row_of
from recoup.prompts import REVIEWER


class Scripted:
    model, effort = "claude-opus-5-6", "medium"
    broken = ""  # what Claude's API answers every request with, if it refuses them

    def __init__(self, case: Case, first=(), reviews=(), letters=(), refuse_with=None):
        self.case, self.reviews, self.letters, self.refuse_with = case, list(reviews), list(letters), refuse_with
        self.turns = [*self._open(), self._plan(), *first, *self._verdicts(), [("finish", {})]]
        self.requests: list[dict] = []

    def _open(self):
        ids = [k.split("__")[1] for k in self.case.docs]
        return [[("list_documents", {}), ("recall_rulings", {})], [("read_document", {"doc_id": i}) for i in ids]]

    def _plan(self):
        inv = self.case.docs[f"invoice__{self.case.invoice}"]
        lines = []
        for r in (r for r in inv.splitlines() if r[:1].isdigit()):
            is_fee = "-" not in r.split()[1]
            lines.append({"line_no": int(r.split()[0]), "quote": r, "kind": "fee" if is_fee else "goods",
                          "item": " ".join(r.split()[1:-1]) if is_fee else r.split()[1],
                          "checks": ["contract terms"] if is_fee else ["agreed price", "delivery", "earlier invoices"]})
        return [("set_plan", {"lines": lines, "subtotal_quote": row_of(inv, "Subtotal")})]

    def _verdicts(self):
        for n, want in self.case.answer.items():
            if want[0] == "ask":
                yield [("ask_owner", {"line_no": n, "question": "No delivery note lists this item. Did it arrive?"})]
            for kind, facts, *ruling in self.case.proof.get(n, []):
                if kind == "clear":
                    yield [("clear_line", {"line_no": n, "facts": facts, "ruling_id": ruling[0] if ruling else 0})]
                else:
                    yield [("dispute", {"line_no": n, "claim": kind, "facts": facts, "expected_amount": want[1][kind]})]

    def __call__(self, name, system, messages, schema=None):
        """The reviewer and the email, which Python asks for itself."""
        if system == REVIEWER:
            said = self.reviews.pop(0) if self.reviews else {"verdict": "uphold", "doc_id": "", "quote": "",
                                                             "reason": "Nothing in the paperwork justifies the charge."}
            text = json.dumps(said)
        else:
            text = self.letters.pop(0) if self.letters else "Hello"
        return NS(content=[NS(type="text", text=text)], stop_reason="end_turn")

    # ---- the investigator, which Omega asks for -----------------------------------------------

    def answer(self, body: dict) -> dict:
        self.requests.append(body)
        n, turn = len(self.requests), sum(m["role"] == "assistant" for m in body["messages"])
        if len(self.turns) - turn == self.refuse_with:
            content, stop = [], "refusal"
        elif turn < len(self.turns):
            content = [{"type": "thinking", "thinking": "", "signature": f"signed-{n}"}]
            content += [{"type": "tool_use", "id": f"toolu_{n}_{i}", "name": name, "input": args}
                        for i, (name, args) in enumerate(self.turns[turn])]
            stop = "tool_use"
        else:
            content, stop = [{"type": "text", "text": "Done."}], "end_turn"
        return {"id": f"msg_{n}", "type": "message", "role": "assistant", "model": body["model"], "content": content,
                "stop_reason": stop, "stop_sequence": None,
                "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 7, "cache_creation_input_tokens": 3}}

    @cached_property
    def base_url(self) -> str:
        scripted = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if scripted.broken:
                    out = json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": scripted.broken}}).encode()
                    self.send_response(400)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return
                if body.get("stream"):
                    out, kind = events(scripted.answer(body)).encode(), "text/event-stream"
                else:
                    said = scripted("", body["system"], body["messages"]).content[0].text
                    out, kind = json.dumps({
                        "id": "msg_0", "type": "message", "role": "assistant", "model": body["model"], "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": said}], "usage": {"input_tokens": 9, "output_tokens": 9}}).encode(), "application/json"
                self.send_response(200)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{server.server_port}"


def events(message: dict) -> str:
    """The message as the stream of events Claude's API sends."""
    out = [("message_start", {"message": message | {"content": [], "stop_reason": None}})]
    for i, block in enumerate(message["content"]):
        if block["type"] == "tool_use":
            empty, delta = block | {"input": {}}, {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        elif block["type"] == "thinking":
            empty, delta = block | {"signature": ""}, {"type": "signature_delta", "signature": block["signature"]}
        else:
            empty, delta = block | {"text": ""}, {"type": "text_delta", "text": block["text"]}
        out += [("content_block_start", {"index": i, "content_block": empty}), ("content_block_delta", {"index": i, "delta": delta}),
                ("content_block_stop", {"index": i})]
    out += [("message_delta", {"delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                               "usage": message["usage"]}), ("message_stop", {})]
    return "".join(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n" for kind, data in out)

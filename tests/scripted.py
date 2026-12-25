"""A stand-in model that submits a case's known proof, so the loop, tracing and screen can be tested without a key.

It is only used by tests. The app itself always calls Claude.
"""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

from evals.cases import Case, row_of
from recoup.prompts import INVESTIGATOR, REVIEWER


def block(name, args, i):
    return NS(type="tool_use", name=name, input=args, id=f"call_{i}")


def reply(content, stop="end_turn"):
    usage = NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return NS(content=content, stop_reason=stop, model="scripted", usage=usage)


class Scripted:
    def __init__(self, case: Case, first=(), reviews=(), letters=()):
        self.case, self.reviews, self.letters = case, list(reviews), list(letters)
        self.turns = [*self._open(), self._plan(), *first, *self._verdicts(), [("finish", {})]]
        self.calls = 0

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

    def __call__(self, name, system, messages, tools=None, schema=None):
        self.calls += 1
        self.seen = messages
        if system == REVIEWER:
            said = self.reviews.pop(0) if self.reviews else {"verdict": "uphold", "doc_id": "", "quote": "",
                                                             "reason": "Nothing in the paperwork justifies the charge."}
            return reply([NS(type="text", text=json.dumps(said))])
        if system != INVESTIGATOR:
            return reply([NS(type="text", text=self.letters.pop(0) if self.letters else "Hello")])
        if not self.turns:
            return reply([NS(type="text", text="Done.")])
        turn = self.turns.pop(0)
        return reply([block(n, a, f"{self.calls}_{i}") for i, (n, a) in enumerate(turn)], "tool_use")

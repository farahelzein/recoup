"""The investigator: its tools, its second opinion and its saved progress. Omega runs the loop (see engine/)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from pydantic import BaseModel, Field, ValidationError

from .documents import Library, squash
from .engine import Engine
from .gate import CLAIMS, ROLES, Fact, Gate, Rejected, Verdict
from .llm import ModelStopped
from .prompts import INVESTIGATOR, REVIEWER
from .tracing import Tracing, write

MAX_STEPS = 60


# ---- tool inputs: one model per tool, used for both the schema and the validation -----------------

class ListDocuments(BaseModel):
    """List every document on file for this supplier, with its kind and date."""


class ReadDocument(BaseModel):
    """Open one document and read it in full. You can only quote documents you have opened."""
    doc_id: str


class SearchDocuments(BaseModel):
    """Find rows that contain a phrase, such as an item code or invoice number, across all documents. Search results do not \
count as opening a document."""
    phrase: str


class RecallRulings(BaseModel):
    """Read what the owner has already decided about this supplier."""


class PlanLine(BaseModel):
    line_no: int
    item: str = Field(description="Item code, or the fee's name, exactly as written in the row. Prefer the code. If there "
                      "is no code, use the part of the name that the other papers also use, long enough to fit only this row.")
    kind: str = Field(description="'goods' or 'fee'")
    quote: str = Field(description="The whole invoice row, copied exactly")
    checks: list[str] = Field(description="What you will check for this line, in a few words each")


class SetPlan(BaseModel):
    """Set the audit plan. The line amounts must add up to the invoice subtotal."""
    lines: list[PlanLine]
    subtotal_quote: str = Field(description="The invoice's subtotal row before tax, copied exactly")


class FactIn(BaseModel):
    role: str = Field(description="One of: " + "; ".join(f"{r} (from {' or '.join(k)})" for r, (k, _) in ROLES.items()))
    doc_id: str
    quote: str = Field(description="One row, or part of one row, copied exactly. It must name the item, except for terms.")
    value: str = Field(description="The number as written in the quote. Leave empty for terms.")


class Dispute(BaseModel):
    """Submit an overcharge with its evidence. The amount is recomputed by code."""
    line_no: int
    claim: str = Field(description="One of: " + "; ".join(
        f"{c} (needs {', '.join(sorted(req))}{'; optional ' + ', '.join(sorted(opt)) if opt else ''})"
        for c, (_, req, opt) in CLAIMS.items()))
    facts: list[FactIn]
    expected_amount: str = Field(description="The overcharge you expect, as a number")


class ClearLine(BaseModel):
    """Mark a line as correct. Goods need billed_qty, billed_price, line_total, agreed_price and every received_qty, plus \
min_qty if a volume discount exists but does not apply. Fees need line_total and terms, plus cap_percent or fee_limit if the \
terms set a limit."""
    line_no: int
    facts: list[FactIn]
    ruling_id: int = Field(description="The owner ruling that allows this, or 0. With a price ruling, agreed_price is not needed.")


class AskOwner(BaseModel):
    """Hand a line to the owner because the paperwork does not settle it."""
    line_no: int
    question: str = Field(description="One specific question, saying what is missing")


class Finish(BaseModel):
    """End the audit once every line has a verdict."""


TOOLS: dict[str, type[BaseModel]] = {
    "list_documents": ListDocuments, "read_document": ReadDocument, "search_documents": SearchDocuments,
    "recall_rulings": RecallRulings, "set_plan": SetPlan, "dispute": Dispute, "clear_line": ClearLine,
    "ask_owner": AskOwner, "finish": Finish,
}


def tool_specs() -> list[dict]:
    return [{"name": n, "description": " ".join(m.__doc__.split()), "input_schema": m.model_json_schema()}
            for n, m in TOOLS.items()]


REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["verdict", "doc_id", "quote", "reason"],
    "properties": {"verdict": {"type": "string", "enum": ["uphold", "refute"]},
                   "doc_id": {"type": "string", "description": "Empty when upholding"},
                   "quote": {"type": "string", "description": "One exact row. Empty when upholding"},
                   "reason": {"type": "string", "description": "One sentence"}},
}


@dataclass
class Audit:
    """One invoice under review. `model` is an llm.Claude, or a stand-in with the same few attributes in tests."""
    library: Library
    invoice_id: str
    rulings: list[dict]
    model: Callable[..., Any]
    tracing: Tracing
    emit: Callable[[str, dict], None] = lambda kind, data: None
    enforce: bool = True  # False measures what the same agent would have said without the gate
    gate: Gate = field(init=False)
    engine: Engine = field(init=False)
    stats: dict = field(init=False)
    done: bool = field(init=False, default=False)

    def __post_init__(self):
        self.gate = Gate(self.library, self.rulings)
        self.engine = Engine(self.tracing.folder)
        self.stats = {"steps": 0, "rejected": 0, "refuted": 0, "amount_corrected": 0}
        self.kept: list[dict] = []  # verdicts from before an interruption

    def run(self) -> "Audit":
        """Run the audit, or carry on with it if this folder holds an unfinished one."""
        resumed = self._restore()
        with self.tracing.span("audit_invoice", "AGENT", input=f"{self.library.supplier} / {self.invoice_id}") as span:
            span.set("recoup.resumed", resumed)
            try:
                for _ in range(3):  # an agent that ends without calling finish is sent back to the open lines
                    if self.done:
                        break
                    self.engine.run(self._job(), self._call, self._replied, lambda: self.done)
            except ModelStopped as stop:
                self.emit("warning", {"text": str(stop)})
            self._close_open_lines()
            self._save()
            span.output(self.result())
        return self

    def stop(self) -> None:
        self.engine.stop()

    def _job(self) -> dict:
        task = f"Audit invoice {self.invoice_id} from {self.library.supplier}."
        if self.gate.plan:
            task += (f" It is partly done. The plan is accepted and these verdicts are recorded: {self._progress()}. These lines are "
                     f"still open: {self.gate.missing()}. Give each one a verdict, opening any document you want to quote, then "
                     "call finish.")
        return {"task": task, "instructions": INVESTIGATOR, "tools": tool_specs(), "model": self.model.model,
                "effort": self.model.effort, "baseUrl": self.model.base_url}

    def _replied(self, reply: dict) -> None:
        """Omega made one call to Claude."""
        with self.tracing.span("investigate", "LLM", input=reply["input"], ago_ms=reply["ms"]) as span:
            span.llm(self.model.model, reply["name"], reply["usage"], [{"text": reply["text"]}, *reply["calls"]])
        self.stats["steps"] += 1
        if reply["declined"]:
            raise ModelStopped(f"The model stopped early ({reply['declined']}).")
        if self.stats["steps"] > MAX_STEPS:
            raise ModelStopped(f"The audit reached its limit of {MAX_STEPS} steps.")

    def _call(self, call: dict) -> str:
        """Omega's agent called a tool. Its answer, and what it changed, are saved before Omega hears back."""
        name, given = call["name"], call["input"]
        with self.tracing.span(name, "TOOL", input=given) as span:
            try:
                text = self._already(name, given) or getattr(self, f"_{name}")(TOOLS[name].model_validate(given))
            except ValidationError as e:
                text = f"Invalid input: {e.errors(include_url=False, include_input=False)}"
            except Rejected as e:
                self.stats["rejected"] += 1
                span.guardrail("proof_gate", False, e.rule)
                self.emit("rejected", {"tool": name, "rule": e.rule, "text": str(e), "line_no": given.get("line_no"),
                                       "claim": given.get("claim", "")})
                text = f"REJECTED by the proof gate ({e.rule}): {e}"
            span.output(text)
        self._save()
        return text

    # ---- stopping and carrying on -----------------------------------------------------------

    def _save(self) -> None:
        write(self.tracing.folder / "audit.json", {"papers": self.library.fingerprint(self.invoice_id), "done": self.done,
                                                   "stats": self.stats, "gate": self.gate.state()})

    def _restore(self) -> bool:
        path = self.tracing.folder / "audit.json"
        if not path.exists():
            return False
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved["papers"] != self.library.fingerprint(self.invoice_id):
            path.unlink()
            (self.tracing.folder / "omega.json").unlink(missing_ok=True)
            self.emit("restarted", {"text": "The paperwork changed since this check was stopped, so it starts again."})
            return False
        self.gate.restore(saved["gate"])
        self.stats, self.done = saved["stats"], saved["done"]
        self.kept = [self.describe(v) for v in self.gate.verdicts]
        self.emit("resumed", {"plan": self._plan() if self.gate.plan else None, "verdicts": self.kept,
                              "open": self.gate.missing() if self.gate.plan else []})
        return True

    def _already(self, name: str, given: dict) -> str:
        """Omega repeats the turn that was cut off. If its work had been saved, say so instead of rejecting it."""
        if name == "set_plan" and self.kept:
            return f"The plan was accepted before the interruption, and these verdicts are recorded: {self._progress()}."
        kind = {"dispute": "dispute", "clear_line": "clear", "ask_owner": "ask"}.get(name)
        if any((v["line_no"], v["kind"], v["claim"]) == (given.get("line_no"), kind, given.get("claim", "")) for v in self.kept):
            return f"Line {given['line_no']} was recorded before the interruption. Go on with the open lines: {self.gate.missing()}."
        return ""

    def _progress(self) -> str:
        return "; ".join(f"line {v.line_no} {v.kind} {v.claim}".strip() for v in self.gate.verdicts) or "none"

    # ---- tools ------------------------------------------------------------------------------

    def _list_documents(self, _) -> str:
        return json.dumps([{"doc_id": d.id, "kind": d.kind, "effective": str(d.effective or "")}
                           for d in self.library.docs.values()])

    def _read_document(self, a: ReadDocument) -> str:
        doc = self.library.get(a.doc_id)
        if not doc:
            raise Rejected("source", f"There is no document '{a.doc_id}'.")
        self.gate.opened.add(doc.id)
        self.emit("read", {"doc_id": doc.id, "kind": doc.kind})
        return f"<document id=\"{doc.id}\" kind=\"{doc.kind}\">\n{doc.text}\n</document>"

    def _search_documents(self, a: SearchDocuments) -> str:
        hits = [{"doc_id": d.id, "kind": d.kind, "row": r.strip()}
                for d in self.library.docs.values() for r in d.rows_with(a.phrase)]
        self.emit("search", {"phrase": a.phrase, "hits": len(hits)})
        return json.dumps(hits) if hits else "Nothing matches that phrase."

    def _recall_rulings(self, _) -> str:
        self.emit("recall", {"count": len(self.rulings)})
        return json.dumps(self.rulings) if self.rulings else "The owner has made no rulings about this supplier."

    def _set_plan(self, a: SetPlan) -> str:
        plan = self.gate.set_plan(self.invoice_id, [l.model_dump() for l in a.lines], a.subtotal_quote)
        self.emit("plan", self._plan())
        return f"Plan accepted. {len(plan.lines)} lines add up to {plan.subtotal - plan.gap}."

    def _plan(self) -> dict:
        plan = self.gate.plan
        return {"lines": [{"line_no": l.line_no, "item": l.item, "quote": l.quote, "total": str(l.total), "checks": l.checks}
                          for l in plan.lines.values()], "subtotal": str(plan.subtotal), "gap": str(plan.gap)}

    def _dispute(self, a: Dispute) -> str:
        facts = [Fact(**f.model_dump()) for f in a.facts]
        said = _number(a.expected_amount)
        try:
            v = self.gate.dispute(a.line_no, a.claim, facts)
        except Rejected:
            if self.enforce or said is None:
                raise
            v = Verdict(a.line_no, "dispute", a.claim, said, "not verified", facts)
        if not self.enforce:  # answer the same way whether or not the claim was right, and count a repeated claim once
            self.gate.verdicts[:] = [x for x in self.gate.verdicts if (x.line_no, x.claim) != (v.line_no, v.claim)]
            self.gate.accept(v)
            self._emit_verdict(v)
            return f"Recorded. Overcharge on line {v.line_no}: {v.amount}."
        if said is not None and said != v.amount:
            self.stats["amount_corrected"] += 1
        self.emit("proved", {"line_no": v.line_no, "claim": v.claim})  # the page shows the reviewer at work from here
        self._review(v)
        self.gate.accept(v)
        self._emit_verdict(v)
        return f"Accepted. Overcharge on line {v.line_no}: {v.amount} = {v.working}."

    def _clear_line(self, a: ClearLine) -> str:
        facts = [Fact(**f.model_dump()) for f in a.facts]
        try:
            v = self.gate.clear(a.line_no, facts, a.ruling_id)
        except Rejected:
            if self.enforce:
                raise
            v = Verdict(a.line_no, "clear", working="not verified", facts=facts)
        self.gate.accept(v)
        self._emit_verdict(v)
        return f"Accepted. Line {v.line_no} is clear: {v.working}." if self.enforce else f"Recorded. Line {v.line_no} is clear."

    def _ask_owner(self, a: AskOwner) -> str:
        v = self.gate.ask(a.line_no, a.question)
        self.gate.accept(v)
        self._emit_verdict(v)
        return f"Line {v.line_no} goes to the owner."

    def _finish(self, _) -> str:
        before = len(self.gate.verdicts)
        if self.enforce:
            self.gate.finish()
        elif left := self.gate.missing():
            raise Rejected("coverage", f"These lines have no verdict yet: {left}.")
        for v in self.gate.verdicts[before:]:
            self._emit_verdict(v)
        self.done = True
        return "Audit finished."

    # ---- second opinion ---------------------------------------------------------------------

    def _review(self, v: Verdict) -> None:
        """A separate reviewer argues the supplier's side. Its objections need a real quote too."""
        line = self.gate.plan.lines[v.line_no]
        related = [d for d in self.library.docs.values()
                   if d.kind != "delivery_note" or d.mentions(line.item) or d.mentions(self.invoice_id)]
        papers = "\n\n".join(f"<document id=\"{d.id}\" kind=\"{d.kind}\">\n{d.text}\n</document>" for d in related)
        case = {"invoice": self.invoice_id, "line": line.quote, "claim": CLAIMS[v.claim][0], "working": v.working,
                "evidence": [asdict(f) for f in v.facts], "owner_rulings": self.rulings}
        with self.tracing.span("supplier_advocate", "GUARDRAIL", input=case) as span:
            reply = self.model("review", REVIEWER, [{"role": "user", "content": f"{papers}\n\nThe dispute:\n"
                                                                                f"{json.dumps(case, indent=1)}"}],
                               schema=REVIEW_SCHEMA)
            try:
                said = json.loads("".join(b.text for b in reply.content if b.type == "text"))
            except json.JSONDecodeError:
                said = {"verdict": "uphold", "reason": "The reviewer's answer could not be read."}
            doc = self.library.get(said.get("doc_id", ""))
            grounded = bool(doc) and len(squash(said["quote"])) >= 6 and \
                any(squash(said["quote"]) in squash(r) for r in doc.rows)
            refuted = said["verdict"] == "refute" and grounded
            span.guardrail("supplier_advocate", not refuted, said["reason"])
            span.output(said)
        self.emit("review", {"line_no": v.line_no, "claim": v.claim, "refuted": refuted, "reason": said["reason"],
                             "doc_id": said.get("doc_id", ""), "quote": said.get("quote", ""),
                             "ignored": said["verdict"] == "refute" and not grounded})
        if refuted:
            self.stats["refuted"] += 1
            self.gate.refuted.add((v.line_no, v.claim))
            raise Rejected("refuted", f"The reviewer found {doc.id}: \"{said['quote']}\". {said['reason']} Clear the line if that "
                                      "settles it, or ask the owner.")

    # ---- results ----------------------------------------------------------------------------

    def _close_open_lines(self) -> None:
        """If the run stops early, unfinished lines go to the owner. They are never paid by default."""
        if self.gate.plan and not self.done:
            for n in self.gate.missing():
                v = self.gate.ask(n, "The audit stopped before this line was checked.")
                self.gate.accept(v)
                self._emit_verdict(v)

    def _emit_verdict(self, v: Verdict) -> None:
        self._save()  # first, so that a line shown as finished is never lost
        self.emit("verdict", self.describe(v))

    def describe(self, v: Verdict) -> dict:
        return {"line_no": v.line_no, "item": self.gate.plan.lines[v.line_no].item, "kind": v.kind, "claim": v.claim,
                "label": CLAIMS[v.claim][0] if v.claim else "", "amount": str(v.amount), "working": v.working,
                "note": v.note, "facts": [asdict(f) for f in v.facts]}

    def result(self) -> dict:
        if not self.gate.plan:
            return {"complete": False, "verdicts": [], "totals": {}, "stats": self.stats}
        return {"complete": self.done, "verdicts": [self.describe(v) for v in self.gate.verdicts],
                "totals": {k: str(v) for k, v in self.gate.totals().items()}, "stats": self.stats}


def _number(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", "").lstrip("$€£").strip())
    except InvalidOperation:
        return None

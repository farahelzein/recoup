"""The dispute email. The model writes it, and every number and reference in it must come from a proven finding."""
from __future__ import annotations

import json
import re
from decimal import Decimal

from .documents import Library, number, numbers
from .llm import text_of
from .prompts import LETTER
from .tracing import Tracing

_REF = re.compile(r"\b[A-Z]{2,}[A-Z0-9]*-[A-Z0-9-]+\b")


def worked_out(f: dict, alone: bool) -> dict:
    """The in-between numbers a person would naturally mention, worked out here so that the model never has to."""
    value = {x["role"]: number(x["value"]) for x in f["facts"] if x["value"]}
    received = sum((number(x["value"]) for x in f["facts"] if x["role"] == "received_qty"), Decimal(0))
    out = {}
    if f["claim"] == "price_above_agreed":
        out["overcharge per unit"] = value["billed_price"] - value["agreed_price"]
    if f["claim"] == "short_delivery":
        out["units billed but not received"] = value["billed_qty"] - received
    if alone and f["claim"] in ("price_above_agreed", "math_error", "fee_above_cap", "missed_volume_discount"):
        out["correct charge for this line"] = value["line_total"] - Decimal(f["amount"])
    return {k: str(v) for k, v in out.items()}


def fact_sheet(library: Library, invoice_id: str, findings: list[dict]) -> dict:
    total, lines = sum(Decimal(f["amount"]) for f in findings), [f["line_no"] for f in findings]
    return {"supplier": library.supplier, "invoice": invoice_id, "credit_requested": str(total), "differences": [
        {"item": f["item"], "problem": f["label"], "amount": f["amount"], "working": f["working"],
         "worked_out": worked_out(f, lines.count(f["line_no"]) == 1),
         "evidence": [{"document": x["doc_id"], "says": x["quote"].strip(), "value": x["value"]} for x in f["facts"]]}
        for f in findings]}


def problems(body: str, sheet: dict) -> list[str]:
    """Every number, reference and percentage in the letter that the evidence does not contain."""
    source = json.dumps(sheet)
    known = {Decimal(n) for n in numbers(source)} | {Decimal(len(sheet["differences"]))}
    refs = set(_REF.findall(source.upper()))
    plain = _REF.sub(" ", body)
    bad = [f"the number {n}" for n in numbers(plain) if Decimal(n) not in known]
    bad += [f"the reference {r}" for r in _REF.findall(body) if r.upper() not in refs]
    if Decimal(sheet["credit_requested"]) not in {Decimal(n) for n in numbers(plain)}:
        bad.append(f"the credit requested, {sheet['credit_requested']}, is missing")
    return bad


def template(sheet: dict) -> str:
    """A plain letter built only from the facts, used when the model's letter keeps failing its checks."""
    parts = [f"Hello,\n\nWe have checked invoice {sheet['invoice']} against our paperwork and found these differences."]
    for d in sheet["differences"]:
        docs = ", ".join(dict.fromkeys(e["document"] for e in d["evidence"]))
        parts.append(f"{d['item']}: {d['problem'].lower()}. {d['working']} = {d['amount']} (see {docs}).")
    parts.append(f"Please send us a credit note for {sheet['credit_requested']}. If we have missed something, tell us and we will look "
                 "again.\n\nKind regards,")
    return "\n\n".join(parts)


def draft(library: Library, invoice_id: str, findings: list[dict], model, tracing: Tracing, judge=None) -> dict:
    """Write the email, check its facts with code, then have `judge` score what it says.

    The code catches a number that is not in the evidence. Only the judge catches a real number used wrongly, such as
    calling the overcharge the invoice's total. Either one sends the draft back.
    """
    sheet = fact_sheet(library, invoice_id, findings)
    messages = [{"role": "user", "content": json.dumps(sheet, indent=1)}]
    rejected: list[list[str]] = []

    def score(body: str) -> dict:
        if not judge:
            return {}
        with tracing.span("score_letter", "EVALUATOR", input=body) as s:
            scores = judge(body, sheet)
            s.output(scores)
        return scores

    with tracing.span("draft_letter", "CHAIN", input=sheet) as span:
        for _ in range(3):
            reply = model("write_letter", LETTER, messages)
            body, scores = text_of(reply), {}
            bad = problems(body, sheet)
            with tracing.span("letter_gate", "GUARDRAIL", input=body) as g:
                g.guardrail("letter_gate", not bad, "; ".join(bad))
            if not bad:
                scores = score(body)
                bad = [f"{k.replace('_', ' ')}: {v['reason']}" for k, v in scores.items() if v.get("score") is not None
                       and float(v["score"]) < 0.5]
            if not bad:
                span.output(body)
                return {"body": body, "source": "model", "rejected": rejected, "scores": scores, "sheet": sheet}
            rejected.append(bad)
            messages += [{"role": "assistant", "content": reply.content},
                         {"role": "user", "content": "This letter failed its check: "
                                                     f"{'; '.join(bad)}. Rewrite it using only the facts given."}]
        body = template(sheet)
        span.output(body)
        return {"body": body, "source": "template", "rejected": rejected, "scores": score(body), "sheet": sheet}


def contact(library: Library) -> str:
    for doc in library.of_kind("contract", "amendment", "invoice"):
        if m := re.search(r"[\w.+-]+@[\w-]+\.[\w.]*\w", doc.text):
            return m.group(0)
    return ""

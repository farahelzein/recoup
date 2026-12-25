"""Future AGI's hosted judge, scoring the finished letter against the evidence it was written from.

This needs FI_API_KEY and FI_SECRET_KEY. We tried the package's free local heuristics first and dropped them: on our
letters `faithfulness` gave a true letter 0.26 and an invented one 0.40. See docs/EVALS.md.
"""
from __future__ import annotations

import os

METRICS = ("groundedness", "detect_hallucination")


def score_letter(body: str, sheet: dict) -> dict:
    if not (os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY")):
        return {}
    from fi.evals import evaluate

    context = [f"Invoice {sheet['invoice']} from {sheet['supplier']}. The differences add up to {sheet['credit_requested']}, "
               "and the customer wants a credit note for that amount."]
    for d in sheet["differences"]:
        said = " ".join(f"{e['document']} says: {e['says']}." for e in d["evidence"])
        extra = " ".join(f"The {k} is {v}." for k, v in d["worked_out"].items())
        context.append(f"{d['item']}: {d['problem']}. {d['working']} = {d['amount']}. {extra} {said}")
    out = {}
    for name in METRICS:
        try:
            r = evaluate(name, input=f"Write to {sheet['supplier']} about invoice {sheet['invoice']}.", output=body,
                         context="\n".join(context), model=os.getenv("FI_EVAL_MODEL", "turing_flash"))
        except Exception as e:  # a scoring outage must not stop the owner from sending a proven letter
            out[name] = {"error": f"{type(e).__name__}: {e}"}
            continue
        ok = r.status == "completed" and r.score is not None
        out[name] = {"score": r.score, "reason": r.reason} if ok else {"error": r.error or r.reason or "no score"}
    return out

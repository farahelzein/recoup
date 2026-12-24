"""Run the real agent on the eighteen cases and score it. This calls Claude and costs money.

    python -m evals.run_evals                  the agent as shipped
    python -m evals.run_evals --compare        also run it with the proof gate switched off
    python -m evals.run_evals --cases clean,short_delivery
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

from recoup import letters
from recoup.agent import Audit
from recoup.documents import Document, Library
from recoup.llm import Claude
from recoup.scores import score_letter
from recoup.tracing import Tracing

from .cases import CASES, Case

OUT = Path("evals/results")


def grade(case: Case, result: dict) -> dict:
    """Compare what the owner would see with the truth, line by line."""
    right, false_accusation, missed = 0, Decimal(0), Decimal(0)
    for n, want in case.answer.items():
        mine = [v for v in result["verdicts"] if v["line_no"] == n]
        said = sum((Decimal(v["amount"]) for v in mine if v["kind"] == "dispute"), Decimal(0))
        true = sum((Decimal(a) for a in want[1].values()), Decimal(0)) if want[0] == "dispute" else Decimal(0)
        kinds = {v["kind"] for v in mine}
        right += said == true and (want[0] in kinds)
        false_accusation += max(said - true, Decimal(0))
        if "ask" not in kinds:
            missed += max(true - said, Decimal(0))
    return {"lines": len(case.answer), "right": right, "false_accusation": str(false_accusation), "missed": str(missed)}


def run_case(case: Case, enforce: bool) -> dict:
    tracing = Tracing(OUT / "traces" / ("gate" if enforce else "no_gate") / case.name)
    lib = Library("Harbor Paper Supply", [Document(k.split("__")[1], k.split("__")[0], t) for k, t in case.docs.items()])
    model = Claude(tracing)
    try:
        audit = Audit(lib, case.invoice, case.rulings, model, tracing, enforce=enforce).run()
        result = audit.result()
        out = {"case": case.name, "about": case.about, **grade(case, result), **result["stats"], "result": result}
        found = [v for v in result["verdicts"] if v["kind"] == "dispute"]
        if found and enforce:
            letter = letters.draft(lib, case.invoice, found, model, tracing)
            out["letter"] = {"source": letter["source"], "rejected": letter["rejected"], "body": letter["body"]}
            out["future_agi"] = score_letter(letter["body"], letter["sheet"])
        return out
    finally:
        tracing.close()


def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser()
    p.add_argument("--compare", action="store_true")
    p.add_argument("--cases", default="")
    a = p.parse_args()
    names = set(filter(None, a.cases.split(",")))
    cases = [c for c in CASES if not names or c.name in names]
    OUT.mkdir(parents=True, exist_ok=True)
    for enforce in ([True, False] if a.compare else [True]):
        label = "with the proof gate" if enforce else "without the proof gate"
        with ThreadPoolExecutor(4) as pool:
            rows = list(pool.map(lambda c: run_case(c, enforce), cases))
        print(f"\n{label}\n{'case':<26}{'lines right':>12}{'false accusation':>18}{'missed':>9}{'rejected':>10}{'grounded':>10}")
        for r in rows:
            grounded = r.get("future_agi", {}).get("groundedness", {}).get("score", "")
            print(f"{r['case']:<26}{r['right']:>9}/{r['lines']}{r['false_accusation']:>18}{r['missed']:>9}{r['rejected']:>10}"
                  f"{grounded!s:>10}")
        total = {"lines": sum(r["lines"] for r in rows), "right": sum(r["right"] for r in rows),
                 "false_accusation": str(sum(Decimal(r["false_accusation"]) for r in rows)),
                 "missed": str(sum(Decimal(r["missed"]) for r in rows))}
        print(f"{total['right']} of {total['lines']} lines right, {total['false_accusation']} falsely accused, "
              f"{total['missed']} missed")
        name = "agent.json" if enforce else "agent_without_gate.json"
        (OUT / name).write_text(json.dumps({"total": total, "cases": rows}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

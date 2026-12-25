"""Run the real agent on the eighteen cases and score it. This calls Claude and costs money.

    python -m evals.run_evals                  the agent as shipped
    python -m evals.run_evals --compare        also run it with the proof gate switched off
    python -m evals.run_evals --gate off       run only that second half
    python -m evals.run_evals --cases clean,short_delivery
    python -m evals.run_evals --compare --repeat 5   every case five times, because one run proves little

Set RECOUP_MODEL to test another model. Its results go to a file of its own.
"""
from __future__ import annotations

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

from recoup import letters
from recoup.agent import Audit
from recoup.documents import Document, Library
from recoup.llm import DEFAULT_MODEL, Claude
from recoup.scores import score_letter
from recoup.tracing import Tracing

from .cases import CASES, Case

OUT = Path("evals/results")
PRICES = {  # dollars per million tokens
    "claude-opus-5-6": {"input": 4, "output": 20, "cache_read": 0.20, "cache_write": 5},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},  # prompts under 100K tokens
}


def label(enforce: bool) -> str:
    model = os.getenv("RECOUP_MODEL", DEFAULT_MODEL)
    return "agent" + ("" if model == DEFAULT_MODEL else f"_{model}") + ("" if enforce else "_without_gate")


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


def cost(trace: Path) -> float | None:
    """What the run's Claude calls cost, or None when a model answered whose price is not listed above."""
    spans = [json.loads(row)["attributes"] for row in trace.read_text(encoding="utf-8").splitlines()] if trace.exists() else []
    calls = [a for a in spans if "gen_ai.request.model" in a]
    if any(a["gen_ai.response.model"] not in PRICES for a in calls):
        return None
    return round(sum(a.get(f"gen_ai.usage.{kind}_tokens", 0) * price for a in calls
                     for kind, price in PRICES[a["gen_ai.response.model"]].items()) / 1e6, 4)


def try_case(case: Case, enforce: bool, turn: int = 1) -> dict:
    """One failed case must not lose the results of the others. It is reported as failed, never skipped."""
    folder = OUT / "traces" / label(enforce) / (case.name if turn == 1 else f"{case.name}-{turn}")
    (folder / "trace.jsonl").unlink(missing_ok=True)
    try:
        out = run_case(case, enforce, folder)
    except Exception as e:
        out = {"case": case.name, "failed": f"{type(e).__name__}: {e}"[:300]}
    return out | {"turn": turn, "cost": cost(folder / "trace.jsonl")}


def run_case(case: Case, enforce: bool, folder: Path) -> dict:
    tracing = Tracing(folder)
    lib = Library("Harbor Paper Supply", [Document(k.split("__")[1], k.split("__")[0], t) for k, t in case.docs.items()])
    model = Claude(tracing)
    try:
        audit = Audit(lib, case.invoice, case.rulings, model, tracing, enforce=enforce).run()
        result = audit.result()
        out = {"case": case.name, "about": case.about, **grade(case, result), **result["stats"], "result": result}
        found = [v for v in result["verdicts"] if v["kind"] == "dispute"]
        if found and enforce:
            letter = letters.draft(lib, case.invoice, found, model, tracing, score_letter)
            out["letter"] = {"source": letter["source"], "rejected": letter["rejected"], "body": letter["body"]}
            out["future_agi"] = letter["scores"]
        return out
    finally:
        tracing.close()


def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser()
    p.add_argument("--compare", action="store_true")
    p.add_argument("--gate", choices=["on", "off"], default="on")
    p.add_argument("--cases", default="")
    p.add_argument("--repeat", type=int, default=1)
    a = p.parse_args()
    names = set(filter(None, a.cases.split(",")))
    cases = [c for c in CASES if not names or c.name in names]
    OUT.mkdir(parents=True, exist_ok=True)
    for enforce in ([True, False] if a.compare else [a.gate == "on"]):
        title = "with the proof gate" if enforce else "without the proof gate"
        with ThreadPoolExecutor(4) as pool:
            every = list(pool.map(lambda job: try_case(job[0], enforce, job[1]),
                                  [(c, turn) for turn in range(1, a.repeat + 1) for c in cases]))
        rows, failed = [r for r in every if "failed" not in r], [r for r in every if "failed" in r]
        print(f"\n{title}\n{'case':<26}{'lines right':>12}{'false accusation':>18}{'missed':>9}{'rejected':>10}{'grounded':>10}")
        for r in rows:
            grounded = r.get("future_agi", {}).get("groundedness", {}).get("score", "")
            print(f"{r['case']:<26}{r['right']:>9}/{r['lines']}{r['false_accusation']:>18}{r['missed']:>9}{r['rejected']:>10}"
                  f"{grounded!s:>10}")
        for r in failed:
            print(f"{r['case']:<26} FAILED {r['failed']}")
        costs = [r["cost"] for r in every]
        total = {"cases": len(rows), "failed": len(failed), "rejected": sum(r["rejected"] for r in rows),
                 "all_right": sum(r["right"] == r["lines"] for r in rows), "cost": None if None in costs else round(sum(costs), 2),
                 "lines": sum(r["lines"] for r in rows), "right": sum(r["right"] for r in rows),
                 "false_accusation": str(sum(Decimal(r["false_accusation"]) for r in rows)),
                 "missed": str(sum(Decimal(r["missed"]) for r in rows))}
        print(f"{total['all_right']} of {total['cases']} invoices fully right, {total['right']} of {total['lines']} lines right, "
              f"{total['false_accusation']} falsely accused, {total['missed']} missed, {total['rejected']} claims rejected, {len(failed)} cases failed, "
              + (f"${total['cost']:.2f} of Claude calls" if total["cost"] is not None else "cost unknown"))
        (OUT / f"{label(enforce)}.json").write_text(json.dumps({"total": total, "cases": every}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

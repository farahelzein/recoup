import json

import pytest

from evals.cases import CASES, PAPER, SA, row_of
from recoup import letters
from recoup.agent import Audit
from recoup.tracing import Tracing
from tests.scripted import Scripted
from tests.test_gate import case, library


def audit(c, tmp_path, enforce=True, **script):
    events = []
    model = Scripted(c, **script)
    a = Audit(library(c), c.invoice, c.rulings, model, Tracing(tmp_path), lambda k, d: events.append((k, d)), enforce)
    return a.run(), events, model


def disputed(result):
    return {(v["line_no"], v["claim"]): v["amount"] for v in result["verdicts"] if v["kind"] == "dispute"}


@pytest.mark.parametrize("c", CASES, ids=lambda c: c.name)
def test_loop_reaches_the_right_answer(c, tmp_path):
    a, _, _ = audit(c, tmp_path)
    want = {(n, k): v for n, w in c.answer.items() if w[0] == "dispute" for k, v in w[1].items()}
    assert a.done and disputed(a.result()) == want and a.stats["rejected"] == 0


def false_accusation(c):
    line = row_of(c.docs["invoice__INV-2041"], PAPER)
    facts = [{"role": r, "doc_id": "INV-2041", "quote": line, "value": v}
             for r, v in (("billed_qty", "40"), ("billed_price", "14.50"), ("line_total", "580.00"))]
    facts.append({"role": "agreed_price", "doc_id": "SA-2026", "quote": row_of(c.docs[SA], PAPER), "value": "13.20"})
    return [("dispute", {"line_no": 1, "claim": "price_above_agreed", "facts": facts, "expected_amount": "52.00"})]


def test_false_accusation_is_blocked_then_corrected(tmp_path):
    a, events, _ = audit(case("trap_amended_price"), tmp_path, first=[false_accusation(case("trap_amended_price"))])
    assert a.stats["rejected"] == 1 and disputed(a.result()) == {}
    assert next(d for k, d in events if k == "rejected")["rule"] == "superseded"


def test_without_the_gate_the_same_mistake_reaches_the_owner(tmp_path):
    c = case("trap_amended_price")
    a, _, _ = audit(c, tmp_path, enforce=False, first=[false_accusation(c)])
    assert disputed(a.result()) == {(1, "price_above_agreed"): "52.00"}


def test_reviewer_needs_a_real_quote_to_refute(tmp_path):
    c = case("price_over_contract")
    made_up = {"verdict": "refute", "doc_id": "SA-2026", "quote": "Prices may rise at any time", "reason": "Allowed."}
    a, events, _ = audit(c, tmp_path, reviews=[made_up])
    assert disputed(a.result()) == {(1, "price_above_agreed"): "52.00"}
    assert next(d for k, d in events if k == "review")["ignored"]


def test_grounded_refutation_sends_the_line_to_the_owner(tmp_path):
    c = case("price_over_contract")
    c = type(c)(**{**c.__dict__, "docs": c.docs | {"email__EM-7": "From: owner\nWe agree to 14.50 for this one order.\n"}})
    real = {"verdict": "refute", "doc_id": "EM-7", "quote": "We agree to 14.50 for this one order.", "reason": "Agreed by email."}
    a, _, _ = audit(c, tmp_path, reviews=[real])
    assert a.stats["refuted"] == 1 and disputed(a.result()) == {}
    assert [v["kind"] for v in a.result()["verdicts"] if v["line_no"] == 1] == ["ask"]


def test_a_run_that_dies_never_pays_unchecked_lines(tmp_path):
    from recoup.llm import ModelStopped
    c = case("clean")
    model = Scripted(c)

    def dies(name, system, messages, **kw):
        if len(model.turns) == 2:
            raise ModelStopped("refusal")
        return model(name, system, messages, **kw)

    a = Audit(library(c), c.invoice, [], dies, Tracing(tmp_path)).run()
    t = a.result()["totals"]
    assert not a.done and t["ask"] == "366.00" and t["pay"] == "528.00"


def test_bad_tool_input_is_returned_to_the_model(tmp_path):
    a, _, _ = audit(case("clean"), tmp_path, first=[[("dispute", {"line_no": "x"})], [("no_such_tool", {})]])
    assert a.done


def test_trace_is_written(tmp_path):
    audit(case("price_over_contract"), tmp_path)
    spans = [json.loads(l) for l in (tmp_path / "trace.jsonl").read_text().splitlines()]
    names = [s["name"] for s in spans]
    root = next(s for s in spans if s["name"] == "audit_invoice")
    assert root["parent"] is None and {"set_plan", "dispute", "supplier_advocate", "finish"} <= set(names)
    assert root["attributes"]["gen_ai.span.kind"] == "AGENT"


def test_letter_with_an_invented_number_is_rewritten(tmp_path):
    c = case("price_over_contract")
    a, _, _ = audit(c, tmp_path)
    found = [v for v in a.result()["verdicts"] if v["kind"] == "dispute"]
    bad = "Hello, please credit 52.00 within 14 days. Kind regards,"
    good = "Hello, INV-2041 bills CP-A480 at 14.50. Agreement SA-2026 says 13.20. Please credit 52.00. Kind regards,"
    out = letters.draft(a.library, c.invoice, found, Scripted(c, letters=[bad, good]), Tracing(tmp_path))
    assert out["source"] == "model" and out["body"] == good and out["rejected"] == [["the number 14"]]
    out = letters.draft(a.library, c.invoice, found, Scripted(c, letters=[bad, bad, bad]), Tracing(tmp_path))
    assert out["source"] == "template" and not letters.problems(out["body"], out["sheet"])


@pytest.mark.parametrize("name, sentence", [
    ("price_over_contract", "The difference of 1.30 per box across 40 boxes comes to 52.00."),
    ("short_delivery", "That leaves 6 boxes billed but not received, which at 13.20 each comes to 79.20."),
    ("line_math", "INV-2041 shows a quantity of 40 at a unit price of 13.20, which comes to 528.00. Please credit 54.00."),
    ("two_problems_one_line", "The difference of 1.30 per box comes to 52.00. The 6 boxes not received come to 79.20. In all, 131.20."),
])
def test_true_sentences_from_the_first_live_run_are_not_blocked(name, sentence, tmp_path):
    """The live traces showed the letter gate rejecting correct subtractions, so the code now works them out itself."""
    c = case(name)
    a, _, _ = audit(c, tmp_path)
    sheet = letters.fact_sheet(a.library, c.invoice, [v for v in a.result()["verdicts"] if v["kind"] == "dispute"])
    assert letters.problems(sentence, sheet) == []
    wrong = sentence.replace("1.30", "1.40").replace(" 6 boxes", " 7 boxes").replace("528.00", "582.10")
    assert wrong != sentence and letters.problems(wrong, sheet)


def test_a_real_number_used_wrongly_is_caught_by_the_judge(tmp_path):
    """From a live run: Haiku called the 52.00 overcharge the invoice's total. The number is in the evidence, so code passes it."""
    c = case("price_over_contract")
    a, _, _ = audit(c, tmp_path)
    found = [v for v in a.result()["verdicts"] if v["kind"] == "dispute"]
    wrong = "Thank you for invoice INV-2041, which totals 52.00. Please send a credit note for 52.00. Kind regards,"
    good = "On invoice INV-2041 the difference is 52.00. Please send a credit note for 52.00. Kind regards,"

    def judge(body, sheet):
        ok = "which totals" not in body
        return {"groundedness": {"score": 1.0 if ok else 0.0, "reason": "ok" if ok else "52.00 is not the invoice total"}}

    out = letters.draft(a.library, c.invoice, found, Scripted(c, letters=[wrong, good]), Tracing(tmp_path), judge)
    assert letters.problems(wrong, out["sheet"]) == []
    assert out["body"] == good and out["rejected"] == [["groundedness: 52.00 is not the invoice total"]]
    out = letters.draft(a.library, c.invoice, found, Scripted(c, letters=[wrong]), Tracing(tmp_path),
                        lambda *_: {"groundedness": {"error": "timeout"}})
    assert out["body"] == wrong  # a scoring outage does not block the owner


def test_without_the_gate_the_agent_is_not_told_which_claims_failed(tmp_path):
    c = case("trap_amended_price")
    wrong = false_accusation(c)
    a, _, model = audit(c, tmp_path, enforce=False, first=[wrong, wrong])
    assert disputed(a.result()) == {(1, "price_above_agreed"): "52.00"}
    assert len([v for v in a.result()["verdicts"] if v["kind"] == "dispute"]) == 1
    assert "not verified" not in str(model.seen)

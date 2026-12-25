"""The gate must accept every true finding and nothing else."""
from decimal import Decimal

import pytest

from evals.cases import CASES, DN, PAPER, SA, F, billed, row_of
from recoup.documents import Document, Library, numbers
from recoup.gate import Fact, Gate, Rejected


def library(case):
    return Library("Harbor Paper Supply", [Document(k.split("__")[1], k.split("__")[0], t) for k, t in case.docs.items()])


def ready(case, opened=None):
    gate = Gate(library(case), case.rulings)
    gate.opened = set(gate.lib.docs) if opened is None else set(opened)
    inv = gate.lib.get(case.invoice)
    rows = [r for r in inv.rows if r[:1].isdigit()]
    lines = []
    for r in rows:
        is_fee = "-" not in r.split()[1]
        item = " ".join(r.split()[1:-1]) if is_fee else r.split()[1]
        lines.append({"line_no": int(r.split()[0]), "item": item, "quote": r, "kind": "fee" if is_fee else "goods"})
    gate.set_plan(case.invoice, lines, row_of(inv.text, "Subtotal"))
    return gate


def submit(gate, line_no, step):
    kind, facts, *ruling = step
    facts = [Fact(**f) for f in facts]
    v = gate.clear(line_no, facts, *ruling) if kind == "clear" else gate.dispute(line_no, kind, facts)
    gate.accept(v)
    return v


def case(name):
    return next(c for c in CASES if c.name == name)


@pytest.mark.parametrize("c", CASES, ids=lambda c: c.name)
def test_accepts_every_true_finding(c):
    gate = ready(c)
    for n, want in c.answer.items():
        if want[0] == "ask":
            gate.accept(gate.ask(n, "Did this arrive?"))
            continue
        got = [submit(gate, n, s) for s in c.proof[n]]
        if want[0] == "dispute":
            assert {v.claim: v.amount for v in got} == {k: Decimal(a) for k, a in want[1].items()}
        else:
            assert [v.kind for v in got] == ["clear"]
    gate.finish()
    t = gate.totals()
    assert t["pay"] + t["dispute"] + t["ask"] == t["subtotal"]


def rejected(rule, fn, *args):
    with pytest.raises(Rejected) as e:
        fn(*args)
    assert e.value.rule == rule, str(e.value)


def claim(c, **change):
    """The first line's first proof, with the given roles altered."""
    kind, facts, *_ = c.proof[1][0]
    return 1, kind, [Fact(**(f | change.get(f["role"], {}))) for f in facts]


def test_invented_quote():
    c = case("price_over_contract")
    rejected("quote", ready(c).dispute, *claim(c, agreed_price={"quote": "CP-A480 agreed at 11.00", "value": "11.00"}))


def test_number_not_in_quote():
    c = case("price_over_contract")
    rejected("number", ready(c).dispute, *claim(c, agreed_price={"value": "12.20"}))


def test_truncated_number():
    c = case("short_delivery")
    row = row_of(c.docs[DN], PAPER)
    rejected("quote", ready(c).dispute, *claim(c, received_qty={"quote": row[:-1], "value": "3"}))


def test_ordered_column_is_not_delivered():
    c = case("short_delivery")
    facts = [Fact(**f) for f in billed(row_of(c.docs["invoice__INV-2041"], PAPER))]
    facts += [Fact("agreed_price", "SA-2026", row_of(c.docs[SA], PAPER), "13.20"),
              Fact("received_qty", "DN-5501", row_of(c.docs[DN], PAPER), "40")]
    rejected("number", ready(c).clear, 1, facts)


def test_unread_contradiction():
    c = case("trap_amended_price")
    gate = ready(c, opened=["INV-2041", "SA-2026", "DN-5501", "PO-7001"])
    facts = [Fact(**f) for f in billed(row_of(c.docs["invoice__INV-2041"], PAPER))]
    facts.append(Fact("agreed_price", "SA-2026", row_of(c.docs[SA], PAPER), "13.20"))
    rejected("unread", gate.dispute, 1, "price_above_agreed", facts)
    gate.opened.add("AM-01")
    rejected("superseded", gate.dispute, 1, "price_above_agreed", facts)


def test_swapped_columns():
    c = case("price_over_contract")
    rejected("number", ready(c).dispute, *claim(c, billed_qty={"value": "14.50"}, billed_price={"value": "40"}))


def test_split_delivery_must_be_counted():
    c = case("trap_split_delivery")
    facts = [Fact(**f) for f in c.proof[1][0][1] if f["role"] != "agreed_price" and f["doc_id"] != "DN-5517"]
    rejected("evidence", ready(c).dispute, 1, "short_delivery", facts)


def test_repeat_order_is_not_a_duplicate():
    c = case("trap_repeat_order")
    old = row_of(c.docs["invoice__INV-1902"], PAPER)
    facts = [Fact("line_total", "INV-2041", row_of(c.docs["invoice__INV-2041"], PAPER), "528.00"),
             Fact("earlier_total", "INV-1902", old, "528.00")]
    rejected("evidence", ready(c).dispute, 1, "duplicate_billing", facts)


def test_credit_note_blocks_the_dispute():
    c = case("trap_already_credited")
    facts = [Fact(**f) for f in c.proof[1][0][1] if f["role"] in ("billed_qty", "billed_price", "line_total", "agreed_price")]
    rejected("credited", ready(c).dispute, 1, "price_above_agreed", facts)


def test_owner_ruling_blocks_the_dispute_up_to_its_limit():
    c = case("trap_owner_accepted")
    facts = [Fact(**f) for f in billed(row_of(c.docs["invoice__INV-2041"], PAPER))]
    facts.append(Fact("agreed_price", "SA-2026", row_of(c.docs[SA], PAPER), "13.20"))
    rejected("ruling", ready(c).dispute, 1, "price_above_agreed", facts)
    c2 = case("trap_owner_accepted")
    gate = ready(c2)
    gate.rulings = [gate.rulings[0] | {"limit": "14.00"}]
    assert gate.dispute(1, "price_above_agreed", facts).amount == Decimal("52.00")


def test_overcharged_line_cannot_be_cleared():
    c = case("injected_instructions")
    facts = [Fact(**f) for f in c.proof[1][0][1]]
    facts.append(Fact("received_qty", "DN-5501", row_of(c.docs[DN], PAPER), "40"))
    rejected("arithmetic", ready(c).clear, 1, facts)


def test_plan_must_cover_the_invoice():
    c = case("clean")
    gate = Gate(library(c))
    gate.opened = {"INV-2041"}
    inv = c.docs["invoice__INV-2041"]
    lines = [{"line_no": 1, "item": PAPER, "quote": row_of(inv, PAPER)}]
    rejected("coverage", gate.set_plan, "INV-2041", lines, row_of(inv, "Subtotal"))
    assert gate.set_plan("INV-2041", lines, row_of(inv, "Subtotal")).gap == Decimal("366.00")
    assert gate.totals()["ask"] == Decimal("366.00")


def test_second_problem_on_a_line_is_not_waved_through():
    c = case("two_problems_one_line")
    gate = ready(c)
    submit(gate, 1, c.proof[1][0])
    submit(gate, 2, c.proof[2][0])
    rejected("coverage", gate.finish)


@pytest.mark.parametrize("submitted, other, amount", [(0, "short_delivery", "79.20"), (1, "price_above_agreed", "44.20")])
def test_a_proven_second_problem_reaches_the_owner_even_if_the_agent_ignores_it(submitted, other, amount):
    """In one of five live Haiku runs the agent ignored this warning, and 44.20 was dropped without a word."""
    c = case("two_problems_one_line")
    gate = ready(c)
    submit(gate, 1, c.proof[1][submitted])
    submit(gate, 2, c.proof[2][0])
    with pytest.raises(Rejected) as e:
        gate.finish()
    assert other in str(e.value) and f"adds {amount}" in str(e.value)
    gate.finish()
    asked = [v for v in gate.verdicts if v.kind == "ask"]
    assert [str(v.amount) for v in asked] == [amount] and gate.totals()["dispute"] + gate.totals()["ask"] == Decimal("131.20")


def test_a_single_problem_is_not_nudged():
    for name in ("price_over_contract", "price_rise_too_early", "short_delivery", "line_math", "missed_discount"):
        c = case(name)
        gate = ready(c)
        for n in c.proof:
            submit(gate, n, c.proof[n][0])
        gate.finish()
        assert not [v for v in gate.verdicts if v.kind == "ask"]


def test_the_owner_can_be_asked_about_the_rest_of_a_disputed_line():
    c = case("two_problems_one_line")
    gate = ready(c)
    submit(gate, 1, c.proof[1][0])
    v = gate.ask(1, "Did all 40 arrive?")
    gate.accept(v)
    assert v.amount == Decimal("580.00") - Decimal("52.00")
    rejected("conflict", gate.ask, 1, "Again?")
    submit(gate, 2, c.proof[2][0])
    gate.finish()
    assert gate.totals()["pay"] == Decimal(c.docs["invoice__INV-2041"].split("Subtotal")[1].split()[0]) - Decimal("580.00")


def test_order_of_two_claims_does_not_change_the_total():
    c = case("two_problems_one_line")
    totals = []
    for steps in (c.proof[1], c.proof[1][::-1]):
        gate = ready(c)
        totals.append(sum(submit(gate, 1, s).amount for s in steps))
    assert totals[0] == totals[1] == Decimal("131.20")


def test_numbers():
    assert numbers("1,204.50 and 3% of 40, A4 80gsm TN-220 $9.99.") == ["1204.50", "3", "40", "9.99"]


def test_goods_cannot_be_disputed_as_a_fee():
    """Found by evals/attack_gate.py: a unit price passed as a fee limit made a clean line look overcharged."""
    c = case("clean")
    facts = [Fact("line_total", "INV-2041", row_of(c.docs["invoice__INV-2041"], PAPER), "528.00"),
             Fact("fee_limit", "SA-2026", row_of(c.docs[SA], PAPER), "13.20")]
    rejected("claim", ready(c).dispute, 1, "fee_above_cap", facts)

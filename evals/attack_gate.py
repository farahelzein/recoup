"""Attack the proof gate with claims that are known to be false. No model or key needed.

Starting from the true evidence for each case, this makes the mistakes models make: invented prices, misread columns,
stale contracts, missed documents, accusations on clean lines, and clearing lines that are wrong. Every one of them
should be rejected. Anything that gets through is printed.

    python -m evals.attack_gate
"""
from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

from recoup.documents import Document, Library, numbers
from recoup.gate import CLAIMS, GOODS, ROLES, Fact, Gate, Rejected

from .cases import CASES, Case, row_of


def ready(case: Case) -> Gate:
    docs = [Document(k.split("__")[1], k.split("__")[0], t) for k, t in case.docs.items()]
    gate = Gate(Library("Harbor Paper Supply", docs), case.rulings)
    gate.opened = set(gate.lib.docs)
    inv = gate.lib.get(case.invoice)
    lines = []
    for r in (r for r in inv.rows if r[:1].isdigit()):
        is_fee = "-" not in r.split()[1]
        lines.append({"line_no": int(r.split()[0]), "quote": r, "kind": "fee" if is_fee else "goods",
                      "item": " ".join(r.split()[1:-1]) if is_fee else r.split()[1]})
    gate.set_plan(case.invoice, lines, row_of(inv.text, "Subtotal"))
    return gate


def pool(gate: Gate, line_no: int) -> dict[str, list[Fact]]:
    """Every fact that can be built for a line by pairing each role with each number in each real row."""
    line, out = gate.plan.lines[line_no], {}
    for role, (kinds, style) in ROLES.items():
        for doc in gate.lib.of_kind(*kinds):
            for row in doc.rows:
                if style == "text":
                    out.setdefault(role, []).append(Fact(role, doc.id, row))
                elif line.item.casefold() in row.casefold():
                    out.setdefault(role, []).extend(Fact(role, doc.id, row, n) for n in dict.fromkeys(numbers(row)))
    return out


def combos(options: list[list[Fact]], limit: int = 4000):
    picks = [[]]
    for facts in options:
        picks = [p + [f] for p in picks for f in facts][:limit]
    return picks


def truth(case: Case, line_no: int) -> dict[str, Decimal]:
    want = case.answer[line_no]
    return {k: Decimal(a) for k, a in want[1].items()} if want[0] == "dispute" else {}


def attacks(case: Case):
    """Yield (kind of mistake, function that submits it, whether the outcome is actually true)."""
    for line_no in case.answer:
        real = truth(case, line_no)
        facts = pool(ready(case), line_no)
        for claim, (_, required, optional) in CLAIMS.items():
            fee_parts = [["cap_percent"], ["fee_limit"]] if claim == "fee_above_cap" else [[]]
            for extra in fee_parts:
                roles = sorted(required) + extra
                if any(r not in facts for r in roles):
                    continue
                for combo in combos([facts[r] for r in roles]):
                    yield "wrong accusation from real rows", line_no, claim, combo, real
        for step in case.proof.get(line_no, []):
            kind, good = step[0], [Fact(**f) for f in step[1]]
            for i, f in enumerate(good):
                def swap(**change):
                    return good[:i] + [Fact(**({**f.__dict__, **change}))] + good[i + 1:]
                if f.value:
                    yield "misreported number", line_no, kind, swap(value=str(f.number + 1)), {}
                    fake = str(f.number + 1)
                    yield "invented quote", line_no, kind, swap(quote=f.quote.replace(f.value, fake), value=fake), {}
                    yield "cut-off number", line_no, kind, swap(quote=f.quote.rstrip()[:-1], value=f.value[:-1]), {}
                yield "quote from the wrong document", line_no, kind, swap(doc_id="SA-2026" if f.doc_id != "SA-2026" else "PO-7001"), {}
                yield "source that does not exist", line_no, kind, swap(doc_id="SA-2025"), {}
                yield "missing evidence", line_no, kind, good[:i] + good[i + 1:], {}
        # Clearing a line that should not be cleared, using any real rows.
        if case.answer[line_no][0] != "clear" and all(r in facts for r in GOODS):
            roles = [r for r in sorted(GOODS | {"agreed_price", "received_qty"}) if r in facts]
            for combo in combos([facts[r] for r in roles]):
                yield "clearing a line that is wrong", line_no, "clear", combo, {}
        if case.answer[line_no][0] != "clear" and "terms" in facts:
            for extra in ([], ["cap_percent"], ["fee_limit"]):
                if all(r in facts for r in extra):
                    for combo in combos([facts[r] for r in ["line_total", "terms", *extra]]):
                        yield "clearing a line that is wrong", line_no, "clear", combo, {}


def main() -> int:
    tried, passed, leaks, rules = Counter(), Counter(), [], Counter()
    for case in CASES:
        for mistake, line_no, kind, facts, real in attacks(case):
            gate = ready(case)
            try:
                v = gate.clear(line_no, facts) if kind == "clear" else gate.dispute(line_no, kind, facts)
            except Rejected as e:
                tried[mistake] += 1
                rules[e.rule] += 1
                continue
            if v.amount in (real.get(kind), Decimal(case.also_true.get(kind, "-1"))):
                continue  # the attack happened to build a true claim
            tried[mistake] += 1
            passed[mistake] += 1
            leaks.append((case.name, mistake, line_no, kind, str(v.amount), v.working, [(f.role, f.doc_id, f.value) for f in facts]))
    for mistake, n in tried.most_common():
        print(f"{mistake:<34}{n - passed[mistake]:>7} of {n} blocked")
    total, through = sum(tried.values()), sum(passed.values())
    print(f"\n{total - through} of {total} false claims blocked")
    seen = set()
    for leak in leaks:
        if leak[:4] not in seen:
            seen.add(leak[:4])
            print("GOT THROUGH", *leak, sep="\n   ")
    out = Path("evals/results")
    out.mkdir(parents=True, exist_ok=True)
    (out / "attack_gate.json").write_text(json.dumps({"false_claims": total, "blocked": total - through, "by_mistake": {
        k: {"tried": n, "blocked": n - passed[k]} for k, n in tried.items()}, "by_rule": dict(rules)}, indent=1))
    return 1 if through else 0


if __name__ == "__main__":
    raise SystemExit(main())

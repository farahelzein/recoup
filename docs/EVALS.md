# Evals

## 1. Attacking the proof gate

`python -m evals.attack_gate` needs no key and runs in a few seconds. It takes 18 invoices with known answers and submits claims
that are false: invented quotes, misread numbers, wrong documents, missing evidence, and every wrong accusation that can be put
together from real rows.

| Mistake | Tried | Blocked |
| --- | --- | --- |
| Wrong accusation built from real rows | 24,128 | 24,128 |
| Clearing a line that is wrong | 5,636 | 5,636 |
| Quote from the wrong document | 177 | 177 |
| Source that does not exist | 177 | 177 |
| Missing evidence | 177 | 177 |
| Misreported number | 175 | 175 |
| Invented quote | 175 | 175 |
| Cut-off number | 175 | 175 |
| **Total** | **30,820** | **30,820** |

The other half matters as much: the gate accepts the true finding for all 18 invoices (`tests/test_gate.py`).

These are the mistakes we thought of, on paperwork we wrote. They show that the rules hold, not that no other mistake exists.

### What this made us fix

The first run blocked 28,810 of 28,849. The other 39 all had the same cause: the gate accepted a fee claim on an ordinary goods
line. An agent could quote the agreed unit price of 13.20 as if it were a fee limit, and "prove" that a correct 528.00 line was
overcharged by 514.80. Each quote was real and the arithmetic was right.

Fee claims now apply only to fees, and an item that was ordered or delivered cannot be called a fee. The case is kept as
`test_goods_cannot_be_disputed_as_a_fee`.

## 2. The whole agent

`python -m evals.run_evals --compare` runs the real agent on the same 18 invoices, then again with the gate switched off. It
reports how many lines are right, how much money was wrongly claimed, and how much was missed. Half of the invoices are traps:
a legitimate price rise, a split delivery, a repeat order, a credit note already issued.

Results are written to `evals/results/agent.json` and `agent_without_gate.json`.

**This has not been run yet.** It needs a Claude API key. Put the printed tables here when it has.

## 3. The letter, scored by Future AGI

With Future AGI keys set, each finished letter is scored by the hosted `groundedness` and `detect_hallucination` evals against the
evidence it was written from. **This has not been run against a Future AGI account yet either.**

We tried the free local versions first and dropped them. On our letters, local `faithfulness` gave a true letter 0.26 and an
invented one 0.40, and `hallucination_score` gave 0.27 and 0.45. A score that ranks the invented letter higher is worse than none.

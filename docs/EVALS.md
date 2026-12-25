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

`python -m evals.run_evals` runs the real agent on the same 18 invoices, 39 lines in all. Half of the invoices are traps: a
legitimate price rise, a split delivery, a repeat order, a credit note already issued. Run on 25 December 2026:

| Model | Proof gate | Lines right | Wrongly claimed | Missed | Rejected by the gate | Cost |
| --- | --- | --- | --- | --- | --- | --- |
| Claude Opus 5.6, first run | on | 39 of 39 | 0.00 | 0.00 | 0 | $1.24 |
| Claude Opus 5.6, second run | on | 39 of 39 | 0.00 | 0.00 | 0 | $1.21 |
| Claude Haiku 5.5 | on | 39 of 39 | 0.00 | 0.00 | 4 | $0.04 |
| Claude Haiku 5.5 | off | 37 of 39 | 52.00 * | 0.00 | | $0.03 |

Opus made no mistake for the gate to catch, so those runs show accuracy and say nothing about the gate. Haiku, a model about 40
times cheaper, did make one. The supplier had already refunded 52.00 on a credit note, and Haiku claimed it again. With the gate on,
that claim came back with "A credit note already covers this in full", and Haiku cleared the line. With the gate off, the same
claim would have reached the owner.

\* The script printed 156.00. The other 104.00 was one correct claim that Haiku submitted three times, because our gate-off mode
answered "not verified" and it kept trying. That was a flaw in the comparison, so we do not count it. The mode now gives the same
answer to every claim. One run of each is a small sample.

The invoices are ours, short, and cleanly laid out. Real paperwork is messier.

## 3. The email, scored by Future AGI

Each finished email is scored by Future AGI's hosted `groundedness` and `detect_hallucination` evals against the evidence it was
written from. Both Opus runs scored 1.0 on both evals for all 10 emails. Haiku scored 1.0 on 9 of 10.

### What the traces and scores made us fix

**The email check was too strict.** The traces of the first Opus run showed it throwing out 6 of 10 first drafts over sentences that
were true, such as "the difference of 1.30 per box". 1.30 is 14.50 less 13.20, but it was not written in the evidence. The code now
works out those in-between numbers itself and hands them over. In the second run it threw out none of 10. The blocked sentences are
kept as tests.

**The email check missed a real mistake.** Haiku wrote "invoice INV-2041, which totals 52.00". The number is in the evidence, so our
code passed it, but 52.00 is the overcharge and not the invoice total. Future AGI scored that email 0.0 on both evals and said why.
A low score now sends the draft back with the judge's reason, and the evidence calls that number `credit_requested`, not `total`.
This was added after the runs above, so it is covered by a test but not yet by a live run.

### Why the hosted evals

We tried the free local versions first and dropped them. On our emails, local `faithfulness` gave a true email 0.26 and an invented
one 0.40, and `hallucination_score` gave 0.27 and 0.45. A score that ranks the invented email higher is worse than none.

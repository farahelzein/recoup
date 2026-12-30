# Evals

The runs with Claude in sections 2 and later were made on 25 December 2026, before the agent moved to Omega. The prompts and tools are
the same, but only the three live checks on Omega below have been run with Claude since.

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


### Cutting the agent off

`tests/test_resume.py` also needs no key. A stand-in answers in Claude's place over HTTP, so Omega and its Anthropic provider are the
real ones. The agent's process is killed at seven different moments: before and after a document is read, the plan is set and a claim is
submitted, and just before the end. In other tests the owner presses Stop, Claude's API refuses to answer, Omega's saved
conversation is deleted, a paper is changed in between, and the whole program is killed and started again.

Every time the check ends with the same totals as an undisturbed one, with no finished line lost or done twice. The resumed conversation
only ever adds to the old one, which Claude requires.

These tests found a real fault. Omega's journal rightly refuses to repeat a tool call that was cut off, and at first that ended the
check for good.

### Paperwork in other styles

`tests/test_unseen.py` has three suppliers that look nothing like the sample: an Indian tax invoice, a German one with decimal commas,
and a cleaning company that bills hours in whole amounts. The gate accepts the true findings, and refuses to accuse when dates,
prices or deliveries can be read two ways.

### Two live checks on Omega

On 29 December 2026 we ran the two things that a judge would try, with Claude Opus 5.6 on a Windows laptop. Each ran once, and the
first try is what you see here. `python -m evals.live_check killed` and `python -m evals.live_check unseen` repeat them.

| Check | Result | Time | Cost |
| --- | --- | --- | --- |
| The sample invoice, with the whole program killed after line 3 and then started again | All 7 lines right. It kept the 3 finished lines and did only the other 4 | 113 s | $0.23 |
| Four PDFs in dirhams from a supplier that is not in the sample data, with file names such as `scan_0031.pdf` | All 4 lines right: an old price, a short delivery, a delivery fee that the price list rules out, and a price rise that was agreed | 51 s | $0.11 |

The proof gate had nothing to reject in either. We wrote the second supplier's papers ourselves (`evals/unseen/`), so they show that
Recoup copes with a new layout, not with every layout.

### A live check from photos

On 30 December 2026 we ran `python -m evals.record_demo photos` once, on the same laptop. It drops three pictures of a third supplier's papers
on the page: a price agreement, a delivery note that lies on its side, and an invoice. Claude copied every word and number correctly, and all 4
lines were right: an old price, a short delivery, a fee that the agreement rules out, and one correct line. It took 95 s and $0.20, and
the proof gate had nothing to reject.

The pictures (`evals/unseen_photos/`) are made by computer to look like phone photos: at an angle, in uneven light, with a shadow. Creased
paper, handwriting and bad focus have not been tried.

## 2. The whole agent

`python -m evals.run_evals` runs the real agent on the same 18 invoices, 39 lines in all. Half of the invoices are traps: a
legitimate price rise, a split delivery, a repeat order, a credit note already issued. Run on 25 December 2026:

| Model | Runs of each invoice | Proof gate | Invoices fully right | Wrongly claimed | Missed | Cost |
| --- | --- | --- | --- | --- | --- | --- |
| Claude Opus 5.6 | 2 | on | 36 of 36 | 0.00 | 0.00 | $2.45 |
| Claude Haiku 5.5 | 5 | on | 89 of 90 | 0.00 | 44.20 | $0.18 |
| Claude Haiku 5.5 | 5 | off | 85 of 90 | 156.00 | 0.00 | $0.14 |

The raw results behind this table are in `evals/results/`.

With the gate off, the agent keeps its tools and prompts, and the supplier's reviewer is off too.

**What the gate stopped.** All five wrong answers came from one invoice, where the supplier had already refunded 52.00 on a credit
note. Haiku, a model about 40 times cheaper than Opus, disputed that line in all five runs, three times for 52.00 and twice for
0.00. With the gate on it tried the same thing in all five runs, was told "A credit note already covers this in full", and cleared
the line. So the gate stopped this mistake every time. Haiku got the other 17 invoices right without it, and Opus made no mistake for
the gate to stop.

![A blocked claim in the Future AGI trace](images/2-blocked-claim.png)

**What the gate got wrong.** `two_problems_one_line` has a short delivery and a high price on the same line. In one of five runs,
44.20 went missing. The Future AGI trace shows why: Haiku had proved the short delivery, saw the high price too, worked out the 44.20
correctly and tried to ask the owner about it. The gate refused the question because the line already had a verdict, warned the agent
once, then let the audit finish. Its question also said the tool could not claim the price without counting the
6 missing boxes twice. The gate already takes that overlap off, but we had never told the agent. Now the instructions say so, the
owner can be asked about the rest of a disputed line, and the warning gives the exact amount. If the agent still ignores it, the
owner is asked anyway. These fixes came after the runs: the gate changes are covered by tests, and the new instruction has not been
run live.

![The refused question in the Future AGI trace](images/4-bug-found-in-trace.png)

An earlier single run of Haiku gave 39 of 39 lines right with the gate and 37 of 39 without. We do not use its total for wrong
claims, because the gate-off mode then answered "not verified", which made Haiku submit one correct claim three times.

The invoices are ours, short, and cleanly laid out. Real paperwork is messier.

## 3. The email, scored by Future AGI

Each finished email is scored by Future AGI's hosted `groundedness` and `detect_hallucination` evals against the evidence it was
written from. All 20 Opus emails scored 1.0 on both evals. In the first Haiku run one of 10 scored 0.0, described below. After the
fix, all 50 scored 1.0 on the first draft.

![Both scores on one email, in Future AGI](images/3-email-scores.png)

### What the traces and scores made us fix

**The email check was too strict.** The traces of the first Opus run showed it throwing out 6 of 10 first drafts over sentences that
were true, such as "the difference of 1.30 per box". 1.30 is 14.50 less 13.20, but it was not written in the evidence. The code now
works out those in-between numbers itself and hands them over. In the second run it threw out none of 10. The blocked sentences are
kept as tests.

**The email check missed a real mistake.** Haiku wrote "invoice INV-2041, which totals 52.00". The number is in the evidence, so our
code passed it, but 52.00 is the overcharge and not the invoice total. Future AGI scored that email 0.0 on both evals and said why.
A low score now sends the draft back with the judge's reason, and the evidence calls that number `credit_requested`, not `total`.
No live draft has scored low since, so the rewrite itself has only been tested with a stand-in judge.

### Why the hosted evals

We tried the free local versions first and dropped them. On our emails, local `faithfulness` gave a true email 0.26 and an invented
one 0.40, and `hallucination_score` gave 0.27 and 0.45. A score that ranks the invented email higher is worse than none.

# Submission text

**Project:** Recoup

**One line:** An agent that checks supplier invoices, and cannot accuse a supplier without proof.

**Track:** 01, Real business problems

**Stack:** Python, Claude Opus 5.6, FastAPI, SQLite, Future AGI (traceAI tracing and hosted evals)

**The problem.** Small businesses pay supplier invoices that are wrong, because checking one means comparing it with a contract,
amendments, purchase orders, delivery notes and past invoices. Nobody has time, so old prices, short deliveries, invented fees and
double billing go through.

**What it does.** Recoup reads the paperwork, checks every line, and sorts the invoice into three amounts: safe to pay,
overcharged, and waiting for your answer. Every finding links to the exact rows that prove it. The owner approves each one, and
Recoup drafts the email asking for a credit note. It remembers what the owner has accepted.

**How it avoids hallucinating.** The model never has the last word. Each claim must arrive with exact quotes, and ordinary code
checks that every quote exists in one row of a real document, that every number is in its quote, and that the agent opened every
document that could prove it wrong. Code does all the arithmetic. A second model argues the supplier's side, and its objections
need a real quote too. Saying a line is fine needs the same proof as saying it is wrong. When the paperwork does not settle a line,
Recoup asks the owner. The email is checked the same way, so it cannot contain a number that is not in an approved finding. We
attacked the checker with 30,820 false claims and it blocked them all.

**What an eval made us fix.** The first attack let 39 false claims through. All had one cause: the checker accepted a fee claim on
an ordinary goods line, so a unit price could pass as a fee limit and "prove" a 514.80 overcharge on a correct line. Fee claims now
apply only to fees, and the case is a permanent test.

**Agent design.** Planning that must add up to the invoice, nine tools, rejection and retry, an adversarial reviewer, memory with
limits, and human approval before anything leaves.

---

Fill in before submitting:

- Repository link
- Video link
- Results of `python -m evals.run_evals --compare`
- Future AGI screenshots (listed in docs/DEMO.md)

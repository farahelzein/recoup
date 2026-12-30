# Submission text

The Spaces form (dashboard, Future AGI Hacks, Project submission) closes on 7 January 2027, 11:59 PM IST. You can edit it until then.

## What the entry says, saved on 30 December 2026

**Problem statement:** Real business problems

**Track:** Best agent for a real job

**Project name:** Recoup

**Problem description:**

> Small businesses pay supplier invoices that are wrong, because checking one means comparing it with a contract, amendments,
> purchase orders, delivery notes and past invoices. Nobody has time, so old prices, short deliveries, unagreed fees and double
> billing go through.
>
> Recoup is for the owner or bookkeeper who pays those invoices. Its agent reads the paperwork, checks every line, and shows the
> exact rows that prove each overcharge. The owner approves each finding, and Recoup drafts the email asking for a credit note.
>
> It finishes the job even when it is stopped. The agent runs on Omega, which saves every step. In our live test we killed the whole
> program halfway. After a restart it finished by itself, with every line right. It also got every line right for a new supplier it
> had never seen. There are no stored answers.
>
> Ordinary code checks every quote and number before the owner sees a claim, so the agent cannot accuse a supplier without proof.
> Future AGI traces every step, including each blocked claim. On our 18 test invoices, half of them traps, the agent got every line
> right in two runs out of two. Those two runs were before we moved it to Omega.
>
> Nothing was built before 15 December. We started on 24 December 2026.

**GitHub repository:** https://github.com/farahelzein/recoup

**Demo video:** https://drive.google.com/file/d/12OrLBmPLGs_s8BTB86NeOLrk5ci2i8qT/view?usp=sharing

**Live link:** empty. Recoup runs on the owner's computer and has no login, so do not put it on the open internet.

**Presentation:** empty.

## Longer text, for the video description or judges' questions

**Stack:** Omega, Python, Claude Opus 5.6, FastAPI, SQLite, Future AGI (traceAI tracing and hosted evals)

**What it does.** Recoup reads the paperwork, checks every line, and sorts the invoice into three amounts: safe to pay,
overcharged, and waiting for your answer. Every finding links to the exact rows that prove it. The owner approves each one, and
Recoup drafts the email asking for a credit note. It remembers what the owner has accepted.

**How it avoids hallucinating.** The model never has the last word. Each claim must arrive with exact quotes, and ordinary code
checks that every quote exists in one row of a real document, that every number is in its quote, and that the agent opened every
document that could prove it wrong. Code does all the arithmetic. A second model argues the supplier's side, and its objections
need a real quote too. Saying a line is fine needs the same proof as saying it is wrong. When the paperwork does not settle a line,
Recoup asks the owner. The email is checked the same way, so it cannot contain a number that is not in an approved finding. We
attacked the checker with 30,820 false claims and it blocked them all.

**Results.** On 18 test invoices, half of them traps, the agent got every line right in two runs out of two. We then ran a model 40
times cheaper on them, five times each. With the proof gate it accused nobody wrongly in 90 audits. Without it, it wrongly
disputed an overcharge the supplier had already refunded in all five tries, for 156.00 in total. The gate did miss one real
overcharge of 44.20 in those 90 audits, which led to the fix below.

**What Future AGI made us fix.** Its traces showed our email check throwing out 6 of 10 good drafts over true sentences, so the code
now works out those numbers itself. Its evals then caught a mistake our own check had passed: a draft that called the 52.00
overcharge the invoice's total. A low score now sends the draft back with the reason. A trace also showed the proof gate refusing a
good question about a real 44.20 overcharge, which then went missing. The owner now always hears about it. Separately, our own attack
on the claim checker let 39 false claims through with one cause, which is fixed and kept as a test.

**Agent design.** Planning that must add up to the invoice, nine tools, rejection and retry, an adversarial reviewer, memory with
limits, and human approval before anything leaves.

## For the track "Best agent for a real job"

The track asks for an agent that really uses Omega. Judges give it a new task and stop it halfway, and it has to finish the job.

**How it uses Omega.** Recoup's investigator is an Omega agent with nine tools. Omega runs the loop, calls Claude, and saves the
conversation after every step with its `DurableRunController`. If the process dies, a `DurableRunWorker` takes the run over from the last
saved step. Every tool call goes through Recoup's proof gate, which saves each verdict before the agent hears of it. So a check
can be killed at any moment and it still finishes, without losing or repeating a finished line.

**A task it has not seen.** Drop in the papers of any supplier as PDF, Word, pictures or text. There are no stored answers. In a live
run it got all four lines right for a supplier it had never seen, and in another it finished correctly after we killed the whole program
halfway.

**Before 15 December:** nothing. The first line was written on 24 December 2026, as the commit history shows.

## Before you submit

- [x] Run Recoup with Future AGI keys set, and check that the trace appears. Every project must use Future AGI.
- [x] Add the results of `python -m evals.run_evals` to docs/EVALS.md
- [x] Add the Future AGI screenshots listed in docs/DEMO.md
- [x] Check that the repository is public and has no `.env` file in it

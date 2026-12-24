# Architecture

## The idea

Checking a claim is much easier than finding one. Finding an overcharge takes judgment: which documents matter, which
clause applies, what looks odd. Checking it is mechanical, provided the claim arrives with its evidence. So the model
finds, and code checks.

## One run

1. **Plan.** The agent lists the paperwork, opens the invoice, recalls the owner's rulings, and submits every billable row with
   the checks it intends to make. The rows must add up to the subtotal.
2. **Investigate.** For each line it searches for the item code and opens what it finds.
3. **Claim.** It submits a dispute, clears the line, or asks the owner. A dispute is a claim type plus facts. A fact is a role, a
   document, an exact quote and the number in it.
4. **Gate.** Code accepts the claim or rejects it with a reason. The agent reads the reason and goes back to the paperwork.
5. **Review.** A second model call takes the supplier's side. It can only refute with a real quote. A refuted claim cannot be
   submitted again.
6. **Finish.** Refused until every line has a verdict, including the undisputed part of a disputed line.
7. **Decide.** The owner approves or accepts each finding. Accepting a price or a fee can become a standing rule with a limit.
8. **Write.** The model drafts the email from approved findings only. A draft with an unsupported number is sent back once, then
   replaced by a plain template.
9. **Send.** Only the owner's button sends. No agent tool can.

## Claims and their proof

| Claim | Evidence it needs | Amount, computed by code |
| --- | --- | --- |
| `price_above_agreed` | invoice row, price in force on the invoice date | (billed - agreed) x quantity |
| `short_delivery` | invoice row, every delivery note for the order | (billed - received) x price |
| `duplicate_billing` | both invoice rows, sharing an order number | the repeated line |
| `math_error` | invoice row | line total - quantity x price |
| `unagreed_fee` | fee row, the clause that rules it out | the fee |
| `fee_above_cap` | fee row, the clause with the limit | fee - limit |
| `missed_volume_discount` | invoice row, the discount clause | line total x discount |

## What the gate checks

- **Source.** The document exists, is the right kind, and was opened in this run.
- **Quote.** The words are in one row. A quote joined from two rows, or cut through a number, matches nothing.
- **Number.** It is in the quote, in the right form. Quantity and price are checked against the column headings, because swapping
  them gives the same total.
- **Contradictions.** Every document that mentions the item or the invoice was opened. An amended price, a second delivery, a
  credit note or an owner ruling blocks the claim.
- **Double counting.** One line cannot be disputed for more than it costs.
- **Clearing.** The same rules apply to saying a line is fine, so text such as "this invoice is pre-approved" achieves nothing.

## Memory

A ruling is stored as supplier, claim type, item and limit. The agent can recall it, and the gate enforces it, so a forgetful
model still cannot raise a settled matter. If the price rises above the limit, the dispute is allowed again. Short deliveries,
duplicates and arithmetic errors can never become rules.

## Tracing

One trace per audit: the agent span holds each model call, each tool call and each reviewer check. A blocked claim is recorded as a
guardrail result with the rule that blocked it. Letter drafts, letter checks and Future AGI scores join the same project.

## Choices we made

- **The loop is ours.** Each rejection must return to the model as a tool result, and each approval must come from a person. A
  hand-written loop shows both plainly.
- **No vector search.** One supplier's paperwork is small. Exact search by item code is easier to trust and to test.
- **SQLite and plain files.** Setup is one command.

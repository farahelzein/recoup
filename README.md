# Recoup

**An agent that checks supplier invoices, and cannot accuse a supplier without proof.**

Small businesses pay invoices that are wrong: an old price, a short delivery, a fee nobody agreed to, the same order billed
twice. The proof is spread over a contract, an amendment, a purchase order and two delivery notes, so nobody checks.

Recoup reads that paperwork, works out which lines are wrong, and drafts the email asking for the money back. The owner approves
each finding, and nothing is sent without them.

Built for Future AGI Hacks, track 01, Real business problems.

## Why you can trust it

A wrong accusation costs a small business a supplier. So the model never has the last word.

| The model does | Ordinary code decides |
| --- | --- |
| Plans which lines to check and how | The planned lines must add up to the invoice subtotal, so none can be skipped |
| Finds evidence and quotes it | Each quote must exist in one row of a real document, and the number must be in it |
| Says a line is overcharged | Every document that could contradict it must have been opened first |
| Picks which rule was broken | All arithmetic, which the model never does |
| Says a line is fine | Paying needs proof too: an agreed price and a delivery |
| Writes the email | Every number and reference in it must come from an approved finding |

When proof is missing, the agent asks the owner. If a run dies halfway, the unchecked lines go to the owner and are never marked
safe to pay.

## Run it

You need Python 3.11, 3.12 or 3.13 and access to the Claude API.

```bash
git clone https://github.com/farahelzein/recoup && cd recoup
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env             # Windows: copy .env.example .env
ant auth login                   # or set ANTHROPIC_API_KEY in .env, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
python -m recoup                 # then open http://127.0.0.1:8000
```

On Windows, after setup, you can also double-click `Start Recoup.bat`.

Press **Check this invoice**. The sample supplier has seven invoice lines, with five real problems and two traps.

### Future AGI

Recoup uses Future AGI to observe and evaluate the agent. Create an account at [app.futureagi.com](https://app.futureagi.com) and
put `FI_API_KEY` and `FI_SECRET_KEY` in `.env`. Then:

- each audit appears as one trace, with every model call, tool call and blocked claim
- each email is scored by the hosted `groundedness` and `detect_hallucination` evals, and a low score sends the draft back

![A claim blocked by the proof gate, in Future AGI](docs/images/2-blocked-claim.png)

Without keys the app still runs, and writes the same trace to `workspace/runs/<id>/trace.jsonl`.

### Your own paperwork

To check your own paperwork, make a folder in `workspace/suppliers/` for the supplier. Name each file `kind__REFERENCE.txt` or
`.pdf`, for example `invoice__INV-2041.pdf`. The kinds are `invoice`, `contract`, `amendment`, `purchase_order`,
`delivery_note`, `credit_note` and `email`.

## Test it

```bash
pytest                                  # no key needed
python -m evals.attack_gate             # 30,820 false claims against the proof gate, no key needed
python -m evals.run_evals --compare     # the real agent on 18 invoices, with and without the gate. Calls Claude.
```

On those 18 invoices, half of them traps, Claude Opus 5.6 got 39 of 39 lines right in two runs out of two.
[docs/EVALS.md](docs/EVALS.md) has every result, including what the evals and traces made us fix.

## How it works

```mermaid
flowchart LR
  P[Supplier paperwork] --> A[Investigator<br/>plans, searches, reads, claims]
  M[(Owner rulings)] --> A
  A -- claim with quotes --> G{Proof gate<br/>plain code}
  G -- rejected, with the reason --> A
  G -- dispute --> R[Reviewer<br/>argues for the supplier]
  R -- refuted with a real quote --> A
  R -- upheld --> O[Owner decides]
  G -- clear, or ask --> O
  O -- accept and remember --> M
  O -- approve --> L[Letter writer] --> H{Letter gate} --> J{Future AGI evals} --> S[Owner sends]
  J -- low score, with the reason --> L
```

| File | What it does |
| --- | --- |
| `recoup/gate.py` | The proof gate: evidence rules and all arithmetic. No model calls |
| `recoup/agent.py` | The agent loop, its nine tools, and the reviewer |
| `recoup/prompts.py` | Every prompt |
| `recoup/letters.py` | The email and the check on its facts |
| `recoup/memory.py` | The owner's standing decisions, in SQLite |
| `recoup/tracing.py`, `recoup/scores.py` | Future AGI tracing and hosted evals |
| `recoup/server.py`, `recoup/static/` | The owner's screen |
| `evals/` | 18 invoices with known answers, the gate attack, and the agent eval |

More in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Limits

- Items are matched by the code or name on the invoice. If the contract calls it something else, Recoup asks the owner.
- One quote is one row of text. Scanned PDFs need OCR first.
- Dates must be written like 2026-11-20 for the gate to tell which price was in force.
- The gate proves that quotes, numbers and arithmetic are right. Whether a clause means what the agent says is a judgment, so the
  reviewer checks it and the owner decides.
- Amounts are before tax and in one currency.

Default model: `claude-opus-5-6`, which needs 30-day data retention on your Anthropic account. Requests use Anthropic's
server-side fallback, so a declined request is retried on another Claude model. Change the model with `RECOUP_MODEL`.

MIT licensed.

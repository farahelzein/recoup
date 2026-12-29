"""Two real checks against Claude, the way the judges of "Best agent for a real job" test an agent. This costs money.

    python -m evals.live_check killed     the sample invoice, with the whole program killed after the third line
    python -m evals.live_check unseen     four PDFs from a supplier that Recoup has never seen, under meaningless file names

Neither sends the expected answer to the agent. It is only compared with the result.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv

from recoup import papers, sample

from .run_evals import cost

HERE = Path(__file__).parent
EXPECTED = {
    "killed": {"subtotal": "1558.55", "dispute": "335.02", "ask": "0.00", "pay": "1223.53"},
    "unseen": {"subtotal": "2307.00", "dispute": "162.00", "ask": "0.00", "pay": "2145.00"},
}


def file_papers(folder: Path) -> str:
    """What the screen does with dropped files when the owner accepts every guess. Returns the invoice's number."""
    folder.mkdir(parents=True)
    invoice = ""
    for path in sorted((HERE / "unseen").glob("*.pdf")):
        got = papers.read(path.name, path.read_bytes())
        print(f"{path.name}: {got['kind']} {got['doc_id']}")
        (folder / f"{got['kind']}__{quote(got['doc_id'], safe=' ')}.txt").write_text(got["text"], encoding="utf-8")
        invoice = got["doc_id"] if got["kind"] == "invoice" else invoice
    return invoice


def audit(home: Path, folder: Path, invoice: str, kill_after_line: int = 0) -> None:
    command = [sys.executable, "-X", "utf8", "-u", "-m", "recoup", "audit", str(folder), invoice]
    with subprocess.Popen(command, cwd=home, stdout=subprocess.PIPE, text=True, encoding="utf-8") as program:
        for row in program.stdout:
            print("  " + row.rstrip()[:200], flush=True)
            if kill_after_line and f" line {kill_after_line} " in row and row.startswith(("clear", "dispute", "ask")):
                program.kill()
                print("  *** the whole program was killed here ***", flush=True)
                return


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("which", choices=EXPECTED)
    p.add_argument("--env", default=".env", help="the file with the keys")
    a = p.parse_args()
    load_dotenv(a.env)
    home = Path(tempfile.mkdtemp(prefix=f"recoup-{a.which}-"))
    if a.which == "killed":
        sample.reset(home / "papers")
        folder, invoice = home / "papers" / sample.SUPPLIER, "INV-2041"
    else:
        folder = home / "papers" / "Al Noor Foodstuff Trading LLC"
        invoice = file_papers(folder)
    began = time.time()
    if a.which == "killed":
        audit(home, folder, invoice, kill_after_line=3)
    audit(home, folder, invoice)
    run = next((home / "workspace" / "runs").iterdir())
    result = json.loads((run / "run.json").read_text(encoding="utf-8"))["result"]
    right = bool(result) and result["totals"] == EXPECTED[a.which]
    print(json.dumps({"check": a.which, "right": right, "totals": result.get("totals"), "expected": EXPECTED[a.which],
                      "stats": result.get("stats"), "seconds": round(time.time() - began), "dollars": cost(run / "trace.jsonl"),
                      "kept_in": str(run)}, indent=1))


if __name__ == "__main__":
    main()

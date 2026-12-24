"""python -m recoup            open the owner's screen
python -m recoup audit DIR INVOICE   audit one invoice in the terminal"""
from __future__ import annotations

import argparse
import uuid
from pathlib import Path

from dotenv import load_dotenv


def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser(prog="recoup", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="open the owner's screen (default)")
    serve.add_argument("--port", type=int, default=8000)
    one = sub.add_parser("audit", help="audit one invoice in the terminal")
    one.add_argument("folder", type=Path)
    one.add_argument("invoice")
    a = p.parse_args()
    if a.cmd == "audit":
        from .agent import Audit
        from .documents import Library
        from .llm import Claude
        from .memory import Memory
        from .tracing import Tracing

        home = Path("workspace")
        home.mkdir(exist_ok=True)
        lib, run_dir = Library.load(a.folder), home / "runs" / uuid.uuid4().hex[:10]
        tracing = Tracing(run_dir)
        audit = Audit(lib, a.invoice, Memory(home / "memory.db").rulings(lib.supplier), Claude(tracing), tracing, show)
        result = audit.run().result()
        tracing.close()
        print("\n" + "  ".join(f"{k} {v}" for k, v in result["totals"].items()))
        print(f"trace: {run_dir / 'trace.jsonl'}")
        return
    import uvicorn

    from .server import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=getattr(a, "port", 8000))


def show(kind: str, d: dict) -> None:
    text = {
        "read": lambda: f"read      {d['doc_id']}",
        "plan": lambda: f"plan      {len(d['lines'])} lines, subtotal {d['subtotal']}",
        "rejected": lambda: f"REJECTED  {d['text']}",
        "review": lambda: f"review    {'refuted' if d['refuted'] else 'upheld'}: {d['reason']}",
        "verdict": lambda: f"{d['kind']:<9} line {d['line_no']} {d['item']} {d['amount'] if d['kind'] == 'dispute' else ''} "
                           f"{d['label']} {d['working'] or d['note']}",
        "warning": lambda: f"warning   {d['text']}",
    }.get(kind)
    if text:
        print(text())


if __name__ == "__main__":
    main()

"""python -m recoup            open the owner's screen
python -m recoup audit DIR INVOICE   audit one invoice in the terminal. Run it again to finish an interrupted audit"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
from pathlib import Path

from dotenv import load_dotenv


def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser(prog="recoup", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="open the owner's screen (default)")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--window", action="store_true", help="also open it in a window of its own")
    one = sub.add_parser("audit", help="audit one invoice in the terminal")
    one.add_argument("folder", type=Path)
    one.add_argument("invoice")
    one.add_argument("--fresh", action="store_true", help="start over instead of finishing an interrupted audit")
    a = p.parse_args()
    if a.cmd == "audit":
        from .documents import Library
        from .memory import Memory
        from .runs import Run
        from .server import claude

        home, lib = Path("workspace"), Library.load(a.folder)
        home.mkdir(exist_ok=True)
        if not lib.get(a.invoice):
            sys.exit(f"There is no document {a.invoice} in {a.folder}. Found: {', '.join(lib.docs) or 'nothing'}.")
        open_runs = [r for r in Run.load_all(home / "runs") if (r.supplier, r.invoice_id) == (lib.supplier, a.invoice) and r.status != "done"]
        run = open_runs[-1] if open_runs and not a.fresh else Run.create(home / "runs", lib.supplier, a.invoice)
        run.tries, emit = 0, run.emit
        run.emit = lambda kind, data: (emit(kind, data), show(kind, data))
        run.begin()
        run.check(lib, Memory(home / "memory.db").rulings(lib.supplier), claude)
        if run.status != "done":
            sys.exit("Not finished. Run the same command again to carry on from here.")
        print("\n" + "  ".join(f"{k} {v}" for k, v in run.result["totals"].items()))
        print(f"trace: {run.folder / 'trace.jsonl'}")
        return
    import uvicorn

    from . import window
    from .engine import install, warm
    from .server import create_app

    port = getattr(a, "port", 8000)
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            if getattr(a, "window", False):
                window.show(f"http://127.0.0.1:{port}", lambda: False, 0)
            sys.exit(f"Recoup is already open: http://127.0.0.1:{port}")
    install()
    threading.Thread(target=warm, daemon=True).start()
    app, url = create_app(), f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port))
    if getattr(a, "window", False):
        def opener() -> None:
            while not server.started:
                time.sleep(0.1)
            window.show(url, lambda: app.state.visited)

        threading.Thread(target=opener, daemon=True).start()
    server.run()


def show(kind: str, d: dict) -> None:
    text = {
        "read": lambda: f"read      {d['doc_id']}",
        "plan": lambda: f"plan      {len(d['lines'])} lines, subtotal {d['subtotal']}",
        "rejected": lambda: f"REJECTED  {d['text']}",
        "review": lambda: f"review    {'refuted' if d['refuted'] else 'upheld'}: {d['reason']}",
        "verdict": lambda: f"{d['kind']:<9} line {d['line_no']} {d['item']} {d['amount'] if d['kind'] == 'dispute' else ''} "
                           f"{d['label']} {d['working'] or d['note']}",
        "resumed": lambda: f"RESUMED   {len(d['verdicts'])} verdicts were saved, open lines: {d['open']}",
        **{k: lambda: f"{kind:<9} {d['text']}" for k in ("warning", "interrupted", "restarted", "failed")},
    }.get(kind)
    if text:
        print(text())


if __name__ == "__main__":
    main()

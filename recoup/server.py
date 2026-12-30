"""The owner's screen: watch an audit live, decide on each finding, send the email."""
from __future__ import annotations

import json
import os
import re
import smtplib
import threading
import uuid
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import letters, sample
from . import papers as papers_in
from .documents import KINDS, Library, number
from .gate import RULEABLE
from .llm import ModelStopped
from .memory import Memory
from .runs import TRIES, Run
from .scores import score_letter
from .tracing import Tracing

MAX_FILE = 10_000_000
STATIC = Path(__file__).parent / "static"


class RunIn(BaseModel):
    supplier: str
    invoice_id: str


class DecisionIn(BaseModel):
    line_no: int
    claim: str
    approve: bool
    reason: str = ""
    remember: bool = False


class TextIn(BaseModel):
    text: str


class NewDocument(BaseModel):
    kind: str
    doc_id: str
    text: str


class SendIn(BaseModel):
    to: str
    subject: str
    body: str


def claude(tracing: Tracing):
    from .llm import Claude

    return Claude(tracing)


def create_app(home: Path = Path("workspace"), make_model=claude) -> FastAPI:
    app = FastAPI(title="Recoup")
    app.state.visited = False  # whether a page is open already

    @app.middleware("http")
    async def own_page_only(request: Request, call_next):
        """Another website open in the same browser must not be able to start checks or read papers."""
        app.state.visited = True
        origin = request.headers.get("origin", "")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "Only Recoup's own page may do this."}, 403)
        return await call_next(request)

    papers, runs_dir, outbox = home / "suppliers", home / "runs", home / "outbox"
    papers.mkdir(parents=True, exist_ok=True)
    memory = Memory(home / "memory.db")
    runs = {r.id: r for r in Run.load_all(runs_dir)}
    if not any(papers.iterdir()):
        sample.reset(papers)

    def can_ask() -> bool:
        return make_model is not claude or credentials()

    def folder(supplier: str) -> Path:
        match = next((p for p in papers.iterdir() if p.is_dir() and p.name == supplier), None)
        if not match:
            raise HTTPException(404, "There is no such supplier.")
        return match

    def path_of(supplier: str, doc_id: str) -> Path:
        match = next((p for p in folder(supplier).iterdir() if unquote(p.stem.partition("__")[2]) == doc_id), None)
        if not match:
            raise HTTPException(404, "There is no such document.")
        return match

    def run_of(run_id: str) -> Run:
        if run_id not in runs:
            raise HTTPException(404, "There is no such run.")
        return runs[run_id]

    def work(run: Run) -> None:
        library = Library.load(folder(run.supplier))
        run.begin()
        threading.Thread(target=run.check, args=(library, memory.rulings(run.supplier), make_model), daemon=True).start()

    def found(run: Run) -> dict:
        """What the menu says about a check: the overcharges the owner has not accepted, and whether a line needs an answer."""
        said = run.result.get("verdicts", [])
        over = sum(Decimal(v["amount"]) for v in said if v["kind"] == "dispute" and run.decisions.get((v["line_no"], v["claim"])) is not False)
        return {"over": str(over), "ask": any(v["kind"] == "ask" for v in said)}

    def latest(supplier: str, library: Library) -> list[dict]:
        """The newest check of each invoice, unless the paperwork has changed since."""
        newest = {r.invoice_id: r for r in runs.values() if r.supplier == supplier}
        return [{"id": r.id, "invoice_id": r.invoice_id, "status": r.status, **found(r)} for r in newest.values()
                if library.get(r.invoice_id) and r.papers == library.fingerprint(r.invoice_id)]

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    def state():
        suppliers = []
        for p in sorted(papers.iterdir()):
            if p.is_dir():
                lib = Library.load(p)
                suppliers.append({"name": p.name, "rulings": memory.rulings(p.name), "runs": latest(p.name, lib), "docs": [
                    {"id": d.id, "kind": d.kind, "text": d.text, "date": str(d.effective or "")} for d in lib.docs.values()]})
        return {"suppliers": suppliers, "ready": can_ask(),
                "future_agi": bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY"))}

    @app.put("/api/suppliers/{supplier}/docs/{doc_id:path}")
    def edit(supplier: str, doc_id: str, body: TextIn):
        path = path_of(supplier, doc_id)
        if path.suffix.lower() == ".pdf":
            raise HTTPException(400, "PDFs cannot be edited here.")
        path.write_text(body.text, encoding="utf-8")
        return {"ok": True}

    @app.post("/api/read")
    async def read_file(name: str, request: Request):
        """Read one dropped file and guess what it is. Nothing is saved until the owner has looked at it."""
        data = await request.body()
        if len(data) > MAX_FILE:
            raise HTTPException(413, f"{name} is larger than 10 MB.")

        def work():
            tracing = Tracing(home / "scans" / uuid.uuid4().hex[:10]) if can_ask() else None
            try:
                return papers_in.read(name, data, (lambda: make_model(tracing)) if tracing else None)
            except (papers_in.Unreadable, ModelStopped) as e:
                raise HTTPException(400, str(e)) from None
            finally:
                if tracing:
                    tracing.close()

        return await run_in_threadpool(work)

    @app.post("/api/suppliers/{supplier}/docs")
    def add(supplier: str, body: NewDocument):
        """Add a paper. A supplier that is not on file yet starts with its first paper."""
        if not re.fullmatch(r"\w[\w &.,'()-]{0,58}[\w)]", supplier):
            raise HTTPException(400, "Use a supplier name of 2 to 60 letters, digits, spaces and simple punctuation.")
        if body.kind not in KINDS or not re.fullmatch(r"[A-Za-z0-9][\w /#-]{0,40}", body.doc_id):
            raise HTTPException(400, "Choose a kind, and use letters, digits, dashes and slashes for the reference.")
        if not body.text.strip():
            raise HTTPException(400, "This paper is empty.")
        where = papers / supplier
        where.mkdir(exist_ok=True)
        if any(unquote(p.stem.partition("__")[2]).casefold() == body.doc_id.casefold() for p in where.iterdir()):
            raise HTTPException(409, f"{body.doc_id} is already on file for {supplier}.")
        (where / f"{body.kind}__{quote(body.doc_id, safe=' ')}.txt").write_text(body.text, encoding="utf-8")
        return {"ok": True}

    @app.post("/api/reset")
    def reset():
        sample.reset(papers)
        for r in memory.rulings(sample.SUPPLIER):
            memory.forget(r["id"])
        return {"ok": True}

    @app.delete("/api/rulings/{ruling_id}")
    def forget(ruling_id: int):
        memory.forget(ruling_id)
        return {"ok": True}

    @app.post("/api/runs")
    def start(body: RunIn):
        library = Library.load(folder(body.supplier))
        doc = library.get(body.invoice_id)
        if not doc or doc.kind != "invoice":
            raise HTTPException(404, "There is no such invoice.")
        if any(r.status in ("working", "stopping") and (r.supplier, r.invoice_id) == (body.supplier, body.invoice_id) for r in runs.values()):
            raise HTTPException(409, "This invoice is being checked already.")
        run = Run.create(runs_dir, body.supplier, body.invoice_id)
        runs[run.id] = run
        work(run)
        return {"run_id": run.id}

    @app.post("/api/runs/{run_id}/stop")
    def stop(run_id: str):
        run_of(run_id).stop()
        return {"ok": True}

    @app.post("/api/runs/{run_id}/continue")
    def carry_on(run_id: str):
        run = run_of(run_id)
        if run.status not in ("stopped", "failed"):
            raise HTTPException(409, "This check is not waiting to be continued.")
        run.tries = 0
        work(run)
        return {"run_id": run.id}

    @app.get("/api/runs/{run_id}/events")
    def events(run_id: str, request: Request):
        run = run_of(run_id)

        def stream():
            last = request.headers.get("last-event-id", "")  # a browser that lost the connection says where it was
            sent = int(last) if last.isdigit() else 0
            while True:
                with run.changed:
                    if len(run.events) <= sent and not run.over:
                        run.changed.wait(15)
                    batch, over = run.events[sent:], run.over
                for e in batch:
                    sent += 1
                    yield f"id: {sent}\nretry: 1000\ndata: {json.dumps(e)}\n\n"
                if over and sent >= len(run.events):
                    decisions = [[n, c, yes] for (n, c), yes in run.decisions.items()]
                    yield f"data: {json.dumps({'type': 'end', 'status': run.status, 'decisions': decisions})}\n\n"
                    return
                if not batch:
                    yield ": waiting\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.post("/api/runs/{run_id}/decisions")
    def decide(run_id: str, body: DecisionIn):
        run = run_of(run_id)
        v = next((v for v in run.result.get("verdicts", []) if v["kind"] == "dispute"
                  and (v["line_no"], v["claim"]) == (body.line_no, body.claim)), None)
        if not v:
            raise HTTPException(404, "There is no such finding.")
        run.decisions[(body.line_no, body.claim)] = body.approve
        run.save()
        ruling = None
        if not body.approve and body.remember:
            if body.claim not in RULEABLE:
                raise HTTPException(400, "This kind of problem is checked every time, so it cannot become a rule.")
            role = "billed_price" if body.claim == "price_above_agreed" else "line_total"
            limit = next(f["value"] for f in v["facts"] if f["role"] == role)
            ruling = memory.add(run.supplier, body.claim, v["item"], number(limit), body.reason or "Accepted by the owner")
        return {"ruling_id": ruling}

    @app.post("/api/runs/{run_id}/letter")
    def letter(run_id: str):
        run = run_of(run_id)
        found = [v for v in run.result.get("verdicts", []) if v["kind"] == "dispute"]
        if any((v["line_no"], v["claim"]) not in run.decisions for v in found):
            raise HTTPException(400, "Decide on every finding first.")
        approved = run.approved()
        if not approved:
            raise HTTPException(400, "You have not approved any finding, so there is nothing to send.")
        library, tracing = Library.load(folder(run.supplier)), Tracing(run.folder)
        try:
            out = letters.draft(library, run.invoice_id, approved, make_model(tracing), tracing, score_letter)
        finally:
            tracing.close()
        return {**out, "to": letters.contact(library), "subject": f"Invoice {run.invoice_id}: request for a credit note"}

    @app.post("/api/runs/{run_id}/send")
    def send(run_id: str, body: SendIn):
        """Runs only when the owner presses Send. Nothing in the agent can reach it."""
        run = run_of(run_id)
        if not run.approved():
            raise HTTPException(400, "Nothing has been approved.")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", body.to) or "\n" in body.subject:
            raise HTTPException(400, "Enter a valid email address and a one-line subject.")
        msg = EmailMessage()
        msg["To"], msg["Subject"], msg["From"] = body.to, body.subject, os.getenv("SMTP_FROM", "owner@localhost")
        msg.set_content(body.body)
        if host := os.getenv("SMTP_HOST"):
            with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=20) as s:
                s.starttls()
                s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
                s.send_message(msg)
            return {"sent": True, "text": f"Sent to {body.to}."}
        outbox.mkdir(exist_ok=True)
        path = outbox / f"{run.invoice_id}-{run.id}.eml"
        path.write_bytes(bytes(msg))
        return {"sent": False, "text": f"Saved to {path}. No mail server is set up, so nothing was sent."}

    for run in runs.values():  # Recoup was closed, or crashed, in the middle of these: finish the job
        if run.status in ("working", "stopping"):
            if run.status == "working" and run.tries < TRIES and can_ask() \
                    and (papers / run.supplier).is_dir():
                run.emit("interrupted", {"text": "Recoup was closed halfway. It is picking up from its last saved step."})
                work(run)
            else:
                run.status = "stopped"
                run.save()
    return app


def credentials() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))

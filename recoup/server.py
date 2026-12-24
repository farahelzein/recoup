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

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from . import letters, sample
from .agent import Audit
from .documents import KINDS, Library
from .gate import RULEABLE
from .memory import Memory
from .scores import score_letter
from .tracing import Tracing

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


class Run:
    def __init__(self, run_id: str, supplier: str, invoice_id: str):
        self.id, self.supplier, self.invoice_id = run_id, supplier, invoice_id
        self.events: list[dict] = []
        self.changed = threading.Condition()
        self.finished = False
        self.result: dict = {}
        self.library: Library | None = None
        self.decisions: dict[tuple[int, str], bool] = {}

    def emit(self, kind: str, data: dict) -> None:
        with self.changed:
            self.events.append({"type": kind, **data})
            self.changed.notify_all()

    def close(self) -> None:
        with self.changed:
            self.finished = True
            self.changed.notify_all()

    def approved(self) -> list[dict]:
        return [v for v in self.result["verdicts"] if self.decisions.get((v["line_no"], v["claim"]))]


def claude(tracing: Tracing):
    from .llm import Claude

    return Claude(tracing)


def create_app(home: Path = Path("workspace"), make_model=claude) -> FastAPI:
    app = FastAPI(title="Recoup")
    papers, runs_dir, outbox = home / "suppliers", home / "runs", home / "outbox"
    papers.mkdir(parents=True, exist_ok=True)
    memory = Memory(home / "memory.db")
    runs: dict[str, Run] = {}
    if not any(papers.iterdir()):
        sample.reset(papers)

    def folder(supplier: str) -> Path:
        match = next((p for p in papers.iterdir() if p.is_dir() and p.name == supplier), None)
        if not match:
            raise HTTPException(404, "There is no such supplier.")
        return match

    def path_of(supplier: str, doc_id: str) -> Path:
        match = next((p for p in folder(supplier).iterdir() if p.stem.partition("__")[2] == doc_id), None)
        if not match:
            raise HTTPException(404, "There is no such document.")
        return match

    def run_of(run_id: str) -> Run:
        if run_id not in runs:
            raise HTTPException(404, "There is no such run.")
        return runs[run_id]

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    def state():
        suppliers = []
        for p in sorted(papers.iterdir()):
            if p.is_dir():
                lib = Library.load(p)
                suppliers.append({"name": p.name, "rulings": memory.rulings(p.name), "docs": [
                    {"id": d.id, "kind": d.kind, "text": d.text, "date": str(d.effective or "")} for d in lib.docs.values()]})
        return {"suppliers": suppliers, "ready": make_model is not claude or credentials(),
                "future_agi": bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY"))}

    @app.put("/api/suppliers/{supplier}/docs/{doc_id}")
    def edit(supplier: str, doc_id: str, body: TextIn):
        path = path_of(supplier, doc_id)
        if path.suffix.lower() == ".pdf":
            raise HTTPException(400, "PDFs cannot be edited here.")
        path.write_text(body.text, encoding="utf-8")
        return {"ok": True}

    @app.post("/api/suppliers/{supplier}/docs")
    def add(supplier: str, body: NewDocument):
        if body.kind not in KINDS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{1,40}", body.doc_id):
            raise HTTPException(400, "Choose a kind, and use letters, digits and dashes for the reference.")
        where = folder(supplier)
        if any(p.stem.partition("__")[2] == body.doc_id for p in where.iterdir()):
            raise HTTPException(409, "That reference is already in use.")
        (where / f"{body.kind}__{body.doc_id}.txt").write_text(body.text, encoding="utf-8")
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
        run = Run(uuid.uuid4().hex[:10], body.supplier, body.invoice_id)
        run.library, runs[run.id] = library, run

        def work():
            tracing = None
            try:
                tracing = Tracing(runs_dir / run.id)
                audit = Audit(library, body.invoice_id, memory.rulings(body.supplier), make_model(tracing), tracing, run.emit)
                run.result = audit.run().result()
                (runs_dir / run.id / "result.json").write_text(json.dumps(run.result, indent=1), encoding="utf-8")
                run.emit("done", run.result)
            except Exception as e:  # shown to the owner, because a silent failure would look like a clean invoice
                run.emit("failed", {"text": f"{type(e).__name__}: {e}"})
            finally:
                run.close()
                if tracing:
                    tracing.close()

        threading.Thread(target=work, daemon=True).start()
        return {"run_id": run.id}

    @app.get("/api/runs/{run_id}/events")
    def events(run_id: str, request: Request):
        run = run_of(run_id)

        def stream():
            sent = 0
            while True:
                with run.changed:
                    if len(run.events) == sent and not run.finished:
                        run.changed.wait(15)
                    batch, finished = run.events[sent:], run.finished
                for e in batch:
                    yield f"data: {json.dumps(e)}\n\n"
                sent += len(batch)
                if finished and sent == len(run.events):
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
        ruling = None
        if not body.approve and body.remember:
            if body.claim not in RULEABLE:
                raise HTTPException(400, "This kind of problem is checked every time, so it cannot become a rule.")
            role = "billed_price" if body.claim == "price_above_agreed" else "line_total"
            limit = next(f["value"] for f in v["facts"] if f["role"] == role)
            ruling = memory.add(run.supplier, body.claim, v["item"], Decimal(limit), body.reason or "Accepted by the owner")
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
        tracing = Tracing(runs_dir / run.id)
        try:
            out = letters.draft(run.library, run.invoice_id, approved, make_model(tracing), tracing)
            with tracing.span("score_letter", "EVALUATOR", input=out["body"]) as span:
                out["scores"] = score_letter(out["body"], out["sheet"])
                span.output(out["scores"])
        finally:
            tracing.close()
        return {**out, "to": letters.contact(run.library), "subject": f"Invoice {run.invoice_id}: request for a credit note"}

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

    return app


def credentials() -> bool:
    """True when the Anthropic SDK can find a key or a signed-in profile."""
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        return True
    homes = [Path.home() / ".config", Path(os.getenv("APPDATA", Path.home()))]
    return any((h / name).is_dir() for h in homes for name in ("anthropic", "Anthropic"))

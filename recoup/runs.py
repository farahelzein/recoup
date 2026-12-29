"""One check of one invoice, kept on disk so that it survives being stopped, a crash, or the computer being switched off."""
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Callable

from .agent import Audit
from .documents import Library
from .engine import EngineStopped
from .tracing import Tracing, write

TRIES = 3  # how often a check whose process keeps dying is picked up again without being asked


class Run:
    def __init__(self, folder: Path, supplier: str, invoice_id: str):
        self.folder, self.id, self.supplier, self.invoice_id = folder, folder.name, supplier, invoice_id
        self.status = "new"  # then working, and in the end done, stopped or failed
        self.tries = 0
        self.papers = ""
        self.result: dict = {}
        self.decisions: dict[tuple[int, str], bool] = {}
        self.events: list[dict] = []
        self.changed = threading.Condition()
        self.audit: Audit | None = None

    @classmethod
    def create(cls, home: Path, supplier: str, invoice_id: str) -> "Run":
        run = cls(home / uuid.uuid4().hex[:10], supplier, invoice_id)
        run.folder.mkdir(parents=True)
        return run

    @classmethod
    def load_all(cls, home: Path) -> list["Run"]:
        """Every check on disk, oldest first."""
        saved = sorted(home.glob("*/run.json"), key=lambda p: (p.parent / "events.jsonl").stat().st_mtime
                       if (p.parent / "events.jsonl").exists() else p.stat().st_mtime)
        return [cls._load(p) for p in saved]

    @classmethod
    def _load(cls, path: Path) -> "Run":
        data = json.loads(path.read_text(encoding="utf-8"))
        run = cls(path.parent, data["supplier"], data["invoice_id"])
        run.status, run.tries, run.papers, run.result = data["status"], data["tries"], data["papers"], data["result"]
        run.decisions = {(n, claim): yes for n, claim, yes in data["decisions"]}
        log = path.parent / "events.jsonl"
        for row in log.read_text(encoding="utf-8").splitlines() if log.exists() else []:
            try:
                run.events.append(json.loads(row))
            except json.JSONDecodeError:  # the row being written when the power went
                pass
        return run

    def save(self) -> None:
        write(self.folder / "run.json", {
            "supplier": self.supplier, "invoice_id": self.invoice_id, "status": self.status, "tries": self.tries,
            "papers": self.papers, "result": self.result, "decisions": [[n, c, yes] for (n, c), yes in self.decisions.items()]})

    def emit(self, kind: str, data: dict) -> None:
        with self.changed:
            self.events.append({"type": kind, **data})
            with (self.folder / "events.jsonl").open("a", encoding="utf-8") as out:
                out.write(json.dumps(self.events[-1]) + "\n")
            self.changed.notify_all()

    def _end(self, status: str) -> None:
        with self.changed:
            self.status = status
            self.save()
            self.changed.notify_all()

    # ---- working ----------------------------------------------------------------------------

    def begin(self) -> None:
        """Say that the check is under way, before anything else can fail."""
        self.status, self.tries = "working", self.tries + 1
        self.save()

    def check(self, library: Library, rulings: list[dict], make_model: Callable) -> None:
        """Work until the check is done, stopped, or cannot go on. Picks up saved work by itself."""
        self.papers = library.fingerprint(self.invoice_id)
        while True:
            tracing = None
            try:
                tracing = Tracing(self.folder)
                self.audit = Audit(library, self.invoice_id, rulings, make_model(tracing), tracing, self.emit)
                if self.status == "stopping":
                    self.audit.stop()
                self.result = self.audit.run().result()
                self.emit("done", self.result)
                return self._end("done")
            except EngineStopped as e:
                if self.status == "stopping":
                    self.emit("stopped", {"text": "You stopped the check. Every finished line is saved."})
                    return self._end("stopped")
                if not e.crashed or self.tries >= TRIES:
                    self.emit("failed", {"text": str(e)})
                    return self._end("failed")
                self.emit("interrupted", {"text": "The agent was cut off. It is picking up from its last saved step."})
                self.begin()
            except Exception as e:  # shown to the owner, because a silent failure would look like a clean invoice
                self.emit("failed", {"text": f"{type(e).__name__}: {e}"})
                return self._end("failed")
            finally:
                if tracing:
                    tracing.close()

    def stop(self) -> None:
        if self.status == "working":
            self.status = "stopping"
            if self.audit:
                self.audit.stop()

    @property
    def over(self) -> bool:
        return self.status in ("done", "stopped", "failed")

    def approved(self) -> list[dict]:
        return [v for v in self.result["verdicts"] if self.decisions.get((v["line_no"], v["claim"]))]

"""Supplier paperwork, loaded as plain text so every quote can be checked against it."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

KINDS = ("invoice", "contract", "amendment", "purchase_order", "delivery_note", "credit_note", "email")
_NUMBER = re.compile(r"(?<![\w.,-])[$€£]?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?=%|[^\w]|$)")
_ISO = re.compile(r"(\d{4}-\d{2}-\d{2})")


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def numbers(text: str) -> list[str]:
    """Every standalone number in the text, as written but without thousands separators."""
    return [m.group(1).replace(",", "") for m in _NUMBER.finditer(text)]


def money(text: str) -> list[Decimal]:
    """Numbers written as money, meaning with exactly two decimals."""
    return [Decimal(n) for n in numbers(text) if re.fullmatch(r"\d+\.\d{2}", n)]


@dataclass(frozen=True)
class Document:
    id: str
    kind: str
    text: str

    @property
    def rows(self) -> list[str]:
        return [r for r in self.text.splitlines() if r.strip()]

    def mentions(self, phrase: str) -> bool:
        needle = squash(phrase)
        return bool(needle) and re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", squash(self.text)) is not None

    def rows_with(self, phrase: str) -> list[str]:
        needle = squash(phrase)
        return [r for r in self.rows if re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", squash(r))]

    @property
    def effective(self) -> date | None:
        """The date the document takes effect, falling back to the date it was written."""
        for label in ("effective", "date"):
            for row in self.rows:
                if row.casefold().lstrip().startswith(label) and (m := _ISO.search(row)):
                    return date.fromisoformat(m.group(1))
        return None

    @property
    def order_refs(self) -> set[str]:
        return {m.upper() for m in re.findall(r"\bPO-\w+", self.text, re.I)}


class Library:
    """All the paperwork for one supplier. A folder is one supplier; the filename gives kind and id."""

    def __init__(self, supplier: str, docs: list[Document]):
        self.supplier = supplier
        self.docs = {d.id: d for d in docs}

    @classmethod
    def load(cls, folder: Path) -> "Library":
        docs = []
        for path in sorted(folder.iterdir()):
            kind, _, ident = path.stem.partition("__")
            if kind not in KINDS or not ident or path.suffix.lower() not in (".txt", ".md", ".pdf"):
                continue
            docs.append(Document(ident, kind, read_text(path)))
        return cls(folder.name, docs)

    def fingerprint(self, *extra: str) -> str:
        """Changes when any paper does."""
        everything = json.dumps([*extra, *sorted((d.id, d.kind, d.text) for d in self.docs.values())])
        return hashlib.sha256(everything.encode()).hexdigest()

    def get(self, doc_id: str) -> Document | None:
        return self.docs.get(doc_id)

    def of_kind(self, *kinds: str) -> list[Document]:
        return [d for d in self.docs.values() if d.kind in kinds]


def read_text(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        return "\n".join(p.extract_text(extraction_mode="layout") for p in PdfReader(path).pages)
    return path.read_text(encoding="utf-8")

"""Supplier paperwork, loaded as plain text so every quote can be checked against it."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import unquote

KINDS = ("invoice", "contract", "amendment", "purchase_order", "delivery_note", "credit_note", "email")

# ---- numbers and dates, the way different suppliers write them --------------------------------------

_CURRENCY = r"(?:(?:USD|EUR|GBP|AED|SAR|QAR|INR|CAD|AUD|NZD|SGD|CHF|ZAR|Rs\.?|Dhs?\.?)\s?|[$€£₹¥]\s?)"
_NUMBER = re.compile(rf"""(?<![\w.,-])(?P<cur>{_CURRENCY})?(?P<n>
      \d{{1,3}}(?:\.\d{{3}})+,\d{{2}}(?!\d) | \d+,\d{{2}}(?![\d,])         # 1.234,50 and 13,20
    | \d{{1,2}}(?:,\d{{2}})+,\d{{3}}(?:\.\d+)?                         # 1,23,456.00
    | \d{{1,3}}(?:,\d{{3}})+(?:\.\d+)? | \d+(?:\.\d+)?)                # 1,234.50 and 13.20
    (?=%|(?:nos|pcs?|ea|units?|hrs?|boxes|reams?|rolls?|sets?|x)\b|\W|$)""", re.X | re.I)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH = rf"(?P<{{}}>{'|'.join(_MONTHS)})[a-z]*\.?"
_DATE = re.compile(rf"""(?<!\d)(?:(?P<y>\d{{4}})[-/.](?P<m>\d{{1,2}})[-/.](?P<d>\d{{1,2}})
    | (?P<d1>\d{{1,2}})(?:st|nd|rd|th)?[\s-]+{_MONTH.format('m1')},?[\s-]+(?P<y1>\d{{4}}|\d{{2}})
    | {_MONTH.format('m2')}\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y2>\d{{4}})
    | (?P<a>\d{{1,2}})(?P<sep>[-/.])(?P<b>\d{{1,2}})(?P=sep)(?P<y3>\d{{4}}|\d{{2}}))(?![\d])""", re.X | re.I)
_ORDER = re.compile(r"""\b(?:L?\.?P\.?\s?O\b\.?|purchase\s+order|(?<!-)\border(?=\s*(?:no|number|ref|id|[:#])))
    \s*(?:no\b\.?|number|ref(?:erence)?\b\.?|id\b)?[\s.:#-]*(?P<ref>(?=[\w/-]*\d)[A-Z0-9][\w/-]{2,})""", re.X | re.I)


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _plain(n: str) -> str:
    return n.replace(".", "").replace(",", ".") if re.search(r",\d{2}$", n) else n.replace(",", "")


def numbers(text: str) -> list[str]:
    """Every standalone number in the text, without thousands separators and with a decimal point."""
    return [_plain(m["n"]) for m in _NUMBER.finditer(text)]


def number(text: str) -> Decimal:
    found = numbers(text.strip())
    if len(found) != 1:
        raise InvalidOperation
    return Decimal(found[0])


def money(text: str) -> list[Decimal]:
    """Numbers written as money: with two or more decimals, or next to a currency."""
    return [Decimal(n) for m in _NUMBER.finditer(text) if (n := _plain(m["n"])) and (m["cur"] or re.search(r"\.\d{2,4}$", n))]


def _dates(text: str, day_first: bool | None) -> list[tuple[int, date | None]]:
    """Every date with its position. None stands for one that could be read two ways, such as 03/04/2026."""
    out = []
    for m in _DATE.finditer(text):
        if m["y"]:
            y, mo, d = m["y"], m["m"], m["d"]
        elif m["m1"] or m["m2"]:
            y, d = (m["y1"], m["d1"]) if m["m1"] else (m["y2"], m["d2"])
            mo = _MONTHS.index((m["m1"] or m["m2"]).lower()) + 1
        else:
            y, one, two = m["y3"], int(m["a"]), int(m["b"])
            if one > 12 or two > 12 or one == two or day_first is not None:
                first = one > 12 or one == two or (two <= 12 and bool(day_first))
                d, mo = (one, two) if first else (two, one)
            else:
                out.append((m.start(), None))
                continue
        try:
            out.append((m.start(), date(int(y) + (2000 if len(str(y)) == 2 else 0), int(mo), int(d))))
        except ValueError:
            continue
    return out


@dataclass(frozen=True)
class Document:
    id: str
    kind: str
    text: str
    day_first: bool | None = None  # how this supplier writes 03/04/2026, when any of its papers makes that clear

    @property
    def rows(self) -> list[str]:
        return [r for r in self.text.splitlines() if r.strip()]

    def mentions(self, phrase: str) -> bool:
        needle = squash(phrase)
        return bool(needle) and re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", squash(self.text)) is not None

    def rows_with(self, phrase: str) -> list[str]:
        needle = squash(phrase)
        return [r for r in self.rows if re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", squash(r))]

    def amounts(self, row: str) -> list[Decimal]:
        """The money in a row. A paper that never writes decimals or a currency gets the benefit of the doubt."""
        return money(row) or ([] if money(self.text) else [Decimal(n) for n in numbers(re.sub(r"[\d.,]+\s*%", " ", row))])

    @property
    def effective(self) -> date | None:
        """The date the document takes effect, falling back to the date it was written."""
        for label in (r"effective|with effect from|valid from|w\.e\.f", r"date[ds]?\b|issued"):
            for start in (rf"\s*(?:{label})", rf".*?\b(?<!due )(?<!payment )(?:{label})"):
                for row in self.rows:
                    if (m := re.match(start, row, re.I)) and not re.match(r"\s*(due|payment|expir)", row, re.I):
                        if found := _dates(row[m.end():], self.day_first):
                            return found[0][1]
        due = r"due|expir|until|payment"
        return next((d for r in self.rows if not re.search(due, r, re.I) for _, d in _dates(r, self.day_first)), None)

    @property
    def order_refs(self) -> set[str]:
        """The purchase orders this paper belongs to, written one way: 'P.O. No. 7001' and 'PO-7001' are the same order."""
        refs = {re.sub(r"^L?PO[-/]?", "", m["ref"].upper()).strip("-/") for m in _ORDER.finditer(self.text)}
        return {f"PO-{r}" for r in refs if r}


class Library:
    """All the paperwork for one supplier. A folder is one supplier; the filename gives kind and id, as `kind__ID.txt`."""

    def __init__(self, supplier: str, docs: list[Document]):
        self.supplier = supplier
        slashed = [m for d in docs for m in _DATE.finditer(d.text) if m["a"]]
        first = any(int(m["a"]) > 12 for m in slashed)
        day_first = first if first != any(int(m["b"]) > 12 for m in slashed) else None
        self.docs = {d.id: replace(d, day_first=day_first) for d in docs}

    @classmethod
    def load(cls, folder: Path) -> "Library":
        docs = []
        for path in sorted(folder.iterdir()):
            kind, _, ident = path.stem.partition("__")
            if kind not in KINDS or not ident or path.suffix.lower() not in (".txt", ".md", ".pdf"):
                continue
            docs.append(Document(unquote(ident), kind, read_text(path)))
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

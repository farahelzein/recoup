"""Turns a file the owner drops in, from any supplier, into a paper the proof gate can quote from.

The kind and the reference are guessed by plain code from the title, and the owner confirms them before anything is saved.
Only a picture or a scan, which has no text, is read by Claude, and the owner is told to compare it with the original.
"""
from __future__ import annotations

import base64
import re
import zipfile
from io import BytesIO
from xml.etree import ElementTree

from .documents import KINDS
from .llm import text_of
from .prompts import READ_SCAN

PICTURES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_TITLES = {  # in the order to prefer when one row fits two, as in "Credit note for invoice 12"
    "credit_note": r"credit (?:note|memo|advice)",
    "amendment": r"amendment|addendum|price (?:change|revision|increase)|revised (?:price|rate)s?",
    "delivery_note": r"delivery (?:note|order|challan|docket|receipt)|challan|packing (?:slip|list)|goods rece(?:ived|ipt)(?: note)?|"
                     r"proof of delivery|dispatch note|waybill|time ?sheet|job sheet|service report",
    "purchase_order": r"purchase order|work order|l\.?p\.?o\b\.?",
    "contract": r"(?:supply |service |rate |master )?(?:agreement|contract)|price ?list|rate card|quotation|quote\b",
    "invoice": r"(?:tax |sales |commercial )?invoice|\bbill\b",
}
_COMPANY = re.compile(r"\b(ltd|limited|llc|l\.l\.c|inc|pvt|gmbh|plc|co|corp|company|trading|services|supplies|est)\b\.?$", re.I)
_TOKEN = r"(?P<ref>(?=[\w/-]*\d)[A-Z0-9][\w/-]{1,40})"


class Unreadable(ValueError):
    pass


def read(name: str, data: bytes, ask=None) -> dict:
    """`ask` is a function returning an llm.Claude, called only when a picture has to be read."""
    text, scanned = _text(name, data), False
    if len(re.sub(r"\W", "", text)) < 20:
        if not ask:
            raise Unreadable(f"{name} has no text in it.")
        text, scanned = _read_picture(name, data, ask()), True
    kind = guess_kind(text) or guess_kind(re.sub(r"[_-]", " ", name)) or "invoice"
    return {"name": name, "text": text, "scanned": scanned, "kind": kind, "doc_id": guess_reference(text, kind, name),
            "supplier": guess_supplier(text) if kind == "invoice" else ""}


def _text(name: str, data: bytes) -> str:
    end = "." + name.rpartition(".")[2].lower()
    try:
        if end == ".pdf":
            from pypdf import PdfReader

            return "\n".join(p.extract_text(extraction_mode="layout") for p in PdfReader(BytesIO(data)).pages)
        if end == ".docx":
            return _word(data)
        if end in PICTURES:
            return ""
        if end in (".txt", ".md", ".csv", ".eml", ".tsv"):
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1252", "replace")
            return re.sub(r"[,;\t](?=\S)", "   ", text) if end in (".csv", ".tsv") and '"' not in text else text
    except Exception as e:
        raise Unreadable(f"{name} could not be opened ({type(e).__name__}).") from None
    if end in (".heic", ".heif"):
        raise Unreadable(f"{name} is an iPhone photo in Apple's own format, which this browser cannot open. Take a screenshot of the photo, or "
                         "save it as a JPEG, and add that.")
    raise Unreadable(f"{name} is a kind of file Recoup cannot read. Use a PDF, a Word file, a picture or plain text.")


def _word(data: bytes) -> str:
    """Paragraphs and table rows, one per line. A cell keeps clear of its neighbour, so numbers do not run together."""
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    body = ElementTree.fromstring(zipfile.ZipFile(BytesIO(data)).read("word/document.xml")).find(f"{w}body")
    words = lambda node: "".join(t.text or "" if t.tag == f"{w}t" else "  " for t in node.iter() if t.tag in (f"{w}t", f"{w}tab"))
    rows = []
    for node in body:
        if node.tag == f"{w}p":
            rows.append(words(node))
        elif node.tag == f"{w}tbl":
            rows += ["   ".join(words(cell).strip() for cell in row.iter(f"{w}tc")) for row in node.iter(f"{w}tr")]
    return "\n".join(rows)


def _read_picture(name: str, data: bytes, model) -> str:
    end = "." + name.rpartition(".")[2].lower()
    kind, media = ("document", "application/pdf") if end == ".pdf" else ("image", PICTURES[end])
    source = {"type": "base64", "media_type": media, "data": base64.b64encode(data).decode()}
    text = text_of(model("read_scan", READ_SCAN, [{"role": "user", "content": [{"type": kind, "source": source},
                                                                              {"type": "text", "text": "Copy this page."}]}]))
    if len(text) < 20:
        raise Unreadable(f"Nothing could be read in {name}.")
    return text


def _top(text: str) -> list[str]:
    return [r.strip() for r in text.splitlines() if r.strip()][:20]


def guess_kind(text: str) -> str:
    """The first row that reads like a title decides."""
    top = _top(text)
    if any(re.match(r"(from|subject)\s*:", r, re.I) for r in top[:4]):
        return "email"
    for row in top:
        if _COMPANY.search(row):
            continue
        for kind, title in _TITLES.items():
            m = re.search(rf"\b(?:{title})", row, re.I)
            if m and len(re.sub(r"\W", "", row[:m.start()])) <= 25 and not re.search(r"\b(your|against|for|see|per)\s*$", row[:m.start()], re.I):
                return kind
    return ""


def guess_reference(text: str, kind: str, name: str) -> str:
    """The paper's own number, because the supplier's other papers refer to it."""
    label = r"\s*(?:no\b\.?|number|num\b\.?|ref(?:erence)?\b\.?|id\b|#)?[\s.:#]*"
    for row in _top(text) if kind != "email" else []:
        if m := re.search(rf"\b(?:{_TITLES[kind]}){label}{_TOKEN}", row, re.I):
            return m["ref"].strip("-/")
    for row in _top(text) if kind != "email" else []:
        if m := re.match(rf"\s*(?:our |document )?(?:no\b\.?|number|ref(?:erence)?\b\.?)\s*[.:#]\s*{_TOKEN}", row, re.I):
            return m["ref"].strip("-/")
    return re.sub(r"[^A-Za-z0-9]+", "-", name.rpartition(".")[0] or name).strip("-")[:40] or kind


def guess_supplier(text: str) -> str:
    for row in _top(text)[:6]:
        first = re.split(r"\s{3,}", row)[0]
        if not any(re.search(rf"\b(?:{t})", first, re.I) for t in _TITLES.values()) and re.search(r"[A-Za-z]{3}", first) \
                and not re.search(r"\d{4}|:", first):
            return re.sub(r"[^\w &.,'()-]", "", first).strip(" .")[:60]
    return ""


assert set(_TITLES) | {"email"} == set(KINDS)

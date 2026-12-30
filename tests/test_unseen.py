"""Paperwork in styles that the sample supplier does not use: other tax columns, dates, decimals, words and file types."""
import re
import zipfile
from decimal import Decimal
from io import BytesIO

import pytest

from recoup import papers
from recoup.documents import Document, Library
from recoup.gate import Fact, Gate, Rejected


def gate(docs, invoice, lines, subtotal):
    g = Gate(Library("New supplier", [Document(i, k, t) for (k, i), t in docs.items()]))
    g.opened = set(g.lib.docs)
    text = g.lib.get(invoice).text
    find = lambda needle: next(r for r in text.splitlines() if needle in r)
    g.set_plan(invoice, [{"line_no": n, "item": item, "quote": find(item), "kind": kind} for n, item, kind in lines], find(subtotal))
    return g


def fact(g, role, doc, needle, value=""):
    return Fact(role, doc, next(r for r in g.lib.get(doc).rows if needle in r), value)


def goods(g, invoice, item, qty, price, total):
    return [fact(g, r, invoice, item, v) for r, v in (("billed_qty", qty), ("billed_price", price), ("line_total", total))]


def blocked(rule, call, *args):
    with pytest.raises(Rejected) as e:
        call(*args)
    assert e.value.rule == rule, str(e.value)


# ---- India: GST columns, lakh commas, a challan, dates written day first ------------------------------

GST = {
    ("invoice", "KT/26-27/118"): """Kaveri Traders Pvt Ltd
TAX INVOICE No. KT/26-27/118     Dated: 05/11/2026
Buyer's Order No.: 4471

Sl  Description            HSN     Qty   Rate       Taxable value   GST   GST amount   Total
1   Basmati rice 25kg      1006    120   2,150.00   2,58,000.00     5%    12,900.00    2,70,900.00
2   Sunflower oil 15L      1512    40    1,980.00   79,200.00       5%    3,960.00     83,160.00

Taxable total                                       3,37,200.00
Grand total                                                                            3,54,060.00
""",
    ("contract", "RC-9"): """Kaveri Traders Pvt Ltd
RATE CONTRACT RC-9
Effective: 01/04/2026
Basmati rice 25kg       Rs. 2,050.00 per bag
Sunflower oil 15L       Rs. 1,980.00 per tin
""",
    ("delivery_note", "DC-771"): """DELIVERY CHALLAN DC-771
Date: 25/10/2026     P.O. No. 4471
Item                 Qty ordered   Qty received   Qty short
Basmati rice 25kg    120           120            0
Sunflower oil 15L    40            36             4
""",
}
ROWS = [(1, "Basmati rice", "goods"), (2, "Sunflower oil", "goods")]


def test_indian_tax_invoice():
    g = gate(GST, "KT/26-27/118", ROWS, "Taxable total")
    assert g.plan.gap == 0 and g.plan.lines[1].total == Decimal("258000.00")  # the taxable column, not the last one
    rice = goods(g, "KT/26-27/118", "Basmati", "120", "2,150.00", "2,58,000.00")
    v = g.dispute(1, "price_above_agreed", [*rice, fact(g, "agreed_price", "RC-9", "Basmati", "Rs. 2,050.00")])
    assert v.amount == Decimal("12000.00")
    oil = goods(g, "KT/26-27/118", "Sunflower", "40", "1,980.00", "79,200.00")
    v = g.dispute(2, "short_delivery", [*oil, fact(g, "received_qty", "DC-771", "Sunflower", "36")])
    assert v.amount == Decimal("7920.00")
    blocked("number", g.dispute, 2, "short_delivery", [*oil, fact(g, "received_qty", "DC-771", "Sunflower", "4")])
    blocked("number", g.dispute, 1, "math_error", goods(g, "KT/26-27/118", "Basmati", "1006", "2,150.00", "2,58,000.00"))


def test_a_tax_column_is_not_a_wrong_total():
    text = GST["invoice", "KT/26-27/118"].replace("Taxable total", "Untaxed").replace("Sl  Description", "Sl  Goods").replace("Qty   Rate", "")
    g = gate(GST | {("invoice", "KT/26-27/118"): text}, "KT/26-27/118", ROWS, "Grand total")
    assert g.plan.lines[1].total == Decimal("270900.00")
    blocked("arithmetic", g.dispute, 1, "math_error", goods(g, "KT/26-27/118", "Basmati", "120", "2,150.00", "2,70,900.00"))


# ---- Germany: decimal commas and dots for thousands ---------------------------------------------------

GERMAN = {
    ("invoice", "R-2026-88"): """Nordlicht Kaffee GmbH
INVOICE R-2026-88
Date: 14.11.2026
Purchase order: 5520

Item            Quantity    Unit price    Amount
Espresso ES1    100         18,40         1.840,00
Filter FL2      25          12,00         300,00
Net total                                 2.140,00
""",
    ("contract", "P-1"): "Price list P-1\nValid from 1 January 2026\nEspresso ES1     17,90 EUR\nFilter FL2       12,00 EUR\n",
    ("delivery_note", "L-9"): "Delivery note L-9\n13.11.2026\nPurchase order 5520\nEspresso ES1    100\nFilter FL2    25\n",
}


def test_decimal_commas():
    g = gate(GERMAN, "R-2026-88", [(1, "ES1", "goods"), (2, "FL2", "goods")], "Net total")
    bill = goods(g, "R-2026-88", "ES1", "100", "18,40", "1.840,00")
    assert g.dispute(1, "price_above_agreed", [*bill, fact(g, "agreed_price", "P-1", "ES1", "17,90")]).amount == Decimal("50.00")
    clean = [*goods(g, "R-2026-88", "FL2", "25", "12,00", "300,00"), fact(g, "agreed_price", "P-1", "FL2", "12,00"),
             fact(g, "received_qty", "L-9", "FL2", "25")]
    assert g.clear(2, clean).kind == "clear"


# ---- A service business: whole amounts, no order number, a timesheet ------------------------------------

CLEANING = {
    ("invoice", "204"): """Bright Cleaning LLC
Invoice #204
December 3, 2026

Description             Hours   Rate   Amount
Office cleaning         46      30     1380
Window cleaning         6       45     270
Call-out charge                        60
Total                                  1710
""",
    ("contract", "SA"): """SERVICE AGREEMENT
Effective date: January 1, 2026
Office cleaning at 30 per hour
Window cleaning at 45 per hour
There is no call-out charge for scheduled visits.
""",
    ("delivery_note", "TS-11"): "TIMESHEET TS-11\nNovember 30, 2026\nOffice cleaning   40\nWindow cleaning   6\n",
}


def test_a_service_invoice_in_whole_amounts():
    g = gate(CLEANING, "204", [(1, "Office cleaning", "goods"), (2, "Window cleaning", "goods"), (3, "Call-out charge", "fee")], "Total")
    hours = goods(g, "204", "Office cleaning", "46", "30", "1380")
    v = g.dispute(1, "short_delivery", [*hours, fact(g, "received_qty", "TS-11", "Office", "40")])
    assert v.amount == Decimal("180.00")
    g.accept(v)
    v = g.dispute(3, "unagreed_fee", [fact(g, "line_total", "204", "Call-out", "60"), fact(g, "terms", "SA", "call-out")])
    assert v.amount == Decimal("60.00")


def test_a_name_that_fits_two_rows_is_refused():
    with pytest.raises(Rejected, match="also fits"):
        gate(CLEANING, "204", [(1, "cleaning", "goods"), (2, "Window cleaning", "goods"), (3, "Call-out charge", "fee")], "Total")


def test_order_numbers_are_recognised_however_they_are_written():
    for text in ("PO-7001", "P.O. No. 7001", "Purchase Order: 7001", "Your order no 7001", "LPO No      LPO-7001", "Order #7001"):
        assert Document("a", "invoice", text).order_refs == {"PO-7001"}, text
    for text in ("PO Box 1182, Dubai", "Order date: 2026-11-10", "in order to 100", "Ordered 40"):
        assert not Document("a", "invoice", text).order_refs, text


# ---- When the paperwork is not clear, nobody is accused -------------------------------------------------

def test_dates_that_can_be_read_two_ways_do_not_pick_a_price():
    docs = {k: re.sub(r"\d\d/(\d\d)/2026", r"03/\1/2026", t) for k, t in GST.items()}
    docs["amendment", "A-1"] = "PRICE AMENDMENT A-1\nEffective: 04/05/2026\nBasmati rice 25kg    Rs. 2,150.00 per bag\n"
    g = gate(docs, "KT/26-27/118", ROWS, "Taxable total")
    rice = goods(g, "KT/26-27/118", "Basmati", "120", "2,150.00", "2,58,000.00")
    blocked("superseded", g.dispute, 1, "price_above_agreed", [*rice, fact(g, "agreed_price", "RC-9", "Basmati", "2,050.00")])


def test_a_second_price_in_the_same_contract():
    tiers = GERMAN["contract", "P-1"] + "Espresso ES1 in small orders 18,40 EUR\n"
    g = gate(GERMAN | {("contract", "P-1"): tiers}, "R-2026-88", [(1, "ES1", "goods"), (2, "FL2", "goods")], "Net total")
    bill = goods(g, "R-2026-88", "ES1", "100", "18,40", "1.840,00")
    blocked("evidence", g.dispute, 1, "price_above_agreed", [*bill, fact(g, "agreed_price", "P-1", "ES1", "17,90")])


def test_a_delivery_that_names_no_order_is_not_ignored():
    docs = CLEANING | {("delivery_note", "TS-12"): "TIMESHEET TS-12\nDecember 1, 2026\nOffice cleaning   6\n"}
    g = gate(docs, "204", [(1, "Office cleaning", "goods"), (2, "Window cleaning", "goods"), (3, "Call-out charge", "fee")], "Total")
    hours = goods(g, "204", "Office cleaning", "46", "30", "1380")
    first = fact(g, "received_qty", "TS-11", "Office", "40")
    blocked("evidence", g.dispute, 1, "short_delivery", [*hours, first])
    blocked("arithmetic", g.dispute, 1, "short_delivery", [*hours, first, fact(g, "received_qty", "TS-12", "Office", "6")])


def test_the_same_goods_on_two_lines_need_two_deliveries():
    row = "Filter FL2      25          12,00         300,00\n"
    text = GERMAN["invoice", "R-2026-88"].replace(row, row + "Filter FL2 again  25          12,00         300,00\n").replace("2.140,00", "2.440,00")
    g = gate(GERMAN | {("invoice", "R-2026-88"): text}, "R-2026-88", [(1, "ES1", "goods"), (2, "FL2 ", "goods"), (3, "FL2 again", "goods")], "Net total")
    g.plan.lines[2].item = g.plan.lines[3].item = "FL2"
    proof = [fact(g, "agreed_price", "P-1", "FL2", "12,00"), fact(g, "received_qty", "L-9", "FL2", "25")]
    g.accept(g.clear(2, [*goods(g, "R-2026-88", "FL2 ", "25", "12,00", "300,00"), *proof]))
    again = goods(g, "R-2026-88", "FL2 again", "25", "12,00", "300,00")
    blocked("arithmetic", g.clear, 3, [*again, *proof])
    assert g.dispute(3, "short_delivery", [*again, proof[1]]).amount == Decimal("300.00")


# ---- Files ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key, supplier", [
    (("invoice", "KT/26-27/118"), "Kaveri Traders Pvt Ltd"), (("contract", "RC-9"), ""), (("delivery_note", "DC-771"), "")])
def test_kind_and_reference_are_read_from_the_paper(key, supplier):
    out = papers.read("scan0001.txt", GST[key].encode())
    assert (out["kind"], out["doc_id"], out["supplier"]) == (*key, supplier)


@pytest.mark.parametrize("text, kind, ref", [
    ("Acme Ltd\nCREDIT NOTE CN-5 for invoice INV-9\n" + "x" * 30, "credit_note", "CN-5"),
    ("Contract Cleaning Ltd\nInvoice number: 9921\nPurchase order: 77\n" + "x" * 30, "invoice", "9921"),
    ("PURCHASE ORDER\nNo: LPO-3310\n" + "x" * 30, "purchase_order", "LPO-3310"),
    ("From: a@b.co\nSubject: invoice INV-9\nWe agreed 14.50.\n" + "x" * 30, "email", "mail-1"),
    ("Packing slip\nReference: 88-1\n" + "x" * 30, "delivery_note", "88-1")])
def test_other_titles(text, kind, ref):
    out = papers.read("mail 1.txt", text.encode())
    assert (out["kind"], out["doc_id"]) == (kind, ref)


def test_word_file():
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    cell = lambda t: f"<w:tc><w:p><w:r><w:t>{t}</w:t></w:r></w:p></w:tc>"
    xml = (f'<w:document {w}><w:body><w:p><w:r><w:t>INVOICE W-7001</w:t></w:r></w:p><w:tbl><w:tr>{cell("Chair")}{cell("4")}{cell("25.00")}'
           f'{cell("100.00")}</w:tr></w:tbl></w:body></w:document>')
    file = BytesIO()
    with zipfile.ZipFile(file, "w") as z:
        z.writestr("word/document.xml", xml)
    out = papers.read("a.docx", file.getvalue())
    assert out["doc_id"] == "W-7001" and "Chair   4   25.00   100.00" in out["text"]


def test_a_picture_is_read_by_claude_and_marked():
    asked = []

    class Reader:
        def __call__(self, name, system, messages):
            asked.append(messages[0]["content"][0])
            return type("R", (), {"content": [type("B", (), {"type": "text", "text": "INVOICE P-55\nChair   4   25.00   100.00"})]})

    out = papers.read("photo.jpg", b"\xff\xd8 not really", lambda: Reader())
    assert out["scanned"] and out["doc_id"] == "P-55" and asked[0]["source"]["media_type"] == "image/jpeg"
    with pytest.raises(papers.Unreadable):
        papers.read("photo.jpg", b"\xff\xd8 not really")


@pytest.mark.parametrize("name", ["a.exe", "broken.pdf", "broken.docx"])
def test_files_that_cannot_be_read_say_so(name):
    with pytest.raises(papers.Unreadable, match=name):
        papers.read(name, b"garbage")


def test_an_iphone_photo_the_browser_could_not_open_says_what_to_do():
    with pytest.raises(papers.Unreadable, match="screenshot"):
        papers.read("IMG_2041.HEIC", b"garbage")


# ---- the four PDFs of the live check -------------------------------------------------------------------


def test_the_live_check_papers_can_be_proved(tmp_path):
    """Free proof that the answer the paid check is compared with is reachable, from the files as the screen reads them."""
    from evals.live_check import EXPECTED, file_papers
    inv = file_papers(tmp_path / "p")
    g = Gate(Library.load(tmp_path / "p"))
    g.opened = set(g.lib.docs)
    row = lambda d, needle: next(r for r in g.lib.get(d).rows if needle in r)
    ids = {d.kind: d.id for d in g.lib.docs.values()}
    prices, notice, note = ids["contract"], ids["amendment"], ids["delivery_note"]
    items = ["Olive oil extra virgin 5L tin", "Halloumi 250g", "Tahini 1kg jar", "Delivery charge"]
    g.set_plan(inv, [{"line_no": n, "item": i, "quote": row(inv, i), "kind": "fee" if n == 4 else "goods"}
                     for n, i in enumerate(items, 1)], row(inv, "Subtotal"))
    oil, cheese, tahini, _ = items
    g.accept(g.dispute(1, "price_above_agreed", goods(g, inv, oil, "12", "96.00", "1152.00")
                       + [fact(g, "agreed_price", prices, oil, "92.00")]))
    g.accept(g.dispute(2, "short_delivery", goods(g, inv, cheese, "60", "11.50", "690.00")
                       + [fact(g, "received_qty", note, cheese, "54")]))
    g.accept(g.clear(3, goods(g, inv, tahini, "30", "14.00", "420.00")
                     + [fact(g, "agreed_price", notice, tahini, "14.00"), fact(g, "received_qty", note, tahini, "30")]))
    g.accept(g.dispute(4, "unagreed_fee", [fact(g, "line_total", inv, "Delivery charge", "45.00"),
                                           fact(g, "terms", prices, "No delivery charge")]))
    g.finish()
    assert {k: str(v) for k, v in g.totals().items()} == EXPECTED["unseen"]

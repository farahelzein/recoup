"""The whole owner flow over HTTP, with a stand-in model."""
import json
import shutil
import threading
import time

import pytest
from fastapi.testclient import TestClient

from evals.cases import demo_case
from recoup import sample
from recoup.server import create_app
from tests.scripted import Scripted

GOOD = ("Hello, invoice INV-2041 differs from our paperwork. Copy paper CP-A480 was billed at 14.50 and SA-2026 says 13.20, a "
        "difference of 52.00. Please send a credit note for 52.00. Kind regards,")


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, make_model=lambda tracing: Scripted(demo_case(sample.documents()), letters=[GOOD]))
    return TestClient(app)


def run(client):
    rid = client.post("/api/runs", json={"supplier": sample.SUPPLIER, "invoice_id": "INV-2041"}).json()["run_id"]
    events = [json.loads(l[6:]) for l in client.get(f"/api/runs/{rid}/events").text.splitlines() if l.startswith("data: ")]
    assert events[-1]["type"] == "end"
    return rid, events[:-1]


def test_sample_invoice_end_to_end(client):
    rid, events = run(client)
    done = events[-1]
    assert done["type"] == "done", done
    assert done["totals"] == {"subtotal": "1558.55", "dispute": "335.02", "ask": "0.00", "pay": "1223.53"}
    handed = [(e["type"], e["line_no"]) for e in events if e["type"] in ("proved", "review")]  # the page shows who has the claim
    assert len(handed) == 10 and all(p == ("proved", r[1]) for p, r in zip(handed[::2], handed[1::2]))
    assert client.post(f"/api/runs/{rid}/letter").status_code == 400  # nothing decided yet
    assert client.post(f"/api/runs/{rid}/send", json={"to": "a@b.co", "subject": "x", "body": "y"}).status_code == 400
    for v in (v for v in done["verdicts"] if v["kind"] == "dispute"):
        yes = v["claim"] == "price_above_agreed"
        r = client.post(f"/api/runs/{rid}/decisions", json={"line_no": v["line_no"], "claim": v["claim"], "approve": yes,
                                                            "reason": "We asked for pallets", "remember": v["claim"] == "unagreed_fee"})
        assert r.status_code == 200
    letter = client.post(f"/api/runs/{rid}/letter").json()
    assert letter["body"] == GOOD and letter["to"] == "accounts@harborpaper.example"
    sent = client.post(f"/api/runs/{rid}/send", json={"to": letter["to"], "subject": letter["subject"], "body": letter["body"]}).json()
    assert sent["sent"] is False and "nothing was sent" in sent["text"]
    menu = client.get("/api/state").json()["suppliers"][0]["runs"]
    assert [(r["invoice_id"], r["over"], r["ask"]) for r in menu] == [("INV-2041", "52.00", False)]  # accepted charges are left out
    rules = client.get("/api/state").json()["suppliers"][0]["rulings"]
    assert [(r["item"], r["limit"]) for r in rules] == [("Pallet handling fee", "35.00")]
    # The next run may no longer dispute that fee: the gate enforces the owner's decision.
    _, events = run(client)
    assert any(e["type"] == "rejected" and e["rule"] == "ruling" for e in events)


def test_short_delivery_cannot_become_a_rule(client):
    rid, _ = run(client)
    r = client.post(f"/api/runs/{rid}/decisions", json={"line_no": 4, "claim": "short_delivery", "approve": False, "remember": True})
    assert r.status_code == 400


def test_a_new_supplier_starts_with_a_dropped_invoice(client):
    paper = "Kaveri Traders Pvt Ltd\nTAX INVOICE No. KT/26-27/118\nRice   2   10.00   20.00\nTotal   20.00\n"
    got = client.post("/api/read", params={"name": "scan.txt"}, content=paper.encode()).json()
    assert (got["kind"], got["doc_id"], got["supplier"]) == ("invoice", "KT/26-27/118", "Kaveri Traders Pvt Ltd")
    new = {k: got[k] for k in ("kind", "doc_id", "text")}
    assert client.post(f"/api/suppliers/{got['supplier']}/docs", json=new).status_code == 200
    assert client.post(f"/api/suppliers/{got['supplier']}/docs", json=new).status_code == 409
    mine = next(s for s in client.get("/api/state").json()["suppliers"] if s["name"] == got["supplier"])
    assert mine["docs"][0]["id"] == "KT/26-27/118"
    assert client.put(f"/api/suppliers/{got['supplier']}/docs/KT%2F26-27%2F118", json={"text": "changed"}).status_code == 200
    assert client.post("/api/suppliers/..%2Fout/docs", json=new).status_code in (400, 404, 405)
    assert client.post("/api/suppliers/.hidden/docs", json=new).status_code == 400
    assert client.post("/api/read", params={"name": "x.exe"}, content=b"MZ").status_code == 400


def test_a_check_cut_off_by_closing_recoup_finishes_after_it_is_opened_again(tmp_path):
    slow = Scripted(demo_case(sample.documents()))
    answer = slow.answer
    slow.answer = lambda body: (len(slow.requests) == 6 and hold.wait(30), answer(body))[1]
    hold, first = threading.Event(), TestClient(create_app(tmp_path, make_model=lambda tracing: slow))
    rid = first.post("/api/runs", json={"supplier": sample.SUPPLIER, "invoice_id": "INV-2041"}).json()["run_id"]
    while len(slow.requests) < 6:
        time.sleep(0.02)
    for left in range(9, -1, -1):  # the disk, as a power cut at this moment would leave it
        try:
            shutil.copytree(tmp_path, tmp_path / "later")
            break
        except shutil.Error:  # Omega renewed its lock file during the copy, so this copy is not one moment. Take another.
            shutil.rmtree(tmp_path / "later")
            if not left:
                raise
    hold.set()
    second = TestClient(create_app(tmp_path / "later", make_model=lambda tracing: Scripted(demo_case(sample.documents()))))
    events = [json.loads(l[6:]) for l in second.get(f"/api/runs/{rid}/events").text.splitlines() if l.startswith("data: ")]
    assert {"interrupted", "resumed", "done"} <= {e["type"] for e in events} and events[-1]["status"] == "done"
    first.get(f"/api/runs/{rid}/events")  # let the first one end before the folder goes away


def test_other_websites_cannot_use_it(client):
    assert client.post("/api/reset", headers={"origin": "https://example.com"}).status_code == 403
    assert client.post("/api/reset", headers={"origin": "http://testserver"}).status_code == 200


def test_paths_stay_inside_the_supplier_folder(client):
    assert client.put("/api/suppliers/..%2F..%2Fetc/docs/passwd", json={"text": "x"}).status_code in (404, 405)
    assert client.post(f"/api/suppliers/{sample.SUPPLIER}/docs", json={"kind": "invoice", "doc_id": "../x", "text": "x"}).status_code == 400

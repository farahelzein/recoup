"""The whole owner flow over HTTP, with a stand-in model."""
import json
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
    for _ in range(100):
        events = [json.loads(l[6:]) for l in client.get(f"/api/runs/{rid}/events").text.splitlines() if l.startswith("data: ")]
        if events and events[-1]["type"] in ("done", "failed"):
            return rid, events
        time.sleep(0.05)
    raise AssertionError("the run did not finish")


def test_sample_invoice_end_to_end(client):
    rid, events = run(client)
    done = events[-1]
    assert done["type"] == "done", done
    assert done["totals"] == {"subtotal": "1558.55", "dispute": "335.02", "ask": "0.00", "pay": "1223.53"}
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
    rules = client.get("/api/state").json()["suppliers"][0]["rulings"]
    assert [(r["item"], r["limit"]) for r in rules] == [("Pallet handling fee", "35.00")]
    # The next run may no longer dispute that fee: the gate enforces the owner's decision.
    _, events = run(client)
    assert any(e["type"] == "rejected" and e["rule"] == "ruling" for e in events)


def test_short_delivery_cannot_become_a_rule(client):
    rid, _ = run(client)
    r = client.post(f"/api/runs/{rid}/decisions", json={"line_no": 4, "claim": "short_delivery", "approve": False, "remember": True})
    assert r.status_code == 400


def test_paths_stay_inside_the_supplier_folder(client):
    assert client.put("/api/suppliers/..%2F..%2Fetc/docs/passwd", json={"text": "x"}).status_code in (404, 405)
    assert client.post(f"/api/suppliers/{sample.SUPPLIER}/docs", json={"kind": "invoice", "doc_id": "../x", "text": "x"}).status_code == 400

"""The sample supplier used in the demo: seven invoice lines, five real problems and two traps."""
from __future__ import annotations

import shutil
from pathlib import Path

from evals.cases import NAMES, amendment, contract, fee, goods, invoice, note, order

SUPPLIER = "Harbor Paper Supply"
CP, TN, EN, LB, BX = NAMES


def documents() -> dict[str, str]:
    prices = {CP: "13.20", TN: "61.00", EN: "4.10", LB: "7.25", BX: "3.80"}
    rows = [goods(1, CP, 40, "14.50"), goods(2, TN, 6, "64.00"), goods(3, EN, 30, "4.10"), goods(4, LB, 24, "7.25"),
            goods(5, BX, 50, "3.80"), fee(6, "Fuel surcharge", "72.55"), fee(7, "Pallet handling fee", "35.00")]
    ordered = [(CP, 40), (TN, 6), (EN, 30), (LB, 24), (BX, 50)]
    return {
        "invoice__INV-2041": invoice(rows),
        "invoice__INV-2033": invoice([goods(1, BX, 50, "3.80")], "INV-2033", "2026-11-14"),
        "contract__SA-2026": contract(prices),
        "amendment__AM-01": amendment({TN: "64.00"}, "AM-01", "2026-10-01"),
        "purchase_order__PO-7001": order([(i, q, prices[i]) for i, q in ordered]),
        "delivery_note__DN-5488": note([(BX, 50, 50)], "DN-5488", "2026-11-13"),
        "delivery_note__DN-5501": note([(CP, 40, 40), (TN, 6, 6), (EN, 30, 18), (LB, 24, 20)]),
        "delivery_note__DN-5517": note([(EN, 12, 12)], "DN-5517", "2026-11-19"),
    }


def reset(workspace: Path) -> None:
    folder = workspace / SUPPLIER
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for name, text in documents().items():
        (folder / f"{name}.txt").write_text(text, encoding="utf-8")

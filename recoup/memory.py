"""Owner rulings, kept between runs. Memory is enforced by the gate, not left to the model."""
from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path


class Memory:
    def __init__(self, path: Path | str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE IF NOT EXISTS rulings (id INTEGER PRIMARY KEY, supplier TEXT, claim TEXT, "
                        "item TEXT, max_value TEXT, reason TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)")

    def add(self, supplier: str, claim: str, item: str, limit: Decimal, reason: str) -> int:
        cur = self.db.execute("INSERT INTO rulings (supplier, claim, item, max_value, reason) VALUES (?,?,?,?,?)",
                              (supplier, claim, item, str(limit), reason))
        self.db.commit()
        return cur.lastrowid

    def rulings(self, supplier: str) -> list[dict]:
        rows = self.db.execute("SELECT * FROM rulings WHERE supplier=? ORDER BY id", (supplier,))
        return [{"id": r["id"], "claim": r["claim"], "item": r["item"], "limit": r["max_value"], "reason": r["reason"]}
                for r in rows]

    def forget(self, ruling_id: int) -> None:
        self.db.execute("DELETE FROM rulings WHERE id=?", (ruling_id,))
        self.db.commit()

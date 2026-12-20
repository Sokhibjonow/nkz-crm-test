"""Дневная сводка и проверочные выборки."""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from nkz.importer import connect

REPORT_SQL = Path(__file__).with_name("report.sql")


def daily_summary(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(REPORT_SQL.read_text(encoding="utf-8")).fetchall()
    return [dict(r) for r in rows]


def lead_chain(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM lead_chain ORDER BY lead_at, source, account, external_id"
    ).fetchall()
    return [dict(r) for r in rows]


def reconciliation(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM reconciliation ORDER BY issue, ref").fetchall()
    return [dict(r) for r in rows]


def _table(rows: list[dict]) -> str:
    if not rows:
        return "(пусто)"
    cols = list(rows[0])
    data = [["" if r[c] is None else str(r[c]) for c in cols] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in data)) for i, c in enumerate(cols)]
    line = lambda cells: " | ".join(s.ljust(w) for s, w in zip(cells, widths))
    return "\n".join([line(cols), "-+-".join("-" * w for w in widths), *map(line, data)])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Дневная сводка")
    parser.add_argument("--db", default="nkz.db")
    args = parser.parse_args(argv)
    conn = connect(args.db)

    print("Дневная сводка (дата по Москве)\n")
    print(_table(daily_summary(conn)))
    print("\nСквозная цепочка\n")
    chain = lead_chain(conn)
    keep = ["source", "account", "external_id", "visit_id", "booking_id",
            "house_nights", "cancelled_at", "first_payment_id"]
    print(_table([{k: r[k] for k in keep} for r in chain]))
    print("\nНа сверку\n")
    print(_table(reconciliation(conn)))


if __name__ == "__main__":
    main()

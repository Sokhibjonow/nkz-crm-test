"""Идемпотентный импорт событий из JSONL в SQLite.

Каждое событие получает естественный ключ (event_key). Повтор того же события
игнорируется, повтор с другим содержимым попадает в import_conflicts.
Порядок событий не важен: связи между сущностями собираются при чтении.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

SCHEMA = Path(__file__).with_name("schema.sql")
# Москва живёт в UTC+3 без перехода на летнее время с 2014 года.
MSK = timezone(timedelta(hours=3), "MSK")


class EventError(ValueError):
    """Событие не распознано или в нём не хватает полей."""


def connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    return conn


def _parse_time(value: str) -> tuple[str, str]:
    """Возвращает (UTC ISO, дата по Москве). Время без зоны считаем московским."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MSK)
    utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return utc, dt.astimezone(MSK).date().isoformat()


def _require(event: dict, *fields: str) -> None:
    missing = [f for f in fields if event.get(f) in (None, "")]
    if missing:
        raise EventError(f"{event.get('type')}: нет полей {missing}")


def event_key(event: dict) -> str:
    t = event.get("type")
    if t == "lead":
        _require(event, "source", "account", "external_id")
        return f"lead:{event['source']}:{event['account']}:{event['external_id']}"
    if t == "visit":
        _require(event, "visit_id")
        return f"visit:{event['visit_id']}"
    if t == "booking":
        _require(event, "booking_id")
        return f"booking:{event['booking_id']}"
    if t == "booking_cancelled":
        _require(event, "booking_id")
        return f"booking_cancelled:{event['booking_id']}"
    if t == "payment":
        _require(event, "payment_id")
        return f"payment:{event['payment_id']}"
    raise EventError(f"неизвестный тип события: {t!r}")


def _apply(conn: sqlite3.Connection, event: dict) -> None:
    """Записывает событие в нормализованные таблицы. Повтор ничего не меняет."""
    t = event["type"]
    utc, local_date = _parse_time(event["occurred_at"])
    if t == "lead":
        conn.execute(
            "INSERT INTO leads (source, account, external_id, visit_id, created_at, local_date)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (event["source"], event["account"], str(event["external_id"]),
             event.get("visit_id"), utc, local_date),
        )
    elif t == "visit":
        conn.execute(
            "INSERT INTO visits (visit_id, utm_source, visited_at) VALUES (?, ?, ?)"
            " ON CONFLICT DO NOTHING",
            (event["visit_id"], event.get("utm_source"), utc),
        )
    elif t == "booking":
        _require(event, "lead", "house_nights")
        lead = event["lead"]
        _require(lead | {"type": "booking.lead"}, "source", "account", "external_id")
        conn.execute(
            "INSERT INTO bookings (booking_id, lead_source, lead_account, lead_external_id,"
            " house_nights, created_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (event["booking_id"], lead["source"], lead["account"], str(lead["external_id"]),
             int(event["house_nights"]), utc),
        )
    elif t == "booking_cancelled":
        conn.execute(
            "INSERT INTO booking_cancellations (booking_id, cancelled_at) VALUES (?, ?)"
            " ON CONFLICT DO NOTHING",
            (event["booking_id"], utc),
        )
    elif t == "payment":
        _require(event, "booking_id", "amount")
        conn.execute(
            "INSERT INTO payments (payment_id, booking_id, amount, paid_at, local_date)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (event["payment_id"], event["booking_id"], int(event["amount"]), utc, local_date),
        )


def import_events(conn: sqlite3.Connection, events: Iterable[dict]) -> dict:
    """Импортирует события. Возвращает счётчики: new / duplicate / conflict."""
    stats = {"new": 0, "duplicate": 0, "conflict": 0}
    with conn:  # одна транзакция: при ошибке не остаётся половины импорта
        for event in events:
            key = event_key(event)
            _require(event, "occurred_at")
            payload = json.dumps(event, sort_keys=True, ensure_ascii=False)
            utc, _ = _parse_time(event["occurred_at"])
            row = conn.execute(
                "SELECT payload FROM raw_events WHERE event_key = ?", (key,)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO raw_events (event_key, type, payload, occurred_at)"
                    " VALUES (?, ?, ?, ?)",
                    (key, event["type"], payload, utc),
                )
                _apply(conn, event)
                stats["new"] += 1
            elif row["payload"] == payload:
                stats["duplicate"] += 1
            else:
                conn.execute(
                    "INSERT INTO import_conflicts (event_key, stored_payload, incoming_payload)"
                    " VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                    (key, row["payload"], payload),
                )
                stats["conflict"] += 1
    return stats


def read_jsonl(path: str | Path) -> list[dict]:
    events = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise EventError(f"{path}:{n}: некорректный JSON: {e}") from e
    return events


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Импорт событий в базу")
    parser.add_argument("files", nargs="+", help="JSONL-файлы с событиями")
    parser.add_argument("--db", default="nkz.db", help="путь к SQLite (по умолчанию nkz.db)")
    args = parser.parse_args(argv)

    conn = connect(args.db)
    for path in args.files:
        stats = import_events(conn, read_jsonl(path))
        print(f"{path}: новых {stats['new']}, повторов {stats['duplicate']},"
              f" конфликтов {stats['conflict']}")


if __name__ == "__main__":
    main()

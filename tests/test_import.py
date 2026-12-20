import itertools
import random
from pathlib import Path

import pytest

from nkz.importer import EventError, connect, import_events, read_jsonl
from nkz.report import daily_summary, lead_chain, reconciliation

SAMPLE = Path(__file__).resolve().parent.parent / "events" / "sample.jsonl"
DAY = "2026-12-20"
EXPECTED = [{"day": DAY, "leads": 3, "first_prepayments": 1, "house_nights": 2}]


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "test.db")
    yield c
    c.close()


@pytest.fixture
def events():
    return read_jsonl(SAMPLE)


def summary_after(conn, events):
    import_events(conn, events)
    return daily_summary(conn)


def test_sample_summary(conn, events):
    assert summary_after(conn, events) == EXPECTED


def test_reimport_gives_same_numbers(conn, events):
    first = summary_after(conn, events)
    stats = import_events(conn, events)
    assert stats["new"] == 0 and stats["conflict"] == 0
    assert daily_summary(conn) == first == EXPECTED


def test_reimport_after_reopening_db(tmp_path, events):
    db = tmp_path / "persist.db"
    c1 = connect(db)
    import_events(c1, events)
    c1.close()
    c2 = connect(db)
    import_events(c2, events)
    assert daily_summary(c2) == EXPECTED


def test_duplicate_lead_counted_once(conn, events):
    import_events(conn, events)
    count = conn.execute(
        "SELECT COUNT(*) FROM leads WHERE account = 'vk1' AND external_id = '42'"
    ).fetchone()[0]
    assert count == 1


def test_same_id_in_two_vk_accounts_are_two_leads(conn, events):
    import_events(conn, events)
    accounts = {r[0] for r in conn.execute(
        "SELECT account FROM leads WHERE external_id = '42'")}
    assert accounts == {"vk1", "vk2"}


def test_duplicate_payment_and_surcharge_keep_one_first_prepayment(conn, events):
    import_events(conn, events)
    rows = conn.execute("SELECT payment_id FROM first_prepayments").fetchall()
    assert [r[0] for r in rows] == ["P1"]
    assert conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 2  # P1 и P2


def test_cancelled_before_payment_is_not_sold(conn, events):
    import_events(conn, events)
    row = conn.execute(
        "SELECT COUNT(*) FROM first_prepayments WHERE booking_id = 'B2'").fetchone()
    assert row[0] == 0


def test_form_linked_to_visit_that_arrived_later(conn, events):
    import_events(conn, events)
    site = [r for r in lead_chain(conn) if r["source"] == "site"]
    assert site[0]["visit_id"] == "V1" and site[0]["utm_source"] == "yandex"


def test_full_chain_for_lead_a(conn, events):
    import_events(conn, events)
    a = [r for r in lead_chain(conn) if r["account"] == "vk1"][0]
    assert (a["booking_id"], a["house_nights"], a["first_payment_id"]) == ("B1", 2, "P1")


def test_form_waits_for_visit_on_reconciliation(conn, events):
    without_visit = [e for e in events if e["type"] != "visit"]
    import_events(conn, without_visit)
    assert {"issue": "form_waiting_for_visit", "ref": "F1"} in reconciliation(conn)
    import_events(conn, [e for e in events if e["type"] == "visit"])
    assert reconciliation(conn) == []


def test_reversed_order(conn, events):
    assert summary_after(conn, list(reversed(events))) == EXPECTED


@pytest.mark.parametrize("seed", range(50))
def test_random_order(conn, events, seed):
    shuffled = events[:]
    random.Random(seed).shuffle(shuffled)
    assert summary_after(conn, shuffled) == EXPECTED
    assert reconciliation(conn) == []


def test_every_order_of_booking_payment_and_cancellation(tmp_path, events):
    """Бронь, оплаты и отмена приходят во всех возможных порядках."""
    head = [e for e in events if e["type"] in ("lead", "visit")]
    tail = [e for e in events if e["type"] not in ("lead", "visit")]
    for i, order in enumerate(itertools.permutations(tail)):
        if i % 97:  # 7! = 5040 вариантов, проверяем каждый 97-й
            continue
        c = connect(tmp_path / f"perm{i}.db")
        assert summary_after(c, head + list(order)) == EXPECTED, order
        c.close()


def test_payment_before_booking_counts_once_booking_arrives(conn, events):
    payments = [e for e in events if e["type"] == "payment"]
    rest = [e for e in events if e["type"] != "payment"]
    no_b1 = [e for e in rest if e.get("booking_id") != "B1"]
    import_events(conn, no_b1 + payments)
    assert daily_summary(conn)[0]["first_prepayments"] == 0
    issues = {r["issue"] for r in reconciliation(conn)}
    assert "payment_without_booking" in issues
    import_events(conn, rest)
    assert daily_summary(conn) == EXPECTED
    assert reconciliation(conn) == []


def test_earlier_payment_arriving_late_becomes_first(conn, events):
    """Если раньше всех оплатили, но вебхук пришёл последним, первой будет она."""
    late_but_earlier = {"type": "payment", "payment_id": "P0", "booking_id": "B1",
                        "amount": 500000, "occurred_at": "2026-12-20T11:30:00+03:00"}
    import_events(conn, events + [late_but_earlier])
    rows = conn.execute("SELECT payment_id FROM first_prepayments").fetchall()
    assert [r[0] for r in rows] == ["P0"]
    assert daily_summary(conn) == EXPECTED


def test_conflicting_duplicate_goes_to_reconciliation(conn, events):
    import_events(conn, events)
    changed = {"type": "payment", "payment_id": "P1", "booking_id": "B1",
               "amount": 999, "occurred_at": "2026-12-20T12:00:00+03:00"}
    stats = import_events(conn, [changed])
    assert stats["conflict"] == 1
    assert {"issue": "conflicting_duplicate", "ref": "payment:P1"} in reconciliation(conn)
    assert daily_summary(conn) == EXPECTED  # первая версия не перезаписана


def test_moscow_date_boundary(conn):
    """23:30 по Москве 20.12 — это 20:30 UTC; сводка относит к 20.12."""
    evs = [
        {"type": "lead", "source": "vk", "account": "vk1", "external_id": "7",
         "occurred_at": "2026-12-20T20:30:00+00:00"},
        {"type": "booking", "booking_id": "B9", "house_nights": 3,
         "lead": {"source": "vk", "account": "vk1", "external_id": "7"},
         "occurred_at": "2026-12-20T20:40:00+00:00"},
        {"type": "payment", "payment_id": "P9", "booking_id": "B9", "amount": 1,
         "occurred_at": "2026-12-20T21:10:00+00:00"},  # 00:10 по Москве 21.12
    ]
    import_events(conn, evs)
    assert daily_summary(conn) == [
        {"day": "2026-12-20", "leads": 1, "first_prepayments": 0, "house_nights": 0},
        {"day": "2026-12-21", "leads": 0, "first_prepayments": 1, "house_nights": 3},
    ]


def test_bad_event_rolls_back_whole_batch(conn, events):
    bad = {"type": "payment", "payment_id": "PX", "occurred_at": "2026-12-20T13:00:00+03:00"}
    with pytest.raises(EventError):
        import_events(conn, events + [bad])
    assert conn.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0] == 0

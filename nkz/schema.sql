-- Сырые события: журнал всего, что пришло. event_key — естественный ключ события,
-- повтор того же события не создаёт новую строку (идемпотентность).
CREATE TABLE IF NOT EXISTS raw_events (
    event_key    TEXT PRIMARY KEY,
    type         TEXT NOT NULL,
    payload      TEXT NOT NULL,          -- канонический JSON
    occurred_at  TEXT NOT NULL,          -- UTC, ISO 8601
    imported_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Повтор с тем же ключом, но другим содержимым: на ручную сверку.
CREATE TABLE IF NOT EXISTS import_conflicts (
    event_key        TEXT NOT NULL,
    stored_payload   TEXT NOT NULL,
    incoming_payload TEXT NOT NULL,
    PRIMARY KEY (event_key, incoming_payload)
);

-- Заявка уникальна в паре (источник, кабинет, внешний ID):
-- ID 42 из кабинета ВК 1 и ID 42 из кабинета ВК 2 — разные заявки.
CREATE TABLE IF NOT EXISTS leads (
    source       TEXT NOT NULL,          -- vk | site
    account      TEXT NOT NULL,          -- кабинет ВК или 'site'
    external_id  TEXT NOT NULL,
    visit_id     TEXT,                   -- для формы сайта
    created_at   TEXT NOT NULL,          -- UTC
    local_date   TEXT NOT NULL,          -- дата по Москве
    PRIMARY KEY (source, account, external_id)
);

-- Внешних ключей между таблицами нет намеренно: события приходят в любом порядке
-- (визит после формы, оплата до брони). Связи собираются при чтении.
CREATE TABLE IF NOT EXISTS visits (
    visit_id     TEXT PRIMARY KEY,
    utm_source   TEXT,
    visited_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookings (
    booking_id        TEXT PRIMARY KEY,
    lead_source       TEXT NOT NULL,
    lead_account      TEXT NOT NULL,
    lead_external_id  TEXT NOT NULL,
    house_nights      INTEGER NOT NULL CHECK (house_nights > 0),
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS booking_cancellations (
    booking_id    TEXT PRIMARY KEY,
    cancelled_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    payment_id   TEXT PRIMARY KEY,
    booking_id   TEXT NOT NULL,
    amount       INTEGER NOT NULL,       -- в копейках
    paid_at      TEXT NOT NULL,          -- UTC
    local_date   TEXT NOT NULL           -- дата по Москве
);

-- Первая предоплата брони: самая ранняя оплата, при равном времени — по payment_id.
-- Учитывается, только если бронь не отменили до этой оплаты.
CREATE VIEW IF NOT EXISTS first_prepayments AS
WITH ranked AS (
    SELECT p.*,
           ROW_NUMBER() OVER (PARTITION BY p.booking_id
                              ORDER BY p.paid_at, p.payment_id) AS rn
    FROM payments p
)
SELECT r.booking_id, r.payment_id, r.paid_at, r.local_date, b.house_nights
FROM ranked r
JOIN bookings b ON b.booking_id = r.booking_id
LEFT JOIN booking_cancellations c ON c.booking_id = r.booking_id
WHERE r.rn = 1
  AND (c.cancelled_at IS NULL OR c.cancelled_at > r.paid_at);

-- Сквозная цепочка: визит → заявка → бронь → первая предоплата.
CREATE VIEW IF NOT EXISTS lead_chain AS
SELECT l.source, l.account, l.external_id,
       l.visit_id, v.utm_source, v.visited_at,
       l.created_at AS lead_at,
       b.booking_id, b.house_nights,
       c.cancelled_at,
       fp.payment_id AS first_payment_id, fp.paid_at AS first_paid_at
FROM leads l
LEFT JOIN visits v ON v.visit_id = l.visit_id
LEFT JOIN bookings b ON b.lead_source = l.source
                    AND b.lead_account = l.account
                    AND b.lead_external_id = l.external_id
LEFT JOIN booking_cancellations c ON c.booking_id = b.booking_id
LEFT JOIN first_prepayments fp ON fp.booking_id = b.booking_id;

-- Что требует внимания: несвязанные или противоречивые данные.
CREATE VIEW IF NOT EXISTS reconciliation AS
SELECT 'payment_without_booking' AS issue, p.payment_id AS ref
FROM payments p LEFT JOIN bookings b ON b.booking_id = p.booking_id
WHERE b.booking_id IS NULL
UNION ALL
SELECT 'booking_without_lead', b.booking_id
FROM bookings b LEFT JOIN leads l ON l.source = b.lead_source
                                 AND l.account = b.lead_account
                                 AND l.external_id = b.lead_external_id
WHERE l.external_id IS NULL
UNION ALL
SELECT 'form_waiting_for_visit', l.external_id
FROM leads l LEFT JOIN visits v ON v.visit_id = l.visit_id
WHERE l.visit_id IS NOT NULL AND v.visit_id IS NULL
UNION ALL
SELECT 'payment_after_cancellation', p.payment_id
FROM payments p JOIN booking_cancellations c ON c.booking_id = p.booking_id
WHERE p.paid_at >= c.cancelled_at
UNION ALL
SELECT 'conflicting_duplicate', event_key FROM import_conflicts;

-- Дневная сводка по московской дате.
-- Заявки считаются по дате заявки, предоплаты и домо-ночи — по дате первой предоплаты.
WITH days AS (
    SELECT local_date AS day FROM leads
    UNION
    SELECT local_date FROM first_prepayments
)
SELECT d.day,
       (SELECT COUNT(*) FROM leads l WHERE l.local_date = d.day)                    AS leads,
       (SELECT COUNT(*) FROM first_prepayments f WHERE f.local_date = d.day)        AS first_prepayments,
       (SELECT COALESCE(SUM(f.house_nights), 0)
          FROM first_prepayments f WHERE f.local_date = d.day)                      AS house_nights
FROM days d
ORDER BY d.day;

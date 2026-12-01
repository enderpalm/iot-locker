\set ON_ERROR_STOP on
-- Demo data for the Grafana dashboard. For a demo or mock database only.
-- Run from the Backend folder:
--   docker compose exec -T db psql -U vault -d vault < grafana/demo-data.sql
-- Safe to re-run: it removes the earlier demo orders, demo user, demo alerts and demo face attempts first.
-- Telemetry rows are not tagged, so each run adds another 24 h copy of them (the old copies stay). This is accepted.
-- ponytail: the time-series demo rows can't be told apart from real ones, and they age out with the 30-day
-- retention. Use this script only on a demo database, before the real locker is connected.
-- Demo markers: user discord_id 'demo-dashboard', orders note 'demo-data', alerts detail 'demo-data',
-- face_attempts compared = 99.
BEGIN;

-- Earlier demo rows
DELETE FROM orders WHERE user_id IN (SELECT id FROM users WHERE discord_id = 'demo-dashboard');
DELETE FROM users WHERE discord_id = 'demo-dashboard';
DELETE FROM alerts WHERE detail = 'demo-data';
DELETE FROM face_attempts WHERE compared = 99;

INSERT INTO users (discord_id, display_name, role) VALUES ('demo-dashboard', 'Dashboard demo', 'recipient');

-- About 40 orders over the last 7 days: ~60% face, ~30% link, ~10% removed by an admin.
INSERT INTO orders (user_id, delivery_app, note, code, status, compartment, created_at, stored_at, collected_at, collected_method)
SELECT u.id, 'Demo', 'demo-data', lpad(floor(random() * 1000)::int::text, 3, '0'),
       CASE WHEN o.pick < 0.9 THEN 'collected' ELSE 'removed_by_admin' END,
       1 + (o.n % 2),
       o.stored_at - interval '30 minutes', o.stored_at,
       o.stored_at + o.wait * interval '1 minute',
       CASE WHEN o.pick < 0.6 THEN 'face' WHEN o.pick < 0.9 THEN 'link' ELSE 'admin' END
FROM (
    SELECT n, random() AS pick,
           now() - interval '11 hours' - random() * interval '6 days' AS stored_at,
           5 + floor(random() * 596) AS wait   -- 5 to 600 minutes
    FROM generate_series(1, 40) n
) o
CROSS JOIN (SELECT id FROM users WHERE discord_id = 'demo-dashboard') u;

-- Last 24 h, one row per minute. Compartment c holds a 300-1500 g parcel in some 60-minute windows of each 2 h block.
-- Window rule: block b = m / 120, minute r = m % 120; a parcel sits there when (b + c) % 3 = 0 and r is 20 to 79.
INSERT INTO telemetry_weight (ts, compartment, grams)
SELECT date_trunc('minute', now()) - interval '24 hours' + m * interval '1 minute', c,
       CASE WHEN (m / 120 + c) % 3 = 0 AND m % 120 BETWEEN 20 AND 79
            THEN 300 + ((m / 120) * 397 + c * 211) % 1200 + round(random() * 3)
            ELSE 0 END
FROM generate_series(1, 2) c, generate_series(0, 1440) m;

-- Door changes around each parcel window: outer door opens, closes and locks; inner door opens at pickup.
INSERT INTO telemetry_doors (ts, door, closed, locked)
SELECT base, d, true, true
FROM (SELECT date_trunc('minute', now()) - interval '24 hours' AS base) t,
     unnest(ARRAY['c1_out', 'c1_in', 'c2_out', 'c2_in']) d;
INSERT INTO telemetry_doors (ts, door, closed, locked)
SELECT base + (b * 120 + e.minute) * interval '1 minute', 'c' || c || e.side, e.closed, e.closed
FROM (SELECT date_trunc('minute', now()) - interval '24 hours' AS base) t,
     generate_series(1, 2) c, generate_series(0, 11) b,
     (VALUES (18, '_out', false), (20, '_out', true), (79, '_in', false), (81, '_in', true)) e(minute, side, closed)
WHERE (b + c) % 3 = 0;

-- Light every minute, presence now and then.
INSERT INTO telemetry_env (ts, lux, present)
SELECT date_trunc('minute', now()) - interval '24 hours' + m * interval '1 minute',
       20 + random() * 380, random() < 0.08
FROM generate_series(0, 1440) m;

-- About 60 face attempts over 7 days: mostly match + pass, some fail, a few unavailable.
INSERT INTO face_attempts (ts, attempt_id, attempt_no, compared, score, match, liveness_result, liveness_score, latency_ms, fps)
SELECT ts, gen_random_uuid(), 1 + floor(random() * 3)::int, 99,
       CASE WHEN u < 0.75 OR (u >= 0.93 AND u < 0.97) THEN 0.363 + random() * 0.6 ELSE random() * 0.36 END,
       CASE WHEN u < 0.75 THEN true WHEN u < 0.85 THEN false WHEN u < 0.93 THEN false WHEN u < 0.97 THEN true ELSE false END,
       CASE WHEN u < 0.85 THEN 'pass' WHEN u < 0.97 THEN 'fail' ELSE 'unavailable' END,
       random(), 200 + floor(random() * 700)::int, round((2.5 + random() * 2.5)::numeric, 1)
FROM (SELECT now() - random() * interval '7 days' AS ts, random() AS u FROM generate_series(1, 60)) f;

-- About 15 alerts over 7 days, about 70% acknowledged.
INSERT INTO alerts (type, door, detail, created_at, acked_at)
SELECT type, door, 'demo-data', created_at,
       CASE WHEN acked THEN least(created_at + interval '5 minutes', now()) END
FROM (
    SELECT (ARRAY['forced_door', 'door_left_open', 'interlock_fault', 'tamper',
                  'face_failures', 'bad_codes', 'no_weight', 'liveness_unavailable',
                  'after_hours_motion'])[1 + floor(random() * 9)::int] AS type,
           (ARRAY['c1_out', 'c1_in', 'c2_out', 'c2_in'])[1 + floor(random() * 4)::int] AS door,
           now() - random() * interval '7 days' AS created_at,
           random() < 0.7 AS acked
    FROM generate_series(1, 15)
) a;

COMMIT;

-- Outside the transaction: fill the per-minute weight view now instead of waiting for its policy.
CALL refresh_continuous_aggregate('weight_1min', NULL, NULL);

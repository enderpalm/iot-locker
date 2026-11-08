-- Mock seed. Runs once on an empty users table.
-- Known tokens: pickup link /pickup/mock-pickup-token (carol, compartment 2), invite /invite/mock-invite-token.
INSERT INTO users (id, discord_id, display_name, first_name, last_name, role, status, banned_until, ban_reason,
                   consent_at, face_enrolled, created_at) VALUES
 (1, 'mock-super',   'super.sam',  'Sam',    'Superadmin', 'superadmin', 'active', NULL, NULL, now(), false, now() - interval '30 days'),
 (2, 'mock-admin-1', 'desk.dana',  'Dana',   'Desk',       'admin',      'active', NULL, NULL, now(), true,  now() - interval '20 days'),
 (3, 'mock-admin-2', 'desk.eli',   'Eli',    'Frontdesk',  'admin',      'active', NULL, NULL, now(), false, now() - interval '19 days'),
 (4, 'mock-r1',      'alice.a',    'Alice',  'Anan',       'recipient',  'active', NULL, NULL, now(), true,  now() - interval '10 days'),
 (5, 'mock-r2',      'bob.b',      'Bob',    'Boonmee',    'recipient',  'banned', now() + interval '48 hours',
     'Left parcels overdue three times', now(), false, now() - interval '9 days'),
 (6, 'mock-r3',      'carol.c',    'Carol',  'Chaiyo',     'recipient',  'active', NULL, NULL, now(), true,  now() - interval '8 days');
SELECT setval('users_id_seq', 6);

INSERT INTO bans (user_id, ends_at, reason, created_by) VALUES (5, now() + interval '48 hours', 'Left parcels overdue three times', 2);

INSERT INTO orders (id, user_id, delivery_app, note, code, status, compartment, pickup_token_hash, created_at,
                    code_expires_at, stored_at, late_at, overdue_at, collected_at, cancelled_at, collected_method, removed_by) VALUES
 -- alice: one waiting for a courier, plus history
 (1, 4, 'Grab',      'Leave at the locker please', '111', 'created', NULL, NULL, now() - interval '1 hour', now() + interval '23 hours', NULL, NULL, NULL, NULL, NULL, NULL, NULL),
 (2, 4, 'Shopee',    NULL, '222', 'cancelled', NULL, NULL, now() - interval '3 days', now() - interval '2 days', NULL, NULL, NULL, NULL, now() - interval '3 days', NULL, NULL),
 (3, 4, 'LINE MAN',  NULL, '333', 'collected', 1, NULL, now() - interval '5 days', now() - interval '4 days', now() - interval '5 days', NULL, NULL, now() - interval '5 days' + interval '2 hours', NULL, 'link', NULL),
 (4, 4, 'Lazada',    NULL, '444', 'expired', NULL, NULL, now() - interval '4 days', now() - interval '3 days', NULL, NULL, NULL, NULL, NULL, NULL, NULL),
 (5, 4, 'Kerry',     NULL, '555', 'removed_by_admin', 2, NULL, now() - interval '7 days', now() - interval '6 days', now() - interval '7 days', now() - interval '6 days 12 hours', now() - interval '6 days', now() - interval '5 days 20 hours', NULL, 'admin', 2),
 -- bob (banned): collected by face earlier
 (6, 5, 'Flash',     NULL, '666', 'collected', 1, NULL, now() - interval '2 days', now() - interval '1 day', now() - interval '2 days', NULL, NULL, now() - interval '2 days' + interval '30 minutes', NULL, 'face', NULL),
 -- carol: overdue parcel sitting in compartment 2
 (7, 6, 'Lalamove',  'Fragile', '777', 'stored', 2, encode(sha256('mock-pickup-token'::bytea), 'hex'),
     now() - interval '31 hours', now() - interval '7 hours', now() - interval '30 hours', now() - interval '18 hours', now() - interval '6 hours', NULL, NULL, NULL, NULL);
SELECT setval('orders_id_seq', 7);

UPDATE compartments SET state = 'stored', order_id = 7, updated_at = now() - interval '30 hours' WHERE id = 2;

INSERT INTO warnings (user_id, order_id, reason, created_by) VALUES
 (6, 7, 'Parcel left overdue, please collect today', 2),
 (5, 6, 'Repeated late pickups', 2);

INSERT INTO notifications (user_id, type, title, body, link, order_id, read_at, created_at) VALUES
 (4, 'collected',      'Parcel collected', NULL, NULL, 3, now() - interval '5 days', now() - interval '5 days'),
 (4, 'takeout',        'An admin took your parcel out of the locker', 'It was overdue. Ask the front desk for it.', NULL, 5, NULL, now() - interval '5 days 20 hours'),
 (5, 'ban_started',    'You are timed out for 48 hours', 'Left parcels overdue three times', NULL, NULL, NULL, now() - interval '1 hour'),
 (5, 'warning',        'Warning from the front desk', 'Repeated late pickups', NULL, 6, NULL, now() - interval '2 hours'),
 (6, 'parcel_stored',  'Your parcel is in compartment 2', 'Open it with your face at the locker, or use this one-time link.',
     'http://localhost:5173/pickup/mock-pickup-token', 7, now() - interval '29 hours', now() - interval '30 hours'),
 (6, 'late_reminder',  'Your parcel has been waiting 12 hours', 'Compartment 2. Please collect it.', NULL, 7, NULL, now() - interval '18 hours'),
 (6, 'overdue_notice', 'Your parcel is overdue', 'Compartment 2. Please collect it.', NULL, 7, NULL, now() - interval '6 hours'),
 (6, 'warning',        'Warning from the front desk', 'Parcel left overdue, please collect today', NULL, 7, NULL, now() - interval '5 hours'),
 (2, 'invite_used',    'Your invite was used', 'Carol Chaiyo joined.', NULL, NULL, now() - interval '8 days', now() - interval '8 days');

INSERT INTO alerts (type, door, detail, created_at, acked_by, acked_at) VALUES
 ('forced_door', 'c1_out', 'Door opened while latch locked', now() - interval '2 hours', NULL, NULL),
 ('bad_codes',   NULL,     '3 wrong codes', now() - interval '1 day', 2, now() - interval '23 hours'),
 ('no_weight',   'c2_out', 'Door closed but weight did not rise', now() - interval '3 days', 3, now() - interval '3 days');

INSERT INTO invites (token_hash, created_by, created_at, expires_at) VALUES
 (encode(sha256('mock-invite-token'::bytea), 'hex'), 2, now() - interval '1 hour', now() + interval '23 hours');

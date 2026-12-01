-- The Anti-Fanum Tax Vault: database schema (draft v0.1)
-- PostgreSQL 16 + TimescaleDB. Run once on an empty database (docker-entrypoint-initdb.d).
-- Lines or blocks marked [timescale] need the TimescaleDB extension. Everything else is plain Postgres.
-- Rules: logs and time series reference order IDs, never names. No face images or embeddings live here
-- (embeddings stay on the gateway).

CREATE EXTENSION IF NOT EXISTS timescaledb; -- [timescale]

-- ---------------------------------------------------------------------------
-- Users and invites
-- ---------------------------------------------------------------------------
CREATE TABLE users (
    id                     bigserial PRIMARY KEY,
    discord_id             text UNIQUE,                       -- null after account deletion
    display_name           text,                              -- Discord name; null after account deletion
    first_name             text CHECK (length(first_name) BETWEEN 1 AND 40),  -- typed on register, editable in Settings; null after deletion
    last_name              text CHECK (length(last_name) BETWEEN 1 AND 40),
    avatar_url             text,
    role                   text NOT NULL DEFAULT 'recipient'
                           CHECK (role IN ('recipient', 'admin', 'superadmin')),
    status                 text NOT NULL DEFAULT 'active'
                           CHECK (status IN ('active', 'banned')),
    banned_until           timestamptz,                       -- denormalised from bans for fast checks
    ban_reason             text,
    consent_at             timestamptz,                       -- face-data consent
    face_enrolled          boolean NOT NULL DEFAULT false,
    discord_notifications  boolean NOT NULL DEFAULT true,
    created_at             timestamptz NOT NULL DEFAULT now(),
    deleted_at             timestamptz
);
-- Only one superadmin can exist (seeded from SUPERADMIN_DISCORD_ID).
CREATE UNIQUE INDEX one_superadmin ON users (role) WHERE role = 'superadmin';

CREATE TABLE invites (
    id          bigserial PRIMARY KEY,
    token_hash  text NOT NULL UNIQUE,                         -- only the hash is stored
    created_by  bigint NOT NULL REFERENCES users(id),
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL DEFAULT now() + interval '24 hours',
    used_at     timestamptz,
    used_by     bigint REFERENCES users(id),
    revoked_at  timestamptz
);

-- ---------------------------------------------------------------------------
-- Orders and compartments
-- ---------------------------------------------------------------------------
CREATE TABLE orders (
    id                    bigserial PRIMARY KEY,
    user_id               bigint NOT NULL REFERENCES users(id),
    delivery_app          text NOT NULL CHECK (length(delivery_app) BETWEEN 1 AND 30),  -- a listed app, or what the user typed for Other
    note                  text,
    code                  char(3) NOT NULL CHECK (code ~ '^[0-9]{3}$'),
    -- late and overdue are timestamps, not statuses: the UI derives the chip from them
    status                text NOT NULL DEFAULT 'created'
                          CHECK (status IN ('created', 'stored', 'collected',
                                            'removed_by_admin', 'expired', 'cancelled')),
    compartment           smallint CHECK (compartment IN (1, 2)),
    pickup_token_hash     text UNIQUE,                        -- one-time link, valid until collected
    created_at            timestamptz NOT NULL DEFAULT now(),
    code_expires_at       timestamptz NOT NULL DEFAULT now() + interval '24 hours',
    stored_at             timestamptz,
    late_at               timestamptz,                        -- waiting 12 h, set once
    overdue_at            timestamptz,                        -- waiting 24 h, set once
    collected_at          timestamptz,
    cancelled_at          timestamptz,                        -- recipient cancelled before the drop
    collected_method      text CHECK (collected_method IN ('face', 'link', 'admin')),
    removed_by            bigint REFERENCES users(id),        -- admin who took it out
    CONSTRAINT collected_consistent CHECK (
        (status IN ('collected', 'removed_by_admin')) = (collected_at IS NOT NULL)
    ),
    CONSTRAINT cancelled_consistent CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL))
);
-- A code is unique among orders still waiting for a drop.
CREATE UNIQUE INDEX orders_active_code ON orders (code) WHERE status = 'created';
CREATE INDEX orders_user ON orders (user_id, created_at DESC);
-- Used by the late/overdue job and the "waiting" list for the gateway.
CREATE INDEX orders_waiting ON orders (stored_at) WHERE status = 'stored';

CREATE TABLE compartments (
    id             smallint PRIMARY KEY CHECK (id IN (1, 2)),
    state          text NOT NULL DEFAULT 'free'
                   CHECK (state IN ('free', 'unlocked_outside', 'stored', 'open_inside', 'fault')),
    order_id       bigint UNIQUE REFERENCES orders(id),
    empty_weight_g real NOT NULL DEFAULT 0,                   -- calibrated baseline
    updated_at     timestamptz NOT NULL DEFAULT now()
);
INSERT INTO compartments (id) VALUES (1), (2);

-- ---------------------------------------------------------------------------
-- Courier sessions and code guessing
-- ---------------------------------------------------------------------------
-- Every code try. Lockout rule: 3 failures in 15 minutes for the same session_key OR the same ip.
CREATE TABLE code_attempts (
    id           bigserial PRIMARY KEY,
    session_key  text NOT NULL,                               -- random id kept by the courier page
    ip           inet NOT NULL,
    success      boolean NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX code_attempts_ip ON code_attempts (ip, created_at DESC);
CREATE INDEX code_attempts_session ON code_attempts (session_key, created_at DESC);

-- Created only after a correct code.
CREATE TABLE drop_sessions (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id     bigint NOT NULL REFERENCES orders(id),
    ip           inet NOT NULL,
    compartment  smallint CHECK (compartment IN (1, 2)),
    status       text NOT NULL DEFAULT 'open'
                 CHECK (status IN ('open', 'assigned', 'stored', 'timeout', 'full', 'aborted')),
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Admin: warnings, bans, alerts
-- ---------------------------------------------------------------------------
CREATE TABLE warnings (
    id          bigserial PRIMARY KEY,
    user_id     bigint NOT NULL REFERENCES users(id),
    order_id    bigint REFERENCES orders(id),
    reason      text NOT NULL,
    created_by  bigint NOT NULL REFERENCES users(id),
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX warnings_user ON warnings (user_id);

CREATE TABLE bans (
    id          bigserial PRIMARY KEY,
    user_id     bigint NOT NULL REFERENCES users(id),
    starts_at   timestamptz NOT NULL DEFAULT now(),
    ends_at     timestamptz NOT NULL,
    reason      text,
    created_by  bigint NOT NULL REFERENCES users(id),
    lifted_at   timestamptz,
    lifted_by   bigint REFERENCES users(id),
    CHECK (ends_at > starts_at)
);
CREATE INDEX bans_user ON bans (user_id, starts_at DESC);

CREATE TABLE alerts (
    id          bigserial PRIMARY KEY,
    type        text NOT NULL CHECK (type IN ('forced_door', 'door_left_open', 'interlock_fault', 'tamper',
                                              'face_failures', 'bad_codes', 'no_weight', 'liveness_unavailable',
                                              'after_hours_motion')),
    door        text CHECK (door IN ('c1_out', 'c1_in', 'c2_out', 'c2_in')),
    detail      text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    acked_by    bigint REFERENCES users(id),
    acked_at    timestamptz
);
CREATE INDEX alerts_open ON alerts (created_at DESC) WHERE acked_at IS NULL;
CREATE INDEX alerts_type_day ON alerts (type, created_at);

-- ---------------------------------------------------------------------------
-- Notifications (shown on the web, optionally also sent to Discord)
-- ---------------------------------------------------------------------------
CREATE TABLE notifications (
    id                bigserial PRIMARY KEY,
    user_id           bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    type              text NOT NULL CHECK (type IN ('parcel_stored', 'late_reminder', 'overdue_notice',
                                                    'warning', 'ban_started', 'ban_lifted', 'collected',
                                                    'takeout', 'alert', 'invite_used')),
    title             text NOT NULL,
    body              text,
    link              text,
    order_id          bigint REFERENCES orders(id),
    read_at           timestamptz,
    discord_sent_at   timestamptz,
    discord_error     text,
    created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX notifications_user ON notifications (user_id, created_at DESC);
CREATE INDEX notifications_unread ON notifications (user_id) WHERE read_at IS NULL;

-- ---------------------------------------------------------------------------
-- Device health (written by the bridge from retained status topics and heartbeats)
-- ---------------------------------------------------------------------------
CREATE TABLE device_status (
    device     text PRIMARY KEY CHECK (device IN ('bridge', 'node', 'gateway', 'camera', 'liveness_service')),
    online     boolean NOT NULL DEFAULT false,
    last_seen  timestamptz,
    detail     jsonb NOT NULL DEFAULT '{}'
);
INSERT INTO device_status (device) VALUES ('bridge'), ('node'), ('gateway'), ('camera'), ('liveness_service');

-- ---------------------------------------------------------------------------
-- Event log and time series (hypertables)
-- ---------------------------------------------------------------------------
-- Audit log: references order IDs and the acting admin, never names.
CREATE TABLE events (
    id           bigserial,
    ts           timestamptz NOT NULL DEFAULT now(),
    type         text NOT NULL,
    order_id     bigint,
    compartment  smallint,
    actor_id     bigint,                                      -- admin or system user id, if any
    detail       jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (id, ts)
);
CREATE INDEX events_order ON events (order_id, ts DESC);
SELECT create_hypertable('events', 'ts', chunk_time_interval => interval '7 days'); -- [timescale]

CREATE TABLE telemetry_weight (
    ts           timestamptz NOT NULL,
    compartment  smallint NOT NULL CHECK (compartment IN (1, 2)),
    grams        real NOT NULL
);
CREATE INDEX telemetry_weight_idx ON telemetry_weight (compartment, ts DESC);
SELECT create_hypertable('telemetry_weight', 'ts', chunk_time_interval => interval '1 day'); -- [timescale]

-- Door states are stored on change plus once a minute as a heartbeat.
CREATE TABLE telemetry_doors (
    ts      timestamptz NOT NULL,
    door    text NOT NULL CHECK (door IN ('c1_out', 'c1_in', 'c2_out', 'c2_in')),
    closed  boolean NOT NULL,
    locked  boolean
);
CREATE INDEX telemetry_doors_idx ON telemetry_doors (door, ts DESC);
SELECT create_hypertable('telemetry_doors', 'ts', chunk_time_interval => interval '7 days'); -- [timescale]

-- Presence, light and tilt. Each insert fills only the columns it knows.
CREATE TABLE telemetry_env (
    ts        timestamptz NOT NULL,
    lux       real,
    present   boolean,
    tilt_deg  real,
    shake     boolean
);
CREATE INDEX telemetry_env_idx ON telemetry_env (ts DESC);
SELECT create_hypertable('telemetry_env', 'ts', chunk_time_interval => interval '1 day'); -- [timescale]

-- One row per face attempt. No images, no user names.
CREATE TABLE face_attempts (
    ts               timestamptz NOT NULL,
    attempt_id       uuid NOT NULL,
    attempt_no       smallint NOT NULL,
    compared         integer NOT NULL,
    score            real,
    match            boolean NOT NULL,
    liveness_result  text NOT NULL CHECK (liveness_result IN ('pass', 'fail', 'unavailable', 'skipped')),
    liveness_score   real,
    latency_ms       integer,                                 -- whole attempt on the Pi (detect + embed + match + liveness)
    fps              real,                                    -- face pipeline frames/s, null when unknown
    order_id         bigint                                   -- set when the attempt unlocked a parcel
);
CREATE INDEX face_attempts_idx ON face_attempts (ts DESC);
SELECT create_hypertable('face_attempts', 'ts', chunk_time_interval => interval '7 days'); -- [timescale]

-- [timescale-begin]
-- Retention: keep raw telemetry 30 days, face attempts and events 1 year (demo-sized, tune later).
SELECT add_retention_policy('telemetry_weight', interval '30 days');
SELECT add_retention_policy('telemetry_doors',  interval '30 days');
SELECT add_retention_policy('telemetry_env',    interval '30 days');
SELECT add_retention_policy('face_attempts',    interval '365 days');
SELECT add_retention_policy('events',           interval '365 days');

-- Cheap history for the dashboard: average weight per compartment per minute.
CREATE MATERIALIZED VIEW weight_1min
WITH (timescaledb.continuous) AS
SELECT time_bucket('1 minute', ts) AS bucket,
       compartment,
       avg(grams) AS avg_g,
       max(grams) AS max_g
FROM telemetry_weight
GROUP BY bucket, compartment
WITH NO DATA;
SELECT add_continuous_aggregate_policy('weight_1min',
    start_offset => interval '1 hour', end_offset => interval '1 minute',
    schedule_interval => interval '1 minute');
-- [timescale-end]

-- ---------------------------------------------------------------------------
-- Views for the dashboard and the admin pages (no names, only IDs)
-- ---------------------------------------------------------------------------
CREATE VIEW v_parcels_per_day AS
SELECT date_trunc('day', stored_at) AS day, count(*) AS parcels
FROM orders WHERE stored_at IS NOT NULL
GROUP BY 1;

CREATE VIEW v_pickup_wait AS
SELECT id AS order_id, collected_at AS ts, collected_method AS method,
       extract(epoch FROM (collected_at - stored_at)) / 60.0 AS wait_minutes
FROM orders WHERE status = 'collected' AND stored_at IS NOT NULL;

CREATE VIEW v_pickup_method AS
SELECT date_trunc('day', collected_at) AS day, collected_method AS method, count(*) AS pickups
FROM orders WHERE collected_at IS NOT NULL
GROUP BY 1, 2;

-- Successful = match with passing liveness; anything else is unsuccessful.
CREATE VIEW v_face_attempts_per_day AS
SELECT date_trunc('day', ts) AS day,
       count(*) FILTER (WHERE match AND liveness_result = 'pass')     AS successful,
       count(*) FILTER (WHERE NOT (match AND liveness_result = 'pass')) AS unsuccessful
FROM face_attempts GROUP BY 1;

CREATE VIEW v_alerts_by_type AS
SELECT date_trunc('day', created_at) AS day, type, count(*) AS alerts
FROM alerts GROUP BY 1, 2;

-- Latest state of the locker for the real-time panels.
CREATE VIEW v_locker_now AS
SELECT c.id AS compartment, c.state, c.order_id, c.updated_at,
       (SELECT grams FROM telemetry_weight w WHERE w.compartment = c.id ORDER BY ts DESC LIMIT 1) AS grams
FROM compartments c;

-- Admin user table: counts are derived, not stored.
CREATE VIEW v_admin_users AS
SELECT u.id, u.first_name, u.last_name, u.display_name, u.role, u.status, u.banned_until, u.face_enrolled,
       count(*) FILTER (WHERE o.status = 'stored')                     AS waiting_parcels,
       count(*) FILTER (WHERE o.late_at IS NOT NULL)                   AS late_count,
       count(*) FILTER (WHERE o.overdue_at IS NOT NULL)                AS overdue_count,
       (SELECT count(*) FROM warnings w WHERE w.user_id = u.id)        AS warning_count
FROM users u
LEFT JOIN orders o ON o.user_id = u.id
WHERE u.deleted_at IS NULL
GROUP BY u.id;

-- ---------------------------------------------------------------------------
-- Account deletion: blocked while a parcel is waiting, then anonymised.
-- The gateway must also be told to delete the face embeddings (done by the API/bridge).
-- ---------------------------------------------------------------------------
CREATE FUNCTION anonymize_user(p_user_id bigint) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM orders WHERE user_id = p_user_id AND status = 'stored') THEN
        RAISE EXCEPTION 'parcel_waiting' USING ERRCODE = 'P0001';
    END IF;
    UPDATE orders SET status = 'cancelled', cancelled_at = now() WHERE user_id = p_user_id AND status = 'created';
    DELETE FROM notifications WHERE user_id = p_user_id;
    UPDATE users
       SET discord_id = NULL, display_name = NULL, first_name = NULL, last_name = NULL, avatar_url = NULL,
           face_enrolled = false, consent_at = NULL, discord_notifications = false,
           deleted_at = now()
     WHERE id = p_user_id;
END;
$$;

-- ---------------------------------------------------------------------------
-- Dashboard access: Grafana only reads views and time series, never users or names.
-- Set the password at deploy time: ALTER ROLE grafana_ro LOGIN PASSWORD '...';
-- ---------------------------------------------------------------------------
CREATE ROLE grafana_ro NOLOGIN;
GRANT SELECT ON v_parcels_per_day, v_pickup_wait, v_pickup_method, v_face_attempts_per_day,
                v_alerts_by_type, v_locker_now,
                telemetry_weight, telemetry_doors, telemetry_env, face_attempts, alerts
    TO grafana_ro;
GRANT SELECT ON weight_1min TO grafana_ro; -- [timescale]

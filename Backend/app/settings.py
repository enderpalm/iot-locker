import os

e = os.environ.get

MOCK_MODE = e("MOCK_MODE") == "1"
# With MOCK_MODE: 1 = also insert demo users/orders and allow the no-Discord dev login (local dev, smoke test).
# 0 = fake locker only: real accounts through Discord, and the mock tools need a superadmin.
MOCK_SEED = e("MOCK_SEED") == "1"
DATABASE_URL = e("DATABASE_URL", "postgresql://vault:vault@localhost:5432/vault")
JWT_SECRET = e("JWT_SECRET", "dev-only-change-me")
JWT_HOURS = 8
# No trailing slash: CORS compares the origin exactly, and links are built as URL + "/path".
FRONTEND_URL = e("FRONTEND_URL", "http://localhost:5173").rstrip("/")  # CORS origin + OAuth redirect target
API_URL = e("API_URL", "http://localhost:8000").rstrip("/")

DISCORD_CLIENT_ID = e("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = e("DISCORD_CLIENT_SECRET", "")
DISCORD_BOT_TOKEN = e("DISCORD_BOT_TOKEN", "")
SUPERADMIN_DISCORD_ID = e("SUPERADMIN_DISCORD_ID", "")
DISCORD_LOG_CHANNEL_ID = e("DISCORD_LOG_CHANNEL_ID", "")      # status and activity log (IDs only, no names)
DISCORD_ALERT_CHANNEL_ID = e("DISCORD_ALERT_CHANNEL_ID", "")  # security alerts and devices going down
LOCKER_TZ = e("LOCKER_TZ", "Asia/Bangkok")   # any Postgres time zone name; used for the daily summary
SUMMARY_HOUR = int(e("SUMMARY_HOUR", "21"))   # local hour of the daily summary in the log channel

# The hosted liveness service's /health (Gateway branch, Liveness/). Empty = trust the Pi's report instead.
LIVENESS_HEALTH_URL = e("LIVENESS_HEALTH_URL", "https://iot.enderpalm.com/health")

MQTT_HOST = e("MQTT_HOST", "localhost")
MQTT_PORT = int(e("MQTT_PORT", "1883"))
MQTT_USER = e("MQTT_USER", "")
MQTT_PASSWORD = e("MQTT_PASSWORD", "")

# Tuning knobs (mqtt-topics.md §5). Tune these on the real hardware.
TTL_S = int(e("TTL_S", "60"))
PRESENT_G = float(e("PRESENT_G", "20"))   # parcel = this many grams above empty
STABLE_S = float(e("STABLE_S", "2"))
STABLE_TOL_G = float(e("STABLE_TOL_G", "5"))  # max spread for readings to count as stable
LOCKOUT_MIN = int(e("LOCKOUT_MIN", "15"))
MAX_BAD_CODES = 3
LATE_H = 12
OVERDUE_H = 24

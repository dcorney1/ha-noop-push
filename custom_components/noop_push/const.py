"""Constants for the NOOP Push integration."""

from __future__ import annotations

DOMAIN = "noop_push"
API_PATH = "/api/noop_push"

PROTOCOL_VERSION = "1.0"
MAX_DECODED_BYTES = 4 * 1024 * 1024
MAX_WIRE_BYTES = MAX_DECODED_BYTES + 64 * 1024
MAX_RECORDS = 5000

CONF_TOKEN = "token"
CONF_NOTIFY_SERVICE = "notify_service"
CONF_APP_PACKAGE = "app_package"
CONF_REGENERATE_TOKEN = "regenerate_token"
DEFAULT_APP_PACKAGE = "com.noop.whoop.staging"

# Streams this receiver advertises. NOOP sends nothing for streams that are not listed, so the
# high-volume raw sensor streams (heart rate, RR intervals, accelerometer, ...) never leave the phone.
ADVERTISED_STREAMS = ["battery", "dailyMetric", "sleepSession", "workout", "journal"]

# Broadcast that the forked NOOP app accepts (see docs/JOURNAL_INTENT.md in the fork).
JOURNAL_ACTION = "com.noop.action.JOURNAL_ENTRY"
JOURNAL_RECEIVER_CLASS = "com.noop.journal.JournalIntentReceiver"
JOURNAL_KEY_LABEL = b"noop-journal-intent/v1"
JOURNAL_NATIVE_SOURCE = "noop-journal"
JOURNAL_IMPORTED_SOURCE = "my-whoop"
MAX_NOTES_CHARS = 300
PENDING_TIMEOUT_MINUTES = 30

# NOOP's starter journal questions (verbatim; NOOP matches on this exact text).
STARTER_QUESTIONS = [
    "Did you drink any alcohol?",
    "Did you have caffeine late in the day?",
    "Did you view a screen in bed?",
    "Did you eat close to bedtime?",
    "Did you feel stressed?",
    "Did you use a sauna?",
    "Did you share your bed?",
    "Did you feel sick or ill?",
    "Did you take magnesium?",
    "Did you read before bed?",
]

# Rows older than this are dropped from local storage. NOOP only ever replaces the last 14 days,
# and the dated history lives in long-term statistics.
RETAIN_DAYS = 90
ACK_RETAIN_DAYS = 30

SIGNAL_DATA_UPDATED = f"{DOMAIN}_data_updated"
EVENT_DATA_RECEIVED = f"{DOMAIN}_data_received"
EVENT_JOURNAL_UNCONFIRMED = f"{DOMAIN}_journal_unconfirmed"

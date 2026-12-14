"""Constants for the presence-backfill integration."""

from datetime import timedelta

DOMAIN = "anwesenheit_nachtrag"

CONF_PERSONS = "persons"
CONF_PERSON = "person"
CONF_DEVICE_TRACKERS = "device_trackers"
CONF_EXTRA_MACS = "extra_macs"
CONF_MERGE_MINUTES = "merge_minutes"
CONF_ADD_ANOTHER = "add_another"
CONF_REMOVE_PERSON = "remove_person"

DEFAULT_HOST = "fritz.box"
DEFAULT_MERGE_MINUTES = 3

STORAGE_VERSION = 2
RETENTION = timedelta(days=60)
MIN_GAP = timedelta(seconds=60)
HEARTBEAT_INTERVAL = timedelta(minutes=3)
# A recorder restart shorter than this is a reboot, not an outage.
RUN_GAP = timedelta(minutes=3)
UPDATE_INTERVAL = timedelta(hours=1)

# A rejected login is not retried inside this window. The box locks the user
# out after a handful of failures, and Home Assistant would otherwise try again.
AUTH_BACKOFF = timedelta(minutes=15)
CONNECT_BACKOFF_SECONDS = (60, 300, 900, 1800, 3600)

SERVICE_REFRESH = "refresh"
STATUS_FILLED = "filled"
STATUS_PENDING = "pending"
STATUS_UNKNOWN = "unknown"

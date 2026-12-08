"""Constants for the Backup Assistant integration."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Final

from homeassistant.util.hass_dict import HassKey

DOMAIN: Final = "backup_assistant"
LOGGER = logging.getLogger(__package__)

# Destination types
CONF_DESTINATION_TYPE: Final = "destination_type"
DEST_AZURE_BLOB: Final = "azure_blob"
DEST_ONEDRIVE: Final = "onedrive"
DEST_SMB: Final = "smb"

# Microsoft Entra ID (app registration / service principal)
CONF_TENANT_ID: Final = "tenant_id"
CONF_CLIENT_ID: Final = "client_id"
CONF_CERTIFICATE: Final = "certificate_pem"
CONF_CERTIFICATE_PASSWORD: Final = "certificate_password"
CONF_CLIENT_SECRET: Final = "client_secret"

# Azure Blob Storage
CONF_ACCOUNT_NAME: Final = "account_name"
CONF_CONTAINER_NAME: Final = "container_name"
DEFAULT_CONTAINER_NAME: Final = "home-assistant-backups"

# Version of the metadata we store next to/with each backup
METADATA_VERSION: Final = "1"

# Name of the probe object written while validating a destination
PROBE_NAME: Final = ".backup_assistant_probe"

DATA_BACKUP_AGENT_LISTENERS: HassKey[list[Callable[[], None]]] = HassKey(
    f"{DOMAIN}.backup_agent_listeners"
)

# Monitor entry (alerts, reports, sensors). Destination entries have
# CONF_DESTINATION_TYPE; the single monitor entry has CONF_KIND == KIND_MONITOR.
CONF_KIND: Final = "kind"
KIND_MONITOR: Final = "monitor"

CONF_NOTIFY_ENTITY: Final = "notify_entity"
CONF_ALERT_ON_FAILURE: Final = "alert_on_failure"
CONF_ALERT_ON_SUCCESS: Final = "alert_on_success"
CONF_STALE_HOURS: Final = "stale_hours"
CONF_REPORT_FREQUENCY: Final = "report_frequency"
CONF_REPORT_TIME: Final = "report_time"
CONF_EMAIL_BACKUP_FREQUENCY: Final = "email_backup_frequency"
CONF_EMAIL_MAX_MB: Final = "email_max_mb"

FREQ_OFF: Final = "off"
FREQ_DAILY: Final = "daily"
FREQ_WEEKLY: Final = "weekly"  # Mondays
FREQUENCIES: Final = [FREQ_OFF, FREQ_DAILY, FREQ_WEEKLY]

DEFAULT_MONITOR_OPTIONS: Final = {
    CONF_ALERT_ON_FAILURE: True,
    CONF_ALERT_ON_SUCCESS: False,
    CONF_STALE_HOURS: 36,
    CONF_REPORT_FREQUENCY: FREQ_WEEKLY,
    CONF_REPORT_TIME: "08:00:00",
    CONF_EMAIL_BACKUP_FREQUENCY: FREQ_OFF,
    CONF_EMAIL_MAX_MB: 20,
}

STATUS_OK: Final = "ok"
STATUS_FAILED: Final = "failed"
STATUS_STALE: Final = "stale"
STATUS_UNREACHABLE: Final = "unreachable"
STATUSES: Final = [STATUS_OK, STATUS_FAILED, STATUS_STALE, STATUS_UNREACHABLE]

EVENT_BACKUP_FINISHED: Final = f"{DOMAIN}_backup_finished"
SERVICE_SEND_REPORT: Final = "send_report"
SERVICE_EMAIL_CONFIG_BACKUP: Final = "email_config_backup"
HISTORY_DAYS: Final = 365
EMAIL_BACKUP_MARKER: Final = "backup_assistant_job"
MEDIA_SUBDIR: Final = "backup_assistant"

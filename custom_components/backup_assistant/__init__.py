"""Backup Assistant for Home Assistant.

Two kinds of config entries:
* Destination entries (``destination_type`` in data): an off-box backup
  location exposed as a native backup agent (currently Azure Blob via Entra ID).
* One monitor entry (``kind: monitor``): per-location status sensors, run
  history, failure/success/stale alerts, scheduled reports and the
  config-only email backup, for *all* backup locations including native ones.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.components import frontend, panel_custom
from homeassistant.components.backup import AgentBackup
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import (
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .api.base import (
    BackupDestination,
    DestinationAuthError,
    DestinationError,
    DestinationNotFoundError,
    DestinationPermissionError,
)
from .api.certificate import certificate_expiry
from .api.entra import InvalidCertificateError
from .const import (
    CONF_ALERT_ON_FAILURE,
    CONF_CERTIFICATE,
    CONF_EMAIL_BACKUP_FREQUENCY,
    CONF_KIND,
    CONF_NOTIFY_ENTITY,
    CONF_REPORT_FREQUENCY,
    CONF_REPORT_TIME,
    DATA_BACKUP_AGENT_LISTENERS,
    DOMAIN,
    FREQ_DAILY,
    FREQ_WEEKLY,
    KIND_MONITOR,
    LOGGER,
    SERVICE_EMAIL_CONFIG_BACKUP,
    SERVICE_SEND_REPORT,
    STATUS_OK,
)
from .factory import async_create_destination
from .history import BackupHistory
from .messaging import (
    async_alert_run,
    async_email_config_backup,
    async_send,
    async_send_report,
)
from .monitor import BackupMonitorCoordinator
from .websocket_api import async_register_websocket_commands

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
MONITOR_PLATFORMS = [Platform.SENSOR]

PANEL_URL_PATH = "backup-assistant"
PANEL_STATIC_URL = f"/{DOMAIN}_static"
PANEL_MODULE = "backup-assistant-panel.js"
DATA_STATIC_REGISTERED = f"{DOMAIN}_static_registered"
CERTIFICATE_WARNING = timedelta(days=30)


@dataclass
class BackupAssistantData:
    """Runtime data for a destination config entry."""

    destination: BackupDestination
    cache: dict[str, AgentBackup] | None = None
    cache_time: float = field(default=0.0)


@dataclass
class MonitorData:
    """Runtime data for the monitor config entry."""

    coordinator: BackupMonitorCoordinator
    alerted_problems: set[str] = field(default_factory=set)


type BackupAssistantConfigEntry = ConfigEntry[BackupAssistantData]
type MonitorConfigEntry = ConfigEntry[MonitorData]


def _is_monitor(entry: ConfigEntry) -> bool:
    return entry.data.get(CONF_KIND) == KIND_MONITOR


def _get_monitor_entry(hass: HomeAssistant) -> MonitorConfigEntry:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if _is_monitor(entry):
            if entry.state is not ConfigEntryState.LOADED:
                break
            return entry
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="monitor_not_loaded"
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions and the panel's WebSocket commands."""
    async_register_websocket_commands(hass)

    async def _send_report(call: ServiceCall) -> None:
        entry = _get_monitor_entry(hass)
        await async_send_report(
            hass, entry, entry.runtime_data.coordinator, call.data["days"]
        )

    async def _email_config_backup(call: ServiceCall) -> None:
        entry = _get_monitor_entry(hass)
        await async_email_config_backup(hass, entry, entry.runtime_data.coordinator)

    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_REPORT,
        _send_report,
        schema=vol.Schema(
            {vol.Optional("days", default=7): vol.All(int, vol.Range(min=1, max=365))}
        ),
    )
    hass.services.async_register(
        DOMAIN, SERVICE_EMAIL_CONFIG_BACKUP, _email_config_backup
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a config entry."""
    if _is_monitor(entry):
        return await _async_setup_monitor(hass, entry)
    return await _async_setup_destination(hass, entry)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if _is_monitor(entry):
        frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
        return await hass.config_entries.async_unload_platforms(
            entry, MONITOR_PLATFORMS
        )
    await entry.runtime_data.destination.async_close()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clear issues that belong to a removed entry."""
    ir.async_delete_issue(hass, DOMAIN, _certificate_issue_id(entry))


# --- destinations -------------------------------------------------------------


def _certificate_issue_id(entry: ConfigEntry) -> str:
    return f"certificate_expiring_{entry.entry_id}"


@callback
def _async_check_certificate(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Raise a repair issue when the certificate is about to expire."""
    pem = entry.data.get(CONF_CERTIFICATE)
    expires = certificate_expiry(pem) if pem else None
    if expires is None or expires - dt_util.utcnow() > CERTIFICATE_WARNING:
        ir.async_delete_issue(hass, DOMAIN, _certificate_issue_id(entry))
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        _certificate_issue_id(entry),
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="certificate_expiring",
        translation_placeholders={
            "name": entry.title,
            "date": expires.date().isoformat(),
        },
    )


async def _async_setup_destination(
    hass: HomeAssistant, entry: BackupAssistantConfigEntry
) -> bool:
    # Before connecting, so the warning also shows once the certificate expired.
    _async_check_certificate(hass, entry)
    try:
        destination = await async_create_destination(hass, entry.data)
    except InvalidCertificateError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_certificate"
        ) from err

    try:
        await destination.async_check_connection()
    except DestinationAuthError as err:
        await destination.async_close()
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except (DestinationPermissionError, DestinationNotFoundError) as err:
        await destination.async_close()
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="destination_unavailable",
            translation_placeholders={"error": str(err)},
        ) from err
    except DestinationError as err:
        await destination.async_close()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err

    entry.runtime_data = BackupAssistantData(destination=destination)

    @callback
    def _async_notify_backup_listeners() -> None:
        for listener in hass.data.get(DATA_BACKUP_AGENT_LISTENERS, []):
            listener()

    entry.async_on_unload(entry.async_on_state_change(_async_notify_backup_listeners))

    @callback
    def _async_daily_certificate_check(now: datetime) -> None:
        _async_check_certificate(hass, entry)

    entry.async_on_unload(
        async_track_time_interval(
            hass, _async_daily_certificate_check, timedelta(days=1)
        )
    )
    return True


# --- monitor ------------------------------------------------------------------


async def _async_setup_monitor(hass: HomeAssistant, entry: MonitorConfigEntry) -> bool:
    history = BackupHistory(hass)
    await history.async_load()

    async def _on_run_finished(run) -> None:
        await async_alert_run(hass, entry, run, coordinator.data)

    coordinator = BackupMonitorCoordinator(hass, entry, history, _on_run_finished)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = MonitorData(coordinator=coordinator)
    entry.async_on_unload(coordinator.async_subscribe())
    entry.async_on_unload(
        coordinator.async_add_listener(lambda: _async_update_problems(hass, entry))
    )
    _async_update_problems(hass, entry)
    entry.async_on_unload(_async_schedule(hass, entry))
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, MONITOR_PLATFORMS)
    await _async_register_panel(hass)
    return True


async def _async_register_panel(hass: HomeAssistant) -> None:
    """Serve the panel JS and add the sidebar entry (admins only)."""
    if not hass.data.get(DATA_STATIC_REGISTERED):
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    PANEL_STATIC_URL, str(Path(__file__).parent / "www"), False
                )
            ]
        )
        hass.data[DATA_STATIC_REGISTERED] = True
    # A new URL whenever the file changes, so browsers don't run an old copy.
    module = Path(__file__).parent / "www" / PANEL_MODULE
    modified = (await hass.async_add_executor_job(module.stat)).st_mtime_ns
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name="backup-assistant-panel",
        sidebar_title="Backup Assistant",
        sidebar_icon="mdi:backup-restore",
        module_url=f"{PANEL_STATIC_URL}/{PANEL_MODULE}?v={modified}",
        require_admin=True,
        config={},
    )


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


@callback
def _async_update_problems(hass: HomeAssistant, entry: MonitorConfigEntry) -> None:
    """Raise/clear repair issues and alert once per new location problem."""
    data = entry.runtime_data
    if (status := data.coordinator.data) is None:
        return
    for agent in status.agents.values():
        issue_id = f"location_problem_{agent.agent_id}"
        key = f"{agent.agent_id}:{agent.status}"
        if agent.status == STATUS_OK:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            data.alerted_problems = {
                k
                for k in data.alerted_problems
                if not k.startswith(f"{agent.agent_id}:")
            }
            continue
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"location_{agent.status}",
            translation_placeholders={"name": agent.name},
        )
        if key in data.alerted_problems:
            continue
        data.alerted_problems.add(key)
        if entry.options.get(CONF_ALERT_ON_FAILURE, True) and entry.options.get(
            CONF_NOTIFY_ENTITY
        ):
            subject = f"Home Assistant backup location '{agent.name}' is {agent.status}"
            text = (
                f"{subject}.\nLast successful backup: {agent.last_success or 'never'}"
                f"\nBackups stored: {agent.backup_count}"
            )
            entry.async_create_background_task(
                hass,
                _async_safe_send(hass, entry, subject, text),
                f"{DOMAIN} location alert",
            )
    known = {f"location_problem_{a}" for a in status.agents}
    for issue_id, issue in list(ir.async_get(hass).issues.items()):
        domain, name = issue_id
        if (
            domain == DOMAIN
            and name.startswith("location_problem_")
            and name not in known
            and issue.active
        ):
            ir.async_delete_issue(hass, DOMAIN, name)


async def _async_safe_send(hass, entry, subject, text) -> None:
    try:
        await async_send(hass, entry, subject, text)
    except Exception:  # noqa: BLE001
        LOGGER.exception("Sending backup alert failed")


def _due(frequency: str, now: datetime) -> bool:
    return frequency == FREQ_DAILY or (frequency == FREQ_WEEKLY and now.weekday() == 0)


@callback
def _async_schedule(hass: HomeAssistant, entry: MonitorConfigEntry):
    """Run scheduled reports and email backups at the configured time."""
    hour, minute, second = (int(p) for p in entry.options[CONF_REPORT_TIME].split(":"))

    async def _run(now: datetime) -> None:
        coordinator = entry.runtime_data.coordinator
        report = entry.options.get(CONF_REPORT_FREQUENCY)
        if report and _due(report, now):
            days = 1 if report == FREQ_DAILY else 7
            await _guard(async_send_report(hass, entry, coordinator, days), "report")
        email = entry.options.get(CONF_EMAIL_BACKUP_FREQUENCY)
        if email and _due(email, now):
            await _guard(
                async_email_config_backup(hass, entry, coordinator), "email backup"
            )

    return async_track_time_change(hass, _run, hour=hour, minute=minute, second=second)


async def _guard(coro: Any, what: str) -> None:
    try:
        await coro
    except Exception:  # noqa: BLE001
        LOGGER.exception("Scheduled %s failed", what)

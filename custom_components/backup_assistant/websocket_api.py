"""WebSocket API used by the Backup Assistant panel.

Restore and delete go through the native backup manager, so they behave the
same way as the built-in backup UI. The panel adds cross-location views,
deleting from selected locations, and copying backups between locations.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.components.backup import BackupAgentError, BackupNotFound
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import CONF_KIND, DOMAIN, KIND_MONITOR
from .monitor import BackupMonitorCoordinator, get_manager
from .transfer import LOCAL_AGENT_IDS, Transfer, TransferQueue, missing_transfers

DATA_TRANSFERS: HassKey[TransferQueue] = HassKey(f"{DOMAIN}.transfers")


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register commands."""
    websocket_api.async_register_command(hass, ws_overview)
    websocket_api.async_register_command(hass, ws_delete)
    websocket_api.async_register_command(hass, ws_copy)
    websocket_api.async_register_command(hass, ws_sync)
    websocket_api.async_register_command(hass, ws_subscribe_transfers)
    websocket_api.async_register_command(hass, ws_clear_transfers)
    websocket_api.async_register_command(hass, ws_restore)


def _coordinator(hass: HomeAssistant) -> BackupMonitorCoordinator | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if (
            entry.data.get(CONF_KIND) == KIND_MONITOR
            and entry.state is ConfigEntryState.LOADED
        ):
            return entry.runtime_data.coordinator
    return None


def _transfers(hass: HomeAssistant) -> TransferQueue:
    if DATA_TRANSFERS not in hass.data:

        @callback
        def _refresh_sensors() -> None:
            if coordinator := _coordinator(hass):
                hass.async_create_task(coordinator.async_request_refresh())

        hass.data[DATA_TRANSFERS] = TransferQueue(hass, _refresh_sensors)
    return hass.data[DATA_TRANSFERS]


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/overview"})
@websocket_api.async_response
async def ws_overview(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Return locations, backups (with where each is stored) and run history."""
    if (coordinator := _coordinator(hass)) is None:
        connection.send_error(msg["id"], "not_loaded", "Monitoring is not set up")
        return
    await coordinator.async_refresh()
    status = coordinator.data
    connection.send_result(
        msg["id"],
        {
            "locations": [
                {
                    **asdict(agent),
                    "is_local": agent.agent_id in LOCAL_AGENT_IDS,
                    "newest_backup": _iso(agent.newest_backup),
                    "oldest_backup": _iso(agent.oldest_backup),
                    "last_success": _iso(agent.last_success),
                    "last_failure": _iso(agent.last_failure),
                }
                for agent in status.agents.values()
            ],
            "backups": [
                {
                    "backup_id": b.backup_id,
                    "name": b.name,
                    "date": b.date,
                    "automatic": b.with_automatic_settings,
                    "database_included": b.database_included,
                    "homeassistant_version": b.homeassistant_version,
                    "addons": [a.slug for a in b.addons],
                    "folders": [str(f) for f in b.folders],
                    "agents": {
                        agent_id: {"size": info.size, "protected": info.protected}
                        for agent_id, info in b.agents.items()
                    },
                    "failed_agent_ids": b.failed_agent_ids,
                }
                for b in sorted(
                    status.backups.values(), key=lambda b: b.date, reverse=True
                )
            ],
            "runs": [asdict(run) for run in reversed(coordinator.history.runs[-100:])],
            "summary": {
                "runs_7d": status.runs_7d,
                "failures_7d": status.failures_7d,
            },
        },
    )


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/delete",
        vol.Required("backup_id"): str,
        vol.Required("agent_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_delete(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Delete a backup from selected locations only."""
    errors = await get_manager(hass).async_delete_backup(
        msg["backup_id"], agent_ids=msg["agent_ids"]
    )
    if coordinator := _coordinator(hass):
        await coordinator.async_request_refresh()
    connection.send_result(
        msg["id"], {"agent_errors": {a: str(e) for a, e in errors.items()}}
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/copy",
        vol.Required("backup_id"): str,
        vol.Required("source_agent_id"): str,
        vol.Required("target_agent_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_copy(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Queue a copy of one backup to other locations."""
    manager = get_manager(hass)
    agents = manager.backup_agents
    source_id = msg["source_agent_id"]
    unknown = [a for a in [source_id, *msg["target_agent_ids"]] if a not in agents]
    if unknown:
        connection.send_error(
            msg["id"], "unknown_agent", f"Unknown location(s): {', '.join(unknown)}"
        )
        return
    try:
        backup = await agents[source_id].async_get_backup(msg["backup_id"])
    except BackupNotFound:
        connection.send_error(msg["id"], "backup_not_found", "Backup not found")
        return
    except BackupAgentError as err:
        connection.send_error(msg["id"], "source_error", str(err))
        return
    queued = _transfers(hass).async_add(
        [
            Transfer(backup.backup_id, backup.name, source_id, target_id, backup.size)
            for target_id in msg["target_agent_ids"]
            if target_id != source_id
        ]
    )
    connection.send_result(msg["id"], {"queued": queued})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/sync",
        vol.Required("target_agent_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_sync(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Queue every local backup that the chosen locations don't have."""
    manager = get_manager(hass)
    agents = manager.backup_agents
    source_id = next((a for a in LOCAL_AGENT_IDS if a in agents), None)
    if source_id is None:
        connection.send_error(msg["id"], "no_local_agent", "No local storage found")
        return
    targets = [a for a in msg["target_agent_ids"] if a != source_id]
    if unknown := [a for a in targets if a not in agents]:
        connection.send_error(
            msg["id"], "unknown_agent", f"Unknown location(s): {', '.join(unknown)}"
        )
        return
    try:
        local = await agents[source_id].async_list_backups()
    except BackupAgentError as err:
        connection.send_error(msg["id"], "source_error", str(err))
        return
    backups, agent_errors = await manager.async_get_backups()
    # Without a listing we can't tell what an unreachable location is missing.
    unreachable = [a for a in targets if a in agent_errors]
    queued = _transfers(hass).async_add(
        missing_transfers(
            local,
            source_id,
            {backup_id: set(b.agents) for backup_id, b in backups.items()},
            [a for a in targets if a not in agent_errors],
        )
    )
    connection.send_result(msg["id"], {"queued": queued, "unreachable": unreachable})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/subscribe_transfers"}
)
@callback
def ws_subscribe_transfers(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Push the copy queue now and on every change."""
    queue = _transfers(hass)

    @callback
    def _push() -> None:
        connection.send_message(
            websocket_api.event_message(msg["id"], queue.snapshot())
        )

    connection.subscriptions[msg["id"]] = queue.async_subscribe(_push)
    connection.send_result(msg["id"])
    _push()


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/clear_transfers"})
@callback
def ws_clear_transfers(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Dismiss finished copies."""
    _transfers(hass).async_clear_finished()
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/restore",
        vol.Required("backup_id"): str,
        vol.Required("agent_id"): str,
        vol.Optional("password"): str,
        vol.Optional("restore_database", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_restore(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Restore everything in a backup from the chosen location.

    Uses the stored backup encryption key unless a password is given.
    """
    manager = get_manager(hass)
    backup, _ = await manager.async_get_backup(msg["backup_id"])
    if backup is None or msg["agent_id"] not in backup.agents:
        connection.send_error(msg["id"], "backup_not_found", "Backup not found")
        return
    password = msg.get("password") or manager.config.data.create_backup.password
    try:
        await manager.async_restore_backup(
            msg["backup_id"],
            agent_id=msg["agent_id"],
            password=password,
            restore_addons=[a.slug for a in backup.addons] or None,
            restore_database=msg["restore_database"] and backup.database_included,
            restore_folders=list(backup.folders) or None,
            restore_homeassistant=backup.homeassistant_included,
        )
    except Exception as err:  # noqa: BLE001 - surface the reason to the panel
        connection.send_error(msg["id"], "restore_failed", str(err))
        return
    connection.send_result(msg["id"])

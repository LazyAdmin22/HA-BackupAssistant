"""Backup platform: exposes every Backup Assistant destination as a backup agent.

Because each destination is a native ``BackupAgent``, Home Assistant's own
backup UI lists, restores and deletes its backups, and the backup manager
applies the global or per-location retention settings to it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Coroutine
from functools import wraps
from time import monotonic
from typing import Any, Concatenate

from homeassistant.components.backup import (
    AgentBackup,
    BackupAgent,
    BackupAgentError,
    BackupNotFound,
    OnProgressCallback,
)
from homeassistant.core import HomeAssistant, callback

from . import BackupAssistantConfigEntry
from .api.base import (
    BackupDestination,
    BackupFileNotFoundError,
    DestinationAuthError,
    DestinationError,
)
from .const import (
    CONF_DESTINATION_TYPE,
    DATA_BACKUP_AGENT_LISTENERS,
    DOMAIN,
    LOGGER,
)

CACHE_TTL = 300  # seconds


async def async_get_backup_agents(hass: HomeAssistant) -> list[BackupAgent]:
    """Return one backup agent per loaded destination."""
    entries: list[BackupAssistantConfigEntry] = (
        hass.config_entries.async_loaded_entries(DOMAIN)
    )
    return [
        BackupAssistantAgent(hass, entry)
        for entry in entries
        if CONF_DESTINATION_TYPE in entry.data
    ]


@callback
def async_register_backup_agents_listener(
    hass: HomeAssistant,
    *,
    listener: Callable[[], None],
    **kwargs: Any,
) -> Callable[[], None]:
    """Register a listener called when agents are added or removed."""
    hass.data.setdefault(DATA_BACKUP_AGENT_LISTENERS, []).append(listener)

    @callback
    def remove_listener() -> None:
        hass.data[DATA_BACKUP_AGENT_LISTENERS].remove(listener)
        if not hass.data[DATA_BACKUP_AGENT_LISTENERS]:
            del hass.data[DATA_BACKUP_AGENT_LISTENERS]

    return remove_listener


def handle_backup_errors[R, **P](
    func: Callable[Concatenate[BackupAssistantAgent, P], Coroutine[Any, Any, R]],
) -> Callable[Concatenate[BackupAssistantAgent, P], Coroutine[Any, Any, R]]:
    """Map destination errors to backup agent errors."""

    @wraps(func)
    async def wrapper(
        self: BackupAssistantAgent, *args: P.args, **kwargs: P.kwargs
    ) -> R:
        try:
            return await func(self, *args, **kwargs)
        except BackupFileNotFoundError as err:
            raise BackupNotFound(f"Backup {err} not found") from err
        except DestinationAuthError as err:
            LOGGER.error("Authentication failed for %s: %s", self.name, err)
            self._entry.async_start_reauth(self._hass)
            raise BackupAgentError(f"Authentication failed: {err}") from err
        except DestinationError as err:
            LOGGER.error("Backup operation on %s failed: %s", self.name, err)
            raise BackupAgentError(f"Backup operation failed: {err}") from err

    return wrapper


class BackupAssistantAgent(BackupAgent):
    """Backup agent that delegates to a destination client."""

    domain = DOMAIN

    def __init__(self, hass: HomeAssistant, entry: BackupAssistantConfigEntry) -> None:
        """Initialise the agent."""
        super().__init__()
        self._hass = hass
        self._entry = entry
        self.name = entry.title
        self.unique_id = entry.entry_id

    @property
    def _destination(self) -> BackupDestination:
        return self._entry.runtime_data.destination

    async def _async_cached_backups(self) -> dict[str, AgentBackup]:
        runtime = self._entry.runtime_data
        if runtime.cache is None or monotonic() - runtime.cache_time > CACHE_TTL:
            backups = await self._destination.async_list_backups()
            runtime.cache = {backup.backup_id: backup for backup in backups}
            runtime.cache_time = monotonic()
        return runtime.cache

    def _invalidate_cache(self) -> None:
        self._entry.runtime_data.cache = None

    @handle_backup_errors
    async def async_download_backup(
        self, backup_id: str, **kwargs: Any
    ) -> AsyncIterator[bytes]:
        """Download a backup."""
        return await self._destination.async_download_backup(backup_id)

    @handle_backup_errors
    async def async_upload_backup(
        self,
        *,
        open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
        backup: AgentBackup,
        on_progress: OnProgressCallback,
        **kwargs: Any,
    ) -> None:
        """Upload a backup."""
        try:
            await self._destination.async_upload_backup(
                open_stream=open_stream,
                backup=backup,
                on_progress=lambda uploaded: on_progress(bytes_uploaded=uploaded),
            )
        finally:
            self._invalidate_cache()

    @handle_backup_errors
    async def async_delete_backup(self, backup_id: str, **kwargs: Any) -> None:
        """Delete a backup."""
        try:
            await self._destination.async_delete_backup(backup_id)
        finally:
            self._invalidate_cache()

    @handle_backup_errors
    async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
        """List backups."""
        return list((await self._async_cached_backups()).values())

    @handle_backup_errors
    async def async_get_backup(self, backup_id: str, **kwargs: Any) -> AgentBackup:
        """Return a single backup."""
        backups = await self._async_cached_backups()
        if backup_id not in backups:
            raise BackupNotFound(f"Backup {backup_id} not found")
        return backups[backup_id]

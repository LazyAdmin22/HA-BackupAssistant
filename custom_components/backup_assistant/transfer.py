"""Background queue that copies backups between locations and tracks progress.

Copies run one at a time, so they don't compete for upload bandwidth, and they
continue when the panel is closed. The queue is not kept across a restart.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic
from typing import Any

from homeassistant.components.backup import AgentBackup, BackupAgent, BackupNotFound
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN, LOGGER
from .monitor import get_manager

# Built-in local storage on HA OS / Supervised, and on Container / Core.
LOCAL_AGENT_IDS = ("hassio.local", "backup.local")

PENDING = "pending"
COPYING = "copying"
DONE = "done"
SKIPPED = "skipped"  # the target already had it
FAILED = "failed"
ACTIVE_STATES = (PENDING, COPYING)

CHUNK_SIZE = 2**20
PROGRESS_INTERVAL = 0.5  # seconds between progress pushes


@dataclass(slots=True)
class Transfer:
    """One backup going to one location."""

    backup_id: str
    name: str
    source_agent_id: str
    target_agent_id: str
    size: int
    transferred: int = 0
    state: str = PENDING
    error: str | None = None


class TransferQueue:
    """Copies queued transfers in order."""

    def __init__(self, hass: HomeAssistant, on_idle: Callable[[], None]) -> None:
        """Initialise. ``on_idle`` runs when the queue has been worked off."""
        self._hass = hass
        self._on_idle = on_idle
        self._transfers: list[Transfer] = []
        self._listeners: list[Callable[[], None]] = []
        self._worker: asyncio.Task[None] | None = None
        self._last_push = 0.0

    def snapshot(self) -> dict[str, Any]:
        """Return the queue for the panel."""
        return {"transfers": [asdict(transfer) for transfer in self._transfers]}

    @callback
    def async_subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener`` whenever the queue changes."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _async_changed(self) -> None:
        self._last_push = monotonic()
        for listener in list(self._listeners):
            listener()

    @callback
    def async_add(self, transfers: list[Transfer]) -> int:
        """Queue transfers that aren't already waiting. Returns how many."""
        # A new batch replaces the finished results of the previous one.
        if not any(t.state in ACTIVE_STATES for t in self._transfers):
            self._transfers = []
        queued = {
            (t.backup_id, t.target_agent_id)
            for t in self._transfers
            if t.state in ACTIVE_STATES
        }
        added = 0
        for transfer in transfers:
            key = (transfer.backup_id, transfer.target_agent_id)
            if key in queued:
                continue
            queued.add(key)
            self._transfers.append(transfer)
            added += 1
        if added and (self._worker is None or self._worker.done()):
            self._worker = self._hass.async_create_background_task(
                self._async_work(), f"{DOMAIN} copy backups", eager_start=False
            )
        self._async_changed()
        return added

    @callback
    def async_clear_finished(self) -> None:
        """Forget finished transfers."""
        self._transfers = [t for t in self._transfers if t.state in ACTIVE_STATES]
        self._async_changed()

    async def _async_work(self) -> None:
        while transfer := next(
            (t for t in self._transfers if t.state == PENDING), None
        ):
            transfer.state = COPYING
            self._async_changed()
            try:
                transfer.state = await self._async_copy(transfer)
                transfer.transferred = transfer.size
            except asyncio.CancelledError:
                transfer.state, transfer.error = FAILED, "Cancelled"
                raise
            except Exception as err:  # noqa: BLE001 - report per transfer
                LOGGER.warning(
                    "Copying %s to %s failed: %s",
                    transfer.name,
                    transfer.target_agent_id,
                    err,
                )
                transfer.state, transfer.error = FAILED, str(err) or type(err).__name__
            self._async_changed()
        self._on_idle()

    async def _async_copy(self, transfer: Transfer) -> str:
        """Copy one backup byte for byte, so encryption is kept."""
        manager = get_manager(self._hass)
        source = manager.backup_agents[transfer.source_agent_id]
        target = manager.backup_agents[transfer.target_agent_id]
        with suppress(BackupNotFound):
            if await target.async_get_backup(transfer.backup_id):
                return SKIPPED
        backup = await source.async_get_backup(transfer.backup_id)
        reported = False

        async def open_stream() -> AsyncIterator[bytes]:
            stream = await self._async_open(source, transfer)

            async def counted() -> AsyncIterator[bytes]:
                read = 0
                async for chunk in stream:
                    read += len(chunk)
                    # Fallback for locations that don't report upload progress.
                    if not reported:
                        self._async_progress(transfer, read)
                    yield chunk

            return counted()

        @callback
        def on_progress(*, bytes_uploaded: int, **kwargs: Any) -> None:
            nonlocal reported
            reported = True
            self._async_progress(transfer, bytes_uploaded)

        if transfer.target_agent_id in manager.local_backup_agents:
            # The local agent only records a file that is already in place.
            path = manager.local_backup_agents[
                transfer.target_agent_id
            ].get_new_backup_path(backup)
            await self._async_write(path, await open_stream())
        await target.async_upload_backup(
            open_stream=open_stream, backup=backup, on_progress=on_progress
        )
        return DONE

    @callback
    def _async_progress(self, transfer: Transfer, transferred: int) -> None:
        transfer.transferred = min(transferred, transfer.size)
        if monotonic() - self._last_push >= PROGRESS_INTERVAL:
            self._async_changed()

    async def _async_open(
        self, source: BackupAgent, transfer: Transfer
    ) -> AsyncIterator[bytes]:
        manager = get_manager(self._hass)
        if transfer.source_agent_id not in manager.local_backup_agents:
            return await source.async_download_backup(transfer.backup_id)
        # The local agent has no download; read its file.
        path = manager.local_backup_agents[transfer.source_agent_id].get_backup_path(
            transfer.backup_id
        )
        return self._async_read(path)

    async def _async_read(self, path: Path) -> AsyncIterator[bytes]:
        file = await self._hass.async_add_executor_job(path.open, "rb")
        try:
            while chunk := await self._hass.async_add_executor_job(
                file.read, CHUNK_SIZE
            ):
                yield chunk
        finally:
            await self._hass.async_add_executor_job(file.close)

    async def _async_write(self, path: Path, stream: AsyncIterator[bytes]) -> None:
        run = self._hass.async_add_executor_job
        partial = path.with_name(f"{path.name}.part")
        await run(lambda: path.parent.mkdir(exist_ok=True))
        try:
            file = await run(partial.open, "wb")
            try:
                async for chunk in stream:
                    await run(file.write, chunk)
            finally:
                await run(file.close)
            await run(partial.replace, path)
        finally:
            await run(lambda: partial.unlink(missing_ok=True))


def missing_transfers(
    backups: list[AgentBackup],
    source_agent_id: str,
    present: dict[str, set[str]],
    target_agent_ids: list[str],
) -> list[Transfer]:
    """Return the copies needed so every target has every backup, newest first.

    ``present`` maps a backup ID to the locations that already store it.
    """
    return [
        Transfer(backup.backup_id, backup.name, source_agent_id, target_id, backup.size)
        for backup in sorted(backups, key=lambda b: b.date, reverse=True)
        for target_id in target_agent_ids
        if target_id not in present.get(backup.backup_id, set())
    ]

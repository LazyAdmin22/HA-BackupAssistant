"""Watches the native backup manager and tracks per-location status.

Works with *every* backup location (agent) Home Assistant knows about: the
built-in local storage, network storage (SMB/NFS), OneDrive for Business,
Azure Storage, our own Azure Blob destinations, and so on.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from homeassistant.components.backup import (
    CreateBackupEvent,
    CreateBackupState,
    ManagerBackup,
)
from homeassistant.components.backup.const import DATA_MANAGER
from homeassistant.components.backup.manager import BackupManager
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_STALE_HOURS,
    DOMAIN,
    EMAIL_BACKUP_MARKER,
    EVENT_BACKUP_FINISHED,
    LOGGER,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_STALE,
    STATUS_UNREACHABLE,
)
from .history import BackupHistory, BackupRun

UPDATE_INTERVAL = timedelta(minutes=15)


@dataclass(slots=True)
class AgentStatus:
    """Status of one backup location."""

    agent_id: str
    name: str
    domain: str
    reachable: bool
    backup_count: int = 0
    total_size: int = 0
    newest_backup: datetime | None = None
    oldest_backup: datetime | None = None
    last_success: datetime | None = None
    last_failure: datetime | None = None
    status: str = STATUS_OK


@dataclass(slots=True)
class BackupStatus:
    """Snapshot of all backup locations."""

    agents: dict[str, AgentStatus] = field(default_factory=dict)
    backups: dict[str, ManagerBackup] = field(default_factory=dict)
    failures_7d: int = 0
    runs_7d: int = 0
    last_run: BackupRun | None = None


def get_manager(hass: HomeAssistant) -> BackupManager:
    """Return the native backup manager."""
    return hass.data[DATA_MANAGER]


def _parse(date: str) -> datetime | None:
    return dt_util.parse_datetime(date)


def compute_status(
    manager: BackupManager,
    backups: dict[str, ManagerBackup],
    agent_errors: dict[str, Exception],
    history: BackupHistory,
    stale_hours: int,
    now: datetime,
) -> BackupStatus:
    """Build the status snapshot from manager data and run history."""
    status = BackupStatus(backups=backups)
    for agent_id, agent in manager.backup_agents.items():
        dates: list[datetime] = []
        agent_status = AgentStatus(
            agent_id=agent_id,
            name=agent.name,
            domain=agent.domain,
            reachable=agent_id not in agent_errors,
        )
        for backup in backups.values():
            if (info := backup.agents.get(agent_id)) is None:
                continue
            agent_status.backup_count += 1
            agent_status.total_size += info.size
            if date := _parse(backup.date):
                dates.append(date)
        agent_status.newest_backup = max(dates, default=None)
        agent_status.oldest_backup = min(dates, default=None)
        agent_status.last_success = (
            history.last_success(agent_id) or agent_status.newest_backup
        )
        agent_status.last_failure = history.last_failure(agent_id)

        last_ok, last_fail = agent_status.last_success, agent_status.last_failure
        if not agent_status.reachable:
            agent_status.status = STATUS_UNREACHABLE
        elif last_fail and (last_ok is None or last_fail > last_ok):
            agent_status.status = STATUS_FAILED
        elif stale_hours and (
            last_ok is None or now - last_ok > timedelta(hours=stale_hours)
        ):
            agent_status.status = STATUS_STALE
        status.agents[agent_id] = agent_status

    recent = history.since(now - timedelta(days=7))
    status.runs_7d = len(recent)
    status.failures_7d = sum(1 for run in recent if run.state != "completed")
    status.last_run = history.runs[-1] if history.runs else None
    return status


class BackupMonitorCoordinator(DataUpdateCoordinator[BackupStatus]):
    """Polls backup locations and listens to backup manager events."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        history: BackupHistory,
        on_run_finished: Callable[[BackupRun], Awaitable[None]],
    ) -> None:
        """Initialise."""
        super().__init__(
            hass,
            LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self.history = history
        self._on_run_finished = on_run_finished
        self._run_started: datetime | None = None
        self.internal_job_marker: str | None = None

    async def _async_update_data(self) -> BackupStatus:
        manager = get_manager(self.hass)
        backups, agent_errors = await manager.async_get_backups()
        return compute_status(
            manager,
            backups,
            agent_errors,
            self.history,
            int(self.config_entry.options.get(CONF_STALE_HOURS, 0)),
            dt_util.utcnow(),
        )

    @callback
    def async_subscribe(self) -> Callable[[], None]:
        """Start listening to backup manager events."""
        return get_manager(self.hass).async_subscribe_events(self._async_on_event)

    @callback
    def _async_on_event(self, event: object) -> None:
        if not isinstance(event, CreateBackupEvent):
            return
        if event.state is CreateBackupState.IN_PROGRESS:
            if self._run_started is None:
                self._run_started = dt_util.utcnow()
            return
        started = self._run_started or dt_util.utcnow()
        self._run_started = None
        self.config_entry.async_create_background_task(
            self.hass,
            self._async_finish_run(started, event),
            f"{DOMAIN} record backup run",
        )

    async def _async_finish_run(
        self, started: datetime, event: CreateBackupEvent
    ) -> None:
        """Record the finished run, notify and refresh."""
        manager = get_manager(self.hass)
        backups, _ = await manager.async_get_backups()
        # The backup created by this run is the newest one dated after start.
        candidates = [
            backup
            for backup in backups.values()
            if (date := _parse(backup.date)) and date >= started - timedelta(seconds=5)
        ]
        backup = max(candidates, key=lambda b: b.date, default=None)

        if (
            self.internal_job_marker
            and backup
            and backup.extra_metadata.get(EMAIL_BACKUP_MARKER)
            == self.internal_job_marker
        ):
            return  # our own config-only email backup; not a real run

        run = BackupRun(
            started=started.isoformat(),
            finished=dt_util.utcnow().isoformat(),
            state=event.state.value,
            reason=event.reason,
        )
        if backup:
            run.backup_id = backup.backup_id
            run.name = backup.name
            run.automatic = backup.with_automatic_settings
            run.size = max((a.size for a in backup.agents.values()), default=None)
            run.succeeded_agents = list(backup.agents)
            run.failed_agents = list(backup.failed_agent_ids)
        self.history.add(run)
        self.hass.bus.async_fire(
            EVENT_BACKUP_FINISHED,
            {
                "state": run.state,
                "reason": run.reason,
                "backup_id": run.backup_id,
                "name": run.name,
                "succeeded_agents": run.succeeded_agents,
                "failed_agents": run.failed_agents,
            },
        )
        await self.async_refresh()
        try:
            await self._on_run_finished(run)
        except Exception:  # noqa: BLE001 - never break the monitor on a notify error
            LOGGER.exception("Sending backup notification failed")

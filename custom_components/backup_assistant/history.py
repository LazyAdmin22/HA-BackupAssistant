"""Persistent history of backup runs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, HISTORY_DAYS

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.history"


@dataclass(slots=True)
class BackupRun:
    """One backup run as seen by the backup manager."""

    started: str
    finished: str
    state: str  # "completed" | "failed"
    reason: str | None = None
    backup_id: str | None = None
    name: str | None = None
    automatic: bool | None = None
    size: int | None = None
    succeeded_agents: list[str] = field(default_factory=list)
    failed_agents: list[str] = field(default_factory=list)

    @property
    def finished_dt(self) -> datetime:
        """Finish time as datetime."""
        return dt_util.parse_datetime(self.finished) or dt_util.utc_from_timestamp(0)

    @property
    def duration(self) -> float:
        """Duration in seconds."""
        started = dt_util.parse_datetime(self.started) or self.finished_dt
        return (self.finished_dt - started).total_seconds()


class BackupHistory:
    """Backup run history stored in .storage."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.runs: list[BackupRun] = []

    async def async_load(self) -> None:
        """Load from disk."""
        if data := await self._store.async_load():
            self.runs = [BackupRun(**run) for run in data.get("runs", [])]

    def add(self, run: BackupRun) -> None:
        """Add a run, prune old ones and schedule a save."""
        self.runs.append(run)
        cutoff = dt_util.utcnow() - timedelta(days=HISTORY_DAYS)
        self.runs = [r for r in self.runs if r.finished_dt >= cutoff]
        self._store.async_delay_save(
            lambda: {"runs": [asdict(r) for r in self.runs]}, 5
        )

    def since(self, when: datetime) -> list[BackupRun]:
        """Runs finished after ``when``."""
        return [r for r in self.runs if r.finished_dt >= when]

    def last_success(self, agent_id: str) -> datetime | None:
        """Last time a run uploaded successfully to ``agent_id``."""
        times = [r.finished_dt for r in self.runs if agent_id in r.succeeded_agents]
        return max(times, default=None)

    def last_failure(self, agent_id: str) -> datetime | None:
        """Last time a run failed to upload to ``agent_id``."""
        times = [r.finished_dt for r in self.runs if agent_id in r.failed_agents]
        return max(times, default=None)

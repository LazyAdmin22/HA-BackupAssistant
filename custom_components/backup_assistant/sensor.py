"""Backup status sensors (one device per backup location + a summary device)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfInformation
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MonitorConfigEntry
from .const import DOMAIN, STATUSES
from .monitor import AgentStatus, BackupMonitorCoordinator, BackupStatus

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AgentSensorDescription(SensorEntityDescription):
    """Describes a per-location sensor."""

    value_fn: Callable[[AgentStatus], Any]
    attrs_fn: Callable[[AgentStatus], dict[str, Any]] | None = None


@dataclass(frozen=True, kw_only=True)
class SummarySensorDescription(SensorEntityDescription):
    """Describes a summary sensor."""

    value_fn: Callable[[BackupStatus], Any]
    attrs_fn: Callable[[BackupStatus], dict[str, Any]] | None = None


AGENT_SENSORS: tuple[AgentSensorDescription, ...] = (
    AgentSensorDescription(
        key="status",
        translation_key="location_status",
        device_class=SensorDeviceClass.ENUM,
        options=STATUSES,
        value_fn=lambda a: a.status,
        attrs_fn=lambda a: {
            "agent_id": a.agent_id,
            "integration": a.domain,
            "last_failure": a.last_failure.isoformat() if a.last_failure else None,
        },
    ),
    AgentSensorDescription(
        key="last_success",
        translation_key="last_success",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda a: a.last_success,
    ),
    AgentSensorDescription(
        key="backup_count",
        translation_key="backup_count",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda a: a.backup_count if a.reachable else None,
    ),
    AgentSensorDescription(
        key="total_size",
        translation_key="total_size",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda a: a.total_size if a.reachable else None,
    ),
    AgentSensorDescription(
        key="newest_backup",
        translation_key="newest_backup",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda a: a.newest_backup,
    ),
    AgentSensorDescription(
        key="oldest_backup",
        translation_key="oldest_backup",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda a: a.oldest_backup,
    ),
)

SUMMARY_SENSORS: tuple[SummarySensorDescription, ...] = (
    SummarySensorDescription(
        key="failures_7d",
        translation_key="failures_7d",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.failures_7d,
    ),
    SummarySensorDescription(
        key="runs_7d",
        translation_key="runs_7d",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.runs_7d,
    ),
    SummarySensorDescription(
        key="last_run",
        translation_key="last_run",
        device_class=SensorDeviceClass.ENUM,
        options=["completed", "failed"],
        value_fn=lambda s: s.last_run.state if s.last_run else None,
        attrs_fn=lambda s: {
            "name": s.last_run.name if s.last_run else None,
            "finished": s.last_run.finished if s.last_run else None,
            "reason": s.last_run.reason if s.last_run else None,
            "succeeded_agents": s.last_run.succeeded_agents if s.last_run else [],
            "failed_agents": s.last_run.failed_agents if s.last_run else [],
        },
    ),
    SummarySensorDescription(
        key="locations_with_problems",
        translation_key="locations_with_problems",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: sum(1 for a in s.agents.values() if a.status != "ok"),
        attrs_fn=lambda s: {
            "locations": [a.name for a in s.agents.values() if a.status != "ok"]
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        SummarySensor(coordinator, description) for description in SUMMARY_SENSORS
    )
    known: set[str] = set()

    @callback
    def _add_new_agents() -> None:
        new = set(coordinator.data.agents) - known
        if not new:
            return
        known.update(new)
        async_add_entities(
            AgentSensor(coordinator, agent_id, description)
            for agent_id in new
            for description in AGENT_SENSORS
        )

    _add_new_agents()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_agents))


class SummarySensor(CoordinatorEntity[BackupMonitorCoordinator], SensorEntity):
    """Summary across all backup locations."""

    _attr_has_entity_name = True
    entity_description: SummarySensorDescription

    def __init__(
        self,
        coordinator: BackupMonitorCoordinator,
        description: SummarySensorDescription,
    ) -> None:
        """Initialise."""
        super().__init__(coordinator)
        self.entity_description = description
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="Backup Assistant",
            manufacturer="Backup Assistant",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> Any:
        """Return the state."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return attributes."""
        if fn := self.entity_description.attrs_fn:
            return fn(self.coordinator.data)
        return None


class AgentSensor(CoordinatorEntity[BackupMonitorCoordinator], SensorEntity):
    """Sensor for one backup location."""

    _attr_has_entity_name = True
    entity_description: AgentSensorDescription

    def __init__(
        self,
        coordinator: BackupMonitorCoordinator,
        agent_id: str,
        description: AgentSensorDescription,
    ) -> None:
        """Initialise."""
        super().__init__(coordinator)
        self.entity_description = description
        self._agent_id = agent_id
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{agent_id}_{description.key}"
        agent = coordinator.data.agents[agent_id]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_{agent_id}")},
            name=f"Backup location {agent.name}",
            manufacturer="Backup Assistant",
            model=agent.domain,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def _agent(self) -> AgentStatus | None:
        return self.coordinator.data.agents.get(self._agent_id)

    @property
    def available(self) -> bool:
        """Unavailable when the location was removed."""
        return super().available and self._agent is not None

    @property
    def native_value(self) -> str | int | datetime | None:
        """Return the state."""
        agent = self._agent
        return self.entity_description.value_fn(agent) if agent else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return attributes."""
        if (fn := self.entity_description.attrs_fn) and (agent := self._agent):
            return fn(agent)
        return None

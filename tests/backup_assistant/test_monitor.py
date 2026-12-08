"""Monitoring, alerts, reports and the email config backup."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.backup import (
    CreateBackupEvent,
    CreateBackupState,
    ManagerBackup,
)
from homeassistant.components.backup.const import DATA_MANAGER
from homeassistant.components.backup.manager import AgentBackupStatus
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.backup_assistant.const import (
    CONF_KIND,
    CONF_NOTIFY_ENTITY,
    DEFAULT_MONITOR_OPTIONS,
    DOMAIN,
    EMAIL_BACKUP_MARKER,
    EVENT_BACKUP_FINISHED,
    KIND_MONITOR,
)
from custom_components.backup_assistant.history import BackupHistory, BackupRun
from custom_components.backup_assistant.messaging import build_report, human_size
from custom_components.backup_assistant.monitor import compute_status

from .conftest import FakeDestination

NOW = dt_util.utcnow()


def _backup(backup_id: str, when, agents: dict[str, int], failed=(), **extra):
    return ManagerBackup(
        addons=[],
        agents={
            a: AgentBackupStatus(protected=True, size=s) for a, s in agents.items()
        },
        backup_id=backup_id,
        database_included=True,
        date=when.isoformat(),
        extra_metadata=extra,
        failed_addons=[],
        failed_agent_ids=list(failed),
        failed_folders=[],
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2026.12.0",
        name=f"Backup {backup_id}",
        with_automatic_settings=True,
    )


def _manager(agents: dict[str, str]):
    return SimpleNamespace(
        backup_agents={
            agent_id: SimpleNamespace(name=name, domain=agent_id.split(".")[0])
            for agent_id, name in agents.items()
        }
    )


def test_compute_status(hass: HomeAssistant) -> None:
    """Statuses: ok, failed, stale, unreachable."""
    history = BackupHistory(hass)
    history.runs = [
        BackupRun(
            started=(NOW - timedelta(hours=1)).isoformat(),
            finished=NOW.isoformat(),
            state="failed",
            reason="upload_failed",
            succeeded_agents=["backup.local"],
            failed_agents=["x.failing"],
        )
    ]
    manager = _manager(
        {
            "backup.local": "Local",
            "x.failing": "Failing",
            "x.old": "Old",
            "x.down": "Down",
        }
    )
    backups = {
        "a": _backup("a", NOW, {"backup.local": 100}),
        "b": _backup("b", NOW - timedelta(days=5), {"x.old": 50, "backup.local": 100}),
    }
    status = compute_status(manager, backups, {"x.down": Exception()}, history, 36, NOW)
    agents = status.agents
    assert agents["backup.local"].status == "ok"
    assert agents["backup.local"].backup_count == 2
    assert agents["backup.local"].total_size == 200
    assert agents["backup.local"].oldest_backup == NOW - timedelta(days=5)
    assert agents["x.failing"].status == "failed"
    assert agents["x.old"].status == "stale"
    assert agents["x.down"].status == "unreachable"
    assert status.failures_7d == 1

    subject, text, html = build_report(status, history.runs)
    assert "3 location(s) need attention" in subject
    assert "Failing" in text and "<table" in html


def test_human_size() -> None:
    """Sizes are readable."""
    assert human_size(None) == "–"
    assert human_size(512) == "512 B"
    assert human_size(3 * 1024**3) == "3.0 GB"


async def test_monitor_config_and_options_flow(hass: HomeAssistant) -> None:
    """Monitor can be added once and edited through options."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert "monitor" in result["menu_options"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "monitor"}
    )
    with patch(
        "custom_components.backup_assistant.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**DEFAULT_MONITOR_OPTIONS, "stale_hours": 48}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.options["stale_hours"] == 48

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert "monitor" not in result["menu_options"]

    with patch(
        "custom_components.backup_assistant.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {**DEFAULT_MONITOR_OPTIONS, "notify_entity": "notify.mail"},
        )
    assert entry.options["notify_entity"] == "notify.mail"


@pytest.fixture
async def monitor(
    hass: HomeAssistant,
    destination: FakeDestination,
    config_entry: MockConfigEntry,
    tmp_path: Path,
) -> MockConfigEntry:
    """Set up backup, one Azure destination and the monitor."""
    hass.config.media_dirs = {"local": str(tmp_path)}
    assert await async_setup_component(hass, "backup", {})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    entity_registry = er.async_get(hass)
    entity_registry.async_get_or_create(
        "notify", "smtp", "mail", suggested_object_id="mail"
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_KIND: KIND_MONITOR},
        options={
            **DEFAULT_MONITOR_OPTIONS,
            CONF_NOTIFY_ENTITY: "notify.mail",
            "alert_on_success": True,
        },
        unique_id=KIND_MONITOR,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_sensors_created(
    hass: HomeAssistant, monitor: MockConfigEntry, config_entry: MockConfigEntry
) -> None:
    """Every backup location gets its own sensors."""
    entity_registry = er.async_get(hass)
    unique_ids = {
        e.unique_id
        for e in er.async_entries_for_config_entry(entity_registry, monitor.entry_id)
    }
    assert f"{monitor.entry_id}_backup.local_status" in unique_ids
    assert (
        f"{monitor.entry_id}_backup_assistant.{config_entry.entry_id}_status"
        in unique_ids
    )
    assert f"{monitor.entry_id}_failures_7d" in unique_ids


async def test_run_recorded_and_alerted(
    hass: HomeAssistant, monitor: MockConfigEntry, config_entry: MockConfigEntry
) -> None:
    """A failed upload is recorded, fires an event, alerts and raises an issue."""
    calls = async_mock_service(hass, "smtp", "send_message")
    events = []
    hass.bus.async_listen(EVENT_BACKUP_FINISHED, events.append)
    coordinator = monitor.runtime_data.coordinator
    azure = f"backup_assistant.{config_entry.entry_id}"
    backup = _backup("new", dt_util.utcnow(), {"backup.local": 10}, failed=[azure])
    manager = hass.data[DATA_MANAGER]
    with patch.object(
        manager, "async_get_backups", AsyncMock(return_value=({"new": backup}, {}))
    ):
        coordinator._async_on_event(
            CreateBackupEvent(
                reason=None, stage=None, state=CreateBackupState.IN_PROGRESS
            )
        )
        coordinator._async_on_event(
            CreateBackupEvent(
                reason="upload_failed", stage=None, state=CreateBackupState.FAILED
            )
        )
        await hass.async_block_till_done()

    run = coordinator.history.runs[-1]
    assert run.backup_id == "new"
    assert run.failed_agents == [azure]
    assert events[0].data["failed_agents"] == [azure]
    subjects = [c.data["title"] for c in calls]
    assert any("backup FAILED" in s for s in subjects)
    assert any("is failed" in s for s in subjects)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"location_problem_{azure}")


async def test_send_report_action(
    hass: HomeAssistant, monitor: MockConfigEntry
) -> None:
    """The report action sends an HTML email."""
    calls = async_mock_service(hass, "smtp", "send_message")
    await hass.services.async_call(DOMAIN, "send_report", {"days": 7}, blocking=True)
    assert "backup report" in calls[-1].data["title"]
    assert "<table" in calls[-1].data["html"]


async def _stream() -> AsyncIterator[bytes]:
    yield b"tar-bytes"


async def test_email_config_backup(
    hass: HomeAssistant, monitor: MockConfigEntry, tmp_path: Path
) -> None:
    """A config-only encrypted backup is created, attached and cleaned up."""
    calls = async_mock_service(hass, "smtp", "send_message")
    manager = hass.data[DATA_MANAGER]
    manager.config.data.create_backup.password = "secret"
    created = {}

    async def _create(**kwargs):
        created.update(kwargs)

    async def _get_backups():
        marker = created["extra_metadata"][EMAIL_BACKUP_MARKER]
        backup = _backup(
            "cfg",
            dt_util.utcnow(),
            {"backup.local": 9},
            **{EMAIL_BACKUP_MARKER: marker},
        )
        return {"cfg": backup}, {}

    local = manager.backup_agents["backup.local"]
    attachment_seen = {}

    async def _send(call):
        path = tmp_path / "backup_assistant" / call.data["attachments"][0]["filename"]
        attachment_seen["bytes"] = path.read_bytes()

    hass.services.async_register("smtp", "send_message", _send)
    with (
        patch.object(manager, "async_create_backup", side_effect=_create),
        patch.object(manager, "async_get_backups", side_effect=_get_backups),
        patch.object(manager, "async_delete_backup", AsyncMock()) as delete,
        patch.object(local, "async_download_backup", AsyncMock(return_value=_stream())),
    ):
        await hass.services.async_call(DOMAIN, "email_config_backup", blocking=True)

    assert created["include_database"] is False
    assert created["include_folders"] is None
    assert created["include_all_addons"] is False
    assert created["password"] == "secret"
    assert attachment_seen["bytes"] == b"tar-bytes"
    delete.assert_awaited_once_with("cfg", agent_ids=["backup.local"])
    assert not (tmp_path / "backup_assistant").exists()
    del calls


async def test_email_config_backup_requires_password(
    hass: HomeAssistant, monitor: MockConfigEntry
) -> None:
    """Without an encryption key nothing is created."""
    hass.data[DATA_MANAGER].config.data.create_backup.password = None
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "email_config_backup", blocking=True)


async def test_email_config_backup_too_large(
    hass: HomeAssistant, monitor: MockConfigEntry
) -> None:
    """Oversized backups are not emailed, and are still cleaned up."""
    manager = hass.data[DATA_MANAGER]
    manager.config.data.create_backup.password = "secret"
    created = {}

    async def _create(**kwargs):
        created.update(kwargs)

    async def _get_backups():
        marker = created["extra_metadata"][EMAIL_BACKUP_MARKER]
        big = 50 * 1024 * 1024
        return {
            "cfg": _backup(
                "cfg",
                dt_util.utcnow(),
                {"backup.local": big},
                **{EMAIL_BACKUP_MARKER: marker},
            )
        }, {}

    with (
        patch.object(manager, "async_create_backup", side_effect=_create),
        patch.object(manager, "async_get_backups", side_effect=_get_backups),
        patch.object(manager, "async_delete_backup", AsyncMock()) as delete,
        pytest.raises(HomeAssistantError, match="over the"),
    ):
        await hass.services.async_call(DOMAIN, "email_config_backup", blocking=True)
    delete.assert_awaited_once()

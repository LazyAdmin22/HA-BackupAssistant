"""Fixtures for Backup Assistant tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.components.backup import AgentBackup
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.backup_assistant.api.base import (
    BackupDestination,
    BackupFileNotFoundError,
)
from custom_components.backup_assistant.const import (
    CONF_ACCOUNT_NAME,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_CONTAINER_NAME,
    CONF_DESTINATION_TYPE,
    CONF_KIND,
    CONF_NOTIFY_ENTITY,
    CONF_TENANT_ID,
    DEFAULT_MONITOR_OPTIONS,
    DEST_AZURE_BLOB,
    DOMAIN,
    KIND_MONITOR,
)

TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "22222222-2222-2222-2222-222222222222"

AZURE_DATA = {
    CONF_DESTINATION_TYPE: DEST_AZURE_BLOB,
    CONF_ACCOUNT_NAME: "contoso",
    CONF_CONTAINER_NAME: "home-assistant-backups",
    CONF_TENANT_ID: TENANT,
    CONF_CLIENT_ID: CLIENT,
    CONF_CLIENT_SECRET: "secret",
}

TEST_BACKUP = AgentBackup(
    addons=[],
    backup_id="abc123",
    database_included=True,
    date="2026-12-01T03:00:00.000Z",
    extra_metadata={},
    folders=[],
    homeassistant_included=True,
    homeassistant_version="2026.12.0",
    name="Automatic backup",
    protected=True,
    size=6,
)


class FakeDestination(BackupDestination):
    """In-memory destination."""

    def __init__(self) -> None:
        self.files: dict[str, tuple[AgentBackup, bytes]] = {}
        self.validate_error: Exception | None = None
        self.check_error: Exception | None = None
        self.op_error: Exception | None = None
        self.list_calls = 0
        self.closed = False

    async def async_validate(self) -> None:
        if self.validate_error:
            raise self.validate_error

    async def async_check_connection(self) -> None:
        if self.check_error:
            raise self.check_error

    async def async_list_backups(self) -> list[AgentBackup]:
        self.list_calls += 1
        if self.op_error:
            raise self.op_error
        return [backup for backup, _ in self.files.values()]

    async def async_upload_backup(self, *, open_stream, backup, on_progress) -> None:
        if self.op_error:
            raise self.op_error
        data = b"".join([chunk async for chunk in await open_stream()])
        on_progress(len(data))
        self.files[backup.backup_id] = (backup, data)

    async def async_download_backup(self, backup_id: str) -> AsyncIterator[bytes]:
        if backup_id not in self.files:
            raise BackupFileNotFoundError(backup_id)

        async def _gen() -> AsyncIterator[bytes]:
            yield self.files[backup_id][1]

        return _gen()

    async def async_delete_backup(self, backup_id: str) -> None:
        if self.op_error:
            raise self.op_error
        if backup_id not in self.files:
            raise BackupFileNotFoundError(backup_id)
        del self.files[backup_id]

    async def async_close(self) -> None:
        self.closed = True


@pytest.fixture
def destination() -> Generator[FakeDestination]:
    """Patch destination creation everywhere with one in-memory fake."""
    fake = FakeDestination()

    async def _create(hass, data):
        return fake

    with (
        patch("custom_components.backup_assistant.async_create_destination", _create),
        patch(
            "custom_components.backup_assistant.config_flow.async_create_destination",
            _create,
        ),
    ):
        yield fake


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Azure Blob config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Azure Blob contoso/home-assistant-backups",
        data=AZURE_DATA,
        unique_id="azure_blob:contoso/home-assistant-backups",
    )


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

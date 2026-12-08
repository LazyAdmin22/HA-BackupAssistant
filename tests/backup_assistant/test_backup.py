"""Backup agent tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from homeassistant.components.backup import BackupAgentError, BackupNotFound
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.backup_assistant.api.base import (
    DestinationAuthError,
    DestinationError,
)
from custom_components.backup_assistant.backup import async_get_backup_agents

from .conftest import TEST_BACKUP, FakeDestination


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant, destination: FakeDestination, config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up backup + the integration."""
    assert await async_setup_component(hass, "backup", {})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _stream() -> AsyncIterator[bytes]:
    yield b"abc"
    yield b"def"


async def _open_stream() -> AsyncIterator[bytes]:
    return _stream()


async def test_agent_registered(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    setup_entry: MockConfigEntry,
) -> None:
    """The destination shows up in the native backup UI."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "backup/agents/info"})
    response = await client.receive_json()
    agent_ids = {agent["agent_id"] for agent in response["result"]["agents"]}
    assert f"backup_assistant.{setup_entry.entry_id}" in agent_ids

    await hass.config_entries.async_unload(setup_entry.entry_id)
    await hass.async_block_till_done()
    await client.send_json_auto_id({"type": "backup/agents/info"})
    response = await client.receive_json()
    agent_ids = {agent["agent_id"] for agent in response["result"]["agents"]}
    assert f"backup_assistant.{setup_entry.entry_id}" not in agent_ids


async def test_agent_contract(
    hass: HomeAssistant, destination: FakeDestination, setup_entry: MockConfigEntry
) -> None:
    """Upload, list, get, download and delete round trip."""
    (agent,) = await async_get_backup_agents(hass)
    progress: list[int] = []
    assert await agent.async_list_backups() == []

    await agent.async_upload_backup(
        open_stream=_open_stream,
        backup=TEST_BACKUP,
        on_progress=lambda *, bytes_uploaded, **kw: progress.append(bytes_uploaded),
    )
    assert progress == [6]
    assert await agent.async_list_backups() == [TEST_BACKUP]
    assert await agent.async_get_backup("abc123") == TEST_BACKUP

    stream = await agent.async_download_backup("abc123")
    assert b"".join([chunk async for chunk in stream]) == b"abcdef"

    await agent.async_delete_backup("abc123")
    assert await agent.async_list_backups() == []
    with pytest.raises(BackupNotFound):
        await agent.async_get_backup("abc123")
    with pytest.raises(BackupNotFound):
        await agent.async_download_backup("abc123")
    with pytest.raises(BackupNotFound):
        await agent.async_delete_backup("abc123")


async def test_list_is_cached(
    hass: HomeAssistant, destination: FakeDestination, setup_entry: MockConfigEntry
) -> None:
    """Repeated listing hits the destination once."""
    (agent,) = await async_get_backup_agents(hass)
    await agent.async_list_backups()
    await agent.async_list_backups()
    assert destination.list_calls == 1


async def test_errors_mapped(
    hass: HomeAssistant, destination: FakeDestination, setup_entry: MockConfigEntry
) -> None:
    """Destination errors become BackupAgentError; auth errors start reauth."""
    (agent,) = await async_get_backup_agents(hass)
    destination.op_error = DestinationError("boom")
    with pytest.raises(BackupAgentError):
        await agent.async_list_backups()

    destination.op_error = DestinationAuthError("expired")
    with pytest.raises(BackupAgentError):
        await agent.async_delete_backup("abc123")
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == "reauth" for flow in flows)


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (DestinationAuthError("x"), ConfigEntryState.SETUP_ERROR),
        (DestinationError("x"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    destination: FakeDestination,
    config_entry: MockConfigEntry,
    error: Exception,
    state: ConfigEntryState,
) -> None:
    """Setup failures map to the right entry state."""
    destination.check_error = error
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is state
    assert destination.closed

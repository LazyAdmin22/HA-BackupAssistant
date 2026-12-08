"""Panel WebSocket API and panel registration."""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch

from homeassistant.components.backup.const import DATA_MANAGER
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.backup_assistant.backup import async_get_backup_agents

from .conftest import TEST_BACKUP, FakeDestination


async def _open_stream() -> AsyncIterator[bytes]:
    async def _gen():
        yield b"abcdef"

    return _gen()


async def test_panel_registered(hass: HomeAssistant, monitor: MockConfigEntry) -> None:
    """The sidebar panel exists while monitoring is loaded."""
    assert "backup-assistant" in hass.data["frontend_panels"]
    await hass.config_entries.async_unload(monitor.entry_id)
    assert "backup-assistant" not in hass.data["frontend_panels"]


async def test_overview_copy_delete(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monitor: MockConfigEntry,
    config_entry: MockConfigEntry,
    destination: FakeDestination,
) -> None:
    """Overview shows where backups are; copy and per-location delete work."""
    azure = f"backup_assistant.{config_entry.entry_id}"
    local = hass.data[DATA_MANAGER].backup_agents["backup.local"]
    (agent,) = await async_get_backup_agents(hass)
    await agent.async_upload_backup(
        open_stream=_open_stream, backup=TEST_BACKUP, on_progress=lambda **kw: None
    )
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "backup_assistant/overview"})
    result = (await client.receive_json())["result"]
    assert {loc["agent_id"] for loc in result["locations"]} >= {azure, "backup.local"}
    (backup,) = result["backups"]
    assert list(backup["agents"]) == [azure]

    with patch.object(local, "async_upload_backup", AsyncMock()) as upload:
        await client.send_json_auto_id(
            {
                "type": "backup_assistant/copy",
                "backup_id": "abc123",
                "source_agent_id": azure,
                "target_agent_ids": ["backup.local"],
            }
        )
        response = await client.receive_json()
    assert response["result"] == {"agent_errors": {}}
    kwargs = upload.await_args.kwargs
    assert kwargs["backup"].backup_id == "abc123"
    stream = await kwargs["open_stream"]()
    assert b"".join([c async for c in stream]) == b"abcdef"

    await client.send_json_auto_id(
        {
            "type": "backup_assistant/copy",
            "backup_id": "abc123",
            "source_agent_id": azure,
            "target_agent_ids": ["nope.nope"],
        }
    )
    assert (await client.receive_json())["error"]["code"] == "unknown_agent"

    await client.send_json_auto_id(
        {"type": "backup_assistant/delete", "backup_id": "abc123", "agent_ids": [azure]}
    )
    assert (await client.receive_json())["success"]
    assert destination.files == {}


async def test_restore_uses_stored_key(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monitor: MockConfigEntry,
    config_entry: MockConfigEntry,
) -> None:
    """Restore defaults to the stored encryption key and full restore."""
    azure = f"backup_assistant.{config_entry.entry_id}"
    (agent,) = await async_get_backup_agents(hass)
    await agent.async_upload_backup(
        open_stream=_open_stream, backup=TEST_BACKUP, on_progress=lambda **kw: None
    )
    manager = hass.data[DATA_MANAGER]
    manager.config.data.create_backup.password = "stored-key"
    client = await hass_ws_client(hass)
    with patch.object(manager, "async_restore_backup", AsyncMock()) as restore:
        await client.send_json_auto_id(
            {
                "type": "backup_assistant/restore",
                "backup_id": "abc123",
                "agent_id": azure,
            }
        )
        assert (await client.receive_json())["success"]
    kwargs = restore.await_args.kwargs
    assert kwargs["password"] == "stored-key"
    assert kwargs["agent_id"] == azure
    assert kwargs["restore_database"] is True
    assert kwargs["restore_homeassistant"] is True

    await client.send_json_auto_id(
        {"type": "backup_assistant/restore", "backup_id": "missing", "agent_id": azure}
    )
    assert (await client.receive_json())["error"]["code"] == "backup_not_found"

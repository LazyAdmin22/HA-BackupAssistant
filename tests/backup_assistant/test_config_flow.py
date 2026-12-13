"""Config flow tests."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.backup_assistant.api.base import (
    DestinationAuthError,
    DestinationError,
    DestinationNotFoundError,
    DestinationPermissionError,
)
from custom_components.backup_assistant.api.entra import build_credential
from custom_components.backup_assistant.const import (
    CONF_CERTIFICATE,
    CONF_CLIENT_SECRET,
    CONF_KIND,
    DOMAIN,
    KIND_MONITOR,
)

from .conftest import AZURE_DATA, CLIENT, TENANT, FakeDestination

STRINGS = Path(__file__).parents[2] / "custom_components/backup_assistant/strings.json"

USER_INPUT = {
    "account_name": "Contoso",
    "container_name": "home-assistant-backups",
    "tenant_id": TENANT,
    "client_id": CLIENT,
    "client_secret": "secret",
}


async def _choose(hass: HomeAssistant, result: dict, step: str) -> dict:
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def _start_azure(hass: HomeAssistant, method: str = "azure_manual") -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    result = await _choose(hass, result, "azure_blob")
    assert result["menu_options"] == ["azure_generate", "azure_manual"]
    return await _choose(hass, result, method)


async def test_azure_success(hass: HomeAssistant, destination: FakeDestination) -> None:
    """Happy path creates an entry with normalised data."""
    result = await _start_azure(hass)
    assert result["step_id"] == "azure_manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Azure Blob contoso/home-assistant-backups"
    assert result["description"] == "azure"
    assert result["data"] == AZURE_DATA
    assert result["result"].unique_id == "azure_blob:contoso/home-assistant-backups"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (DestinationAuthError("x"), "invalid_auth"),
        (DestinationPermissionError("x"), "forbidden"),
        (DestinationNotFoundError("x"), "not_found"),
        (DestinationError("x"), "cannot_connect"),
        (RuntimeError("x"), "unknown"),
    ],
)
async def test_azure_errors_recover(
    hass: HomeAssistant, destination: FakeDestination, error: Exception, expected: str
) -> None:
    """Validation errors are shown and the flow can recover."""
    result = await _start_azure(hass)
    destination.validate_error = error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["errors"] == {"base": expected}
    assert destination.closed
    destination.validate_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_azure_input_validation(
    hass: HomeAssistant, destination: FakeDestination
) -> None:
    """Bad identifiers and credential combinations are rejected."""
    result = await _start_azure(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            **USER_INPUT,
            "account_name": "bad_name!",
            "container_name": "-x",
            "tenant_id": "nope",
            "client_id": "nope",
            CONF_CERTIFICATE: "-----BEGIN PRIVATE KEY-----",
        },
    )
    assert result["errors"] == {
        "account_name": "invalid_account_name",
        "container_name": "invalid_container_name",
        "tenant_id": "invalid_guid",
        "client_id": "invalid_guid",
        "base": "certificate_or_secret",
    }


def _command_certificate(result: dict) -> str:
    command = result["description_placeholders"]["command"]
    return command.split("--cert ")[1]


async def test_azure_generate_certificate(
    hass: HomeAssistant, destination: FakeDestination
) -> None:
    """The key is created in HA and survives retries while Azure catches up."""
    result = await _start_azure(hass, "azure_generate")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"account_name": "Contoso", "container_name": "home-assistant-backups"},
    )
    assert result["step_id"] == "azure_connect"
    command = result["description_placeholders"]["command"]
    version = json.loads(STRINGS.with_name("manifest.json").read_text())["version"]
    assert f"/v{version}/scripts/setup-azure.sh" in command
    assert "--account contoso" in command
    assert "--app-id" not in command
    assert "PRIVATE" not in command
    public = _command_certificate(result)

    ids = {"tenant_id": TENANT, "client_id": CLIENT}
    destination.validate_error = DestinationPermissionError("x")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ids)
    assert result["errors"] == {"base": "forbidden"}
    assert _command_certificate(result) == public

    destination.validate_error = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ids)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    pem = result["data"][CONF_CERTIFICATE]
    assert "PRIVATE KEY" in pem
    assert CONF_CLIENT_SECRET not in result["data"]
    stored = x509.load_pem_x509_certificates(pem.encode())[0]
    der = stored.public_bytes(serialization.Encoding.DER)
    assert base64.b64encode(der).decode() == public
    # The stored PEM is what azure-identity signs in with.
    credential = build_credential(result["data"])
    await credential.close()


async def test_azure_generate_validates_location(
    hass: HomeAssistant, destination: FakeDestination, config_entry: MockConfigEntry
) -> None:
    """Bad names and duplicates are caught before a certificate is shown."""
    config_entry.add_to_hass(hass)
    result = await _start_azure(hass, "azure_generate")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_name": "bad!", "container_name": "-x"}
    )
    assert result["errors"] == {
        "account_name": "invalid_account_name",
        "container_name": "invalid_container_name",
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"account_name": "contoso", "container_name": "home-assistant-backups"},
    )
    assert result["reason"] == "already_configured"


async def test_reconfigure_new_certificate(
    hass: HomeAssistant, destination: FakeDestination, config_entry: MockConfigEntry
) -> None:
    """Rotation reuses the current app and replaces the secret."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await _choose(hass, result, "update_generate")
    assert f"--app-id {CLIENT}" in result["description_placeholders"]["command"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tenant_id": TENANT, "client_id": CLIENT}
    )
    assert result["reason"] == "reconfigure_successful"
    assert "PRIVATE KEY" in config_entry.data[CONF_CERTIFICATE]
    assert CONF_CLIENT_SECRET not in config_entry.data


async def test_reconfigure_monitor_aborts(hass: HomeAssistant) -> None:
    """The monitor entry has no credentials to change."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_KIND: KIND_MONITOR}, unique_id=KIND_MONITOR
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "monitor_has_no_credentials"


def test_menu_titles_have_no_placeholders() -> None:
    """Home Assistant renders menu titles without placeholder values."""
    strings = json.loads(STRINGS.read_text(encoding="utf-8"))
    for step in strings["config"]["step"].values():
        if "menu_options" in step:
            assert "{" not in step["title"]


async def test_invalid_certificate(hass: HomeAssistant) -> None:
    """A PEM without a private key is rejected before any network call."""
    result = await _start_azure(hass)
    user_input = {k: v for k, v in USER_INPUT.items() if k != CONF_CLIENT_SECRET}
    user_input[CONF_CERTIFICATE] = "-----BEGIN CERTIFICATE-----\nabc\n"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["errors"] == {"base": "invalid_certificate"}


async def test_already_configured(
    hass: HomeAssistant, destination: FakeDestination, config_entry: MockConfigEntry
) -> None:
    """The same account/container cannot be added twice."""
    config_entry.add_to_hass(hass)
    result = await _start_azure(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(
    hass: HomeAssistant, destination: FakeDestination, config_entry: MockConfigEntry
) -> None:
    """Reauth replaces the secret with a certificate."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await _choose(hass, result, "update_manual")
    destination.validate_error = DestinationAuthError("x")
    new_creds = {
        "tenant_id": TENANT,
        "client_id": CLIENT,
        CONF_CERTIFICATE: "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----",
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], new_creds
    )
    assert result["errors"] == {"base": "invalid_auth"}
    destination.validate_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], new_creds
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert CONF_CLIENT_SECRET not in config_entry.data
    assert config_entry.data[CONF_CERTIFICATE].startswith("-----BEGIN PRIVATE KEY")
    assert config_entry.data["account_name"] == "contoso"


async def test_reconfigure(
    hass: HomeAssistant, destination: FakeDestination, config_entry: MockConfigEntry
) -> None:
    """Reconfigure rotates the client secret."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await _choose(hass, result, "update_manual")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"tenant_id": TENANT, "client_id": CLIENT, CONF_CLIENT_SECRET: "new"},
    )
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_CLIENT_SECRET] == "new"


async def test_onedrive_hands_off_to_builtin(hass: HomeAssistant) -> None:
    """The OneDrive option continues in the built-in integration's flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert "onedrive_for_business" in result["menu_options"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "onedrive_for_business"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "continue_in_onedrive"
    _, flow_id = result["next_flow"]
    assert hass.config_entries.flow.async_get(flow_id)["handler"] == (
        "onedrive_for_business"
    )


async def test_onedrive_falls_back_to_link(hass: HomeAssistant) -> None:
    """If the built-in flow can't start, a setup link is shown instead."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    original = hass.config_entries.flow.async_init

    async def _init(handler, *args, **kwargs):
        if handler == "onedrive_for_business":
            raise RuntimeError("not available")
        return await original(handler, *args, **kwargs)

    with patch.object(hass.config_entries.flow, "async_init", side_effect=_init):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "onedrive_for_business"}
        )
    assert result["reason"] == "open_onedrive_setup"
    assert "domain=onedrive_for_business" in result["description_placeholders"]["url"]

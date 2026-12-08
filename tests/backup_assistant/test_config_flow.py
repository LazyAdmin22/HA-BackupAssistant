"""Config flow tests."""

from __future__ import annotations

from unittest.mock import patch

import pytest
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
from custom_components.backup_assistant.const import (
    CONF_CERTIFICATE,
    CONF_CLIENT_SECRET,
    DOMAIN,
)

from .conftest import AZURE_DATA, CLIENT, TENANT, FakeDestination

USER_INPUT = {
    "account_name": "Contoso",
    "container_name": "home-assistant-backups",
    "tenant_id": TENANT,
    "client_id": CLIENT,
    "client_secret": "secret",
}


async def _start_azure(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "azure_blob"}
    )


async def test_azure_success(hass: HomeAssistant, destination: FakeDestination) -> None:
    """Happy path creates an entry with normalised data."""
    result = await _start_azure(hass)
    assert result["step_id"] == "azure_blob"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Azure Blob contoso/home-assistant-backups"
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

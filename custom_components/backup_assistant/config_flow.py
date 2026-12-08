"""Config flow for Backup Assistant."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    FlowType,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

from .api.base import (
    DestinationAuthError,
    DestinationError,
    DestinationNotFoundError,
    DestinationPermissionError,
)
from .api.entra import InvalidCertificateError
from .const import (
    CONF_ACCOUNT_NAME,
    CONF_ALERT_ON_FAILURE,
    CONF_ALERT_ON_SUCCESS,
    CONF_CERTIFICATE,
    CONF_CERTIFICATE_PASSWORD,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_CONTAINER_NAME,
    CONF_DESTINATION_TYPE,
    CONF_EMAIL_BACKUP_FREQUENCY,
    CONF_EMAIL_MAX_MB,
    CONF_KIND,
    CONF_NOTIFY_ENTITY,
    CONF_REPORT_FREQUENCY,
    CONF_REPORT_TIME,
    CONF_STALE_HOURS,
    CONF_TENANT_ID,
    DEFAULT_CONTAINER_NAME,
    DEFAULT_MONITOR_OPTIONS,
    DEST_AZURE_BLOB,
    DOMAIN,
    FREQUENCIES,
    KIND_MONITOR,
    LOGGER,
)
from .factory import async_create_destination

ONEDRIVE_DOMAIN = "onedrive_for_business"
ONEDRIVE_SETUP_URL = f"/config/integrations/dashboard/add?domain={ONEDRIVE_DOMAIN}"

ACCOUNT_RE = re.compile(r"^[a-z0-9]{3,24}$")
CONTAINER_RE = re.compile(r"^(?!-)(?!.*--)[a-z0-9-]{3,63}(?<!-)$")
GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

CREDENTIAL_KEYS = (
    CONF_TENANT_ID,
    CONF_CLIENT_ID,
    CONF_CERTIFICATE,
    CONF_CERTIFICATE_PASSWORD,
    CONF_CLIENT_SECRET,
)
PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
MULTILINE = TextSelector(TextSelectorConfig(multiline=True))


def _credential_schema(defaults: Mapping[str, Any]) -> dict[vol.Marker, Any]:
    """Return the Entra credential fields (secrets are never pre-filled)."""
    return {
        vol.Required(
            CONF_TENANT_ID, default=defaults.get(CONF_TENANT_ID, vol.UNDEFINED)
        ): str,
        vol.Required(
            CONF_CLIENT_ID, default=defaults.get(CONF_CLIENT_ID, vol.UNDEFINED)
        ): str,
        vol.Optional(CONF_CERTIFICATE): MULTILINE,
        vol.Optional(CONF_CERTIFICATE_PASSWORD): PASSWORD,
        vol.Optional(CONF_CLIENT_SECRET): PASSWORD,
    }


def _check_credentials(user_input: dict[str, Any]) -> dict[str, str]:
    """Validate credential input shape; returns form errors."""
    errors: dict[str, str] = {}
    if not GUID_RE.match(user_input[CONF_TENANT_ID].strip()):
        errors[CONF_TENANT_ID] = "invalid_guid"
    if not GUID_RE.match(user_input[CONF_CLIENT_ID].strip()):
        errors[CONF_CLIENT_ID] = "invalid_guid"
    has_cert = bool(user_input.get(CONF_CERTIFICATE, "").strip())
    has_secret = bool(user_input.get(CONF_CLIENT_SECRET, "").strip())
    if has_cert == has_secret:
        errors["base"] = "certificate_or_secret"
    return errors


def _normalise_credentials(user_input: dict[str, Any]) -> dict[str, Any]:
    """Strip whitespace and drop the unused credential type."""
    data = {
        CONF_TENANT_ID: user_input[CONF_TENANT_ID].strip(),
        CONF_CLIENT_ID: user_input[CONF_CLIENT_ID].strip(),
    }
    if cert := user_input.get(CONF_CERTIFICATE, "").strip():
        data[CONF_CERTIFICATE] = cert
        if password := user_input.get(CONF_CERTIFICATE_PASSWORD):
            data[CONF_CERTIFICATE_PASSWORD] = password
    else:
        data[CONF_CLIENT_SECRET] = user_input[CONF_CLIENT_SECRET].strip()
    return data


async def _async_validate_destination(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> dict[str, str]:
    """Connect and run a write/read/delete probe. Returns form errors."""
    try:
        destination = await async_create_destination(hass, data)
    except InvalidCertificateError:
        return {"base": "invalid_certificate"}
    try:
        await destination.async_validate()
    except DestinationAuthError:
        return {"base": "invalid_auth"}
    except DestinationPermissionError:
        return {"base": "forbidden"}
    except DestinationNotFoundError:
        return {"base": "not_found"}
    except DestinationError:
        return {"base": "cannot_connect"}
    except Exception:  # noqa: BLE001
        LOGGER.exception("Unexpected error validating destination")
        return {"base": "unknown"}
    finally:
        await destination.async_close()
    return {}


class BackupAssistantConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Backup Assistant."""

    VERSION = 1
    MINOR_VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what to add."""
        options = [DEST_AZURE_BLOB, ONEDRIVE_DOMAIN]
        if not any(
            entry.data.get(CONF_KIND) == KIND_MONITOR
            for entry in self._async_current_entries(include_ignore=False)
        ):
            options.insert(0, KIND_MONITOR)
        return self.async_show_menu(step_id="user", menu_options=options)

    async def async_step_onedrive_for_business(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Hand off to the built-in OneDrive for Business integration."""
        try:
            result = await self.hass.config_entries.flow.async_init(
                ONEDRIVE_DOMAIN, context={"source": SOURCE_USER}
            )
        except Exception:  # noqa: BLE001 - fall back to a link
            LOGGER.exception("Could not start the OneDrive for Business setup")
            result = None
        if result is not None and result["type"] in (
            FlowResultType.FORM,
            FlowResultType.MENU,
            FlowResultType.EXTERNAL_STEP,
        ):
            return self.async_abort(
                reason="continue_in_onedrive",
                next_flow=(FlowType.CONFIG_FLOW, result["flow_id"]),
            )
        return self.async_abort(
            reason="open_onedrive_setup",
            description_placeholders={"url": ONEDRIVE_SETUP_URL},
        )

    async def async_step_monitor(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up monitoring, alerts and reports."""
        await self.async_set_unique_id(KIND_MONITOR)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(
                title="Backup monitoring & reports",
                data={CONF_KIND: KIND_MONITOR},
                options={**DEFAULT_MONITOR_OPTIONS, **user_input},
            )
        return self.async_show_form(
            step_id="monitor", data_schema=monitor_schema(DEFAULT_MONITOR_OPTIONS)
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options for the monitor entry."""
        return MonitorOptionsFlow()

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Only the monitor entry has options."""
        return config_entry.data.get(CONF_KIND) == KIND_MONITOR

    async def async_step_azure_blob(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure an Azure Blob Storage destination."""
        errors: dict[str, str] = {}
        if user_input is not None:
            account = user_input[CONF_ACCOUNT_NAME].strip().lower()
            container = user_input[CONF_CONTAINER_NAME].strip().lower()
            errors = _check_credentials(user_input)
            if not ACCOUNT_RE.match(account):
                errors[CONF_ACCOUNT_NAME] = "invalid_account_name"
            if not CONTAINER_RE.match(container):
                errors[CONF_CONTAINER_NAME] = "invalid_container_name"
            if not errors:
                await self.async_set_unique_id(
                    f"{DEST_AZURE_BLOB}:{account}/{container}"
                )
                self._abort_if_unique_id_configured()
                data = {
                    CONF_DESTINATION_TYPE: DEST_AZURE_BLOB,
                    CONF_ACCOUNT_NAME: account,
                    CONF_CONTAINER_NAME: container,
                    **_normalise_credentials(user_input),
                }
                errors = await _async_validate_destination(self.hass, data)
                if not errors:
                    return self.async_create_entry(
                        title=f"Azure Blob {account}/{container}", data=data
                    )

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ACCOUNT_NAME,
                    default=defaults.get(CONF_ACCOUNT_NAME, vol.UNDEFINED),
                ): str,
                vol.Required(
                    CONF_CONTAINER_NAME,
                    default=defaults.get(CONF_CONTAINER_NAME, DEFAULT_CONTAINER_NAME),
                ): str,
                **_credential_schema(defaults),
            }
        )
        return self.async_show_form(
            step_id="azure_blob", data_schema=schema, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Credentials were rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new credentials."""
        return await self._async_update_credentials("reauth_confirm", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change credentials (e.g. rotate a certificate)."""
        return await self._async_update_credentials("reconfigure", user_input)

    async def _async_update_credentials(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        entry = (
            self._get_reconfigure_entry()
            if self.source == SOURCE_RECONFIGURE
            else self._get_reauth_entry()
        )
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_credentials(user_input)
            if not errors:
                data = {
                    key: value
                    for key, value in entry.data.items()
                    if key not in CREDENTIAL_KEYS
                }
                data.update(_normalise_credentials(user_input))
                errors = await _async_validate_destination(self.hass, data)
                if not errors:
                    return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(_credential_schema(user_input or entry.data)),
            errors=errors,
            description_placeholders={"name": entry.title},
        )


def monitor_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    """Schema for monitor settings."""
    frequency = SelectSelector(
        SelectSelectorConfig(
            options=FREQUENCIES,
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="frequency",
        )
    )
    notify = defaults.get(CONF_NOTIFY_ENTITY)
    return vol.Schema(
        {
            vol.Optional(
                CONF_NOTIFY_ENTITY,
                description={"suggested_value": notify} if notify else None,
            ): EntitySelector(EntitySelectorConfig(domain="notify")),
            vol.Required(
                CONF_ALERT_ON_FAILURE, default=defaults[CONF_ALERT_ON_FAILURE]
            ): BooleanSelector(),
            vol.Required(
                CONF_ALERT_ON_SUCCESS, default=defaults[CONF_ALERT_ON_SUCCESS]
            ): BooleanSelector(),
            vol.Required(
                CONF_STALE_HOURS, default=defaults[CONF_STALE_HOURS]
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0, max=720, mode=NumberSelectorMode.BOX, unit_of_measurement="h"
                )
            ),
            vol.Required(
                CONF_REPORT_FREQUENCY, default=defaults[CONF_REPORT_FREQUENCY]
            ): frequency,
            vol.Required(
                CONF_REPORT_TIME, default=defaults[CONF_REPORT_TIME]
            ): TimeSelector(),
            vol.Required(
                CONF_EMAIL_BACKUP_FREQUENCY,
                default=defaults[CONF_EMAIL_BACKUP_FREQUENCY],
            ): frequency,
            vol.Required(
                CONF_EMAIL_MAX_MB, default=defaults[CONF_EMAIL_MAX_MB]
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=150,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="MB",
                )
            ),
        }
    )


class MonitorOptionsFlow(OptionsFlow):
    """Edit monitor settings."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show/handle the settings form."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        defaults = {**DEFAULT_MONITOR_OPTIONS, **self.config_entry.options}
        return self.async_show_form(
            step_id="init", data_schema=monitor_schema(defaults)
        )

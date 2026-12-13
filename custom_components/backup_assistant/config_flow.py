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
from homeassistant.loader import async_get_integration

from .api.base import (
    DestinationAuthError,
    DestinationError,
    DestinationNotFoundError,
    DestinationPermissionError,
)
from .api.certificate import GeneratedCertificate, generate_certificate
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

SETUP_SCRIPT_URL = (
    "https://raw.githubusercontent.com/LazyAdmin22/HA-BackupAssistant/"
    "v{version}/scripts/setup-azure.sh"
)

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


def _app_schema(defaults: Mapping[str, Any]) -> dict[vol.Marker, Any]:
    """Return the fields that identify the app registration."""
    return {
        vol.Required(key, default=defaults.get(key, vol.UNDEFINED)): str
        for key in (CONF_TENANT_ID, CONF_CLIENT_ID)
    }


def _location_schema(defaults: Mapping[str, Any]) -> dict[vol.Marker, Any]:
    """Return the storage account and container fields."""
    return {
        vol.Required(
            CONF_ACCOUNT_NAME,
            default=defaults.get(CONF_ACCOUNT_NAME, vol.UNDEFINED),
        ): str,
        vol.Required(
            CONF_CONTAINER_NAME,
            default=defaults.get(CONF_CONTAINER_NAME, DEFAULT_CONTAINER_NAME),
        ): str,
    }


def _check_location(user_input: Mapping[str, Any]) -> tuple[str, str, dict[str, str]]:
    """Normalise the account and container names; returns form errors."""
    account = user_input[CONF_ACCOUNT_NAME].strip().lower()
    container = user_input[CONF_CONTAINER_NAME].strip().lower()
    errors: dict[str, str] = {}
    if not ACCOUNT_RE.match(account):
        errors[CONF_ACCOUNT_NAME] = "invalid_account_name"
    if not CONTAINER_RE.match(container):
        errors[CONF_CONTAINER_NAME] = "invalid_container_name"
    return account, container, errors


def _check_app_ids(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Check the tenant and client ID; returns form errors."""
    return {
        key: "invalid_guid"
        for key in (CONF_TENANT_ID, CONF_CLIENT_ID)
        if not GUID_RE.match(user_input[key].strip())
    }


def _check_credentials(user_input: dict[str, Any]) -> dict[str, str]:
    """Validate credential input shape; returns form errors."""
    errors = _check_app_ids(user_input)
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

    # Kept for the life of the flow: the user uploads the public certificate,
    # then may retry while Azure applies it.
    _certificate: GeneratedCertificate | None = None
    _location: dict[str, str]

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
        """Choose how to sign in to Azure Blob Storage."""
        return self.async_show_menu(
            step_id="azure_blob", menu_options=["azure_generate", "azure_manual"]
        )

    async def async_step_azure_generate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask where to store backups before creating a certificate."""
        errors: dict[str, str] = {}
        if user_input is not None:
            account, container, errors = _check_location(user_input)
            if not errors:
                await self._async_claim_location(account, container)
                self._location = {
                    CONF_ACCOUNT_NAME: account,
                    CONF_CONTAINER_NAME: container,
                }
                return await self.async_step_azure_connect()
        return self.async_show_form(
            step_id="azure_generate",
            data_schema=vol.Schema(_location_schema(user_input or {})),
            errors=errors,
        )

    async def async_step_azure_connect(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the setup command and connect with the new certificate."""
        certificate = await self._async_certificate()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_app_ids(user_input)
            if not errors:
                data = {
                    CONF_DESTINATION_TYPE: DEST_AZURE_BLOB,
                    **self._location,
                    **_normalise_credentials(
                        {**user_input, CONF_CERTIFICATE: certificate.pem}
                    ),
                }
                errors = await _async_validate_destination(self.hass, data)
                if not errors:
                    return self._create_azure_entry(data)
        return self.async_show_form(
            step_id="azure_connect",
            data_schema=vol.Schema(_app_schema(user_input or {})),
            errors=errors,
            description_placeholders={
                "command": await self._async_setup_command(self._location)
            },
        )

    async def async_step_azure_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a destination with an existing certificate or secret."""
        errors: dict[str, str] = {}
        if user_input is not None:
            account, container, location_errors = _check_location(user_input)
            errors = {**_check_credentials(user_input), **location_errors}
            if not errors:
                await self._async_claim_location(account, container)
                data = {
                    CONF_DESTINATION_TYPE: DEST_AZURE_BLOB,
                    CONF_ACCOUNT_NAME: account,
                    CONF_CONTAINER_NAME: container,
                    **_normalise_credentials(user_input),
                }
                errors = await _async_validate_destination(self.hass, data)
                if not errors:
                    return self._create_azure_entry(data)

        defaults = user_input or {}
        return self.async_show_form(
            step_id="azure_manual",
            data_schema=vol.Schema(
                {**_location_schema(defaults), **_credential_schema(defaults)}
            ),
            errors=errors,
        )

    async def _async_claim_location(self, account: str, container: str) -> None:
        """Abort if this container is already configured."""
        await self.async_set_unique_id(f"{DEST_AZURE_BLOB}:{account}/{container}")
        self._abort_if_unique_id_configured()

    def _create_azure_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(
            title=f"Azure Blob {data[CONF_ACCOUNT_NAME]}/{data[CONF_CONTAINER_NAME]}",
            data=data,
            description="azure",
        )

    async def _async_certificate(self) -> GeneratedCertificate:
        if self._certificate is None:
            self._certificate = await self.hass.async_add_executor_job(
                generate_certificate
            )
        return self._certificate

    async def _async_setup_command(
        self, location: Mapping[str, Any], client_id: str | None = None
    ) -> str:
        """Return the Cloud Shell command that registers the certificate."""
        integration = await async_get_integration(self.hass, DOMAIN)
        url = SETUP_SCRIPT_URL.format(version=integration.version)
        certificate = await self._async_certificate()
        lines = [
            f"bash <(curl -fsSL {url})",
            f"--account {location[CONF_ACCOUNT_NAME]}",
            f"--container {location[CONF_CONTAINER_NAME]}",
        ]
        if client_id:
            lines.append(f"--app-id {client_id}")
        lines.append(f"--cert {certificate.public_base64}")
        return " \\\n  ".join(lines)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Credentials were rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how to replace rejected credentials."""
        return self._show_update_menu("reauth_confirm")

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change credentials (e.g. rotate a certificate)."""
        # Home Assistant offers Reconfigure on every entry, including the monitor.
        if self._get_reconfigure_entry().data.get(CONF_KIND) == KIND_MONITOR:
            return self.async_abort(reason="monitor_has_no_credentials")
        return self._show_update_menu("reconfigure")

    def _show_update_menu(self, step_id: str) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id=step_id,
            menu_options=["update_generate", "update_manual"],
            description_placeholders={"name": self._get_updated_entry().title},
        )

    def _get_updated_entry(self) -> ConfigEntry:
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return self._get_reauth_entry()

    async def async_step_update_generate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the credentials with a new certificate."""
        entry = self._get_updated_entry()
        certificate = await self._async_certificate()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_app_ids(user_input)
            if not errors:
                result, errors = await self._async_apply_credentials(
                    entry, {**user_input, CONF_CERTIFICATE: certificate.pem}
                )
                if result:
                    return result
        return self.async_show_form(
            step_id="update_generate",
            data_schema=vol.Schema(_app_schema(user_input or entry.data)),
            errors=errors,
            description_placeholders={
                "name": entry.title,
                "command": await self._async_setup_command(
                    entry.data, entry.data[CONF_CLIENT_ID]
                ),
            },
        )

    async def async_step_update_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the credentials with an existing certificate or secret."""
        entry = self._get_updated_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_credentials(user_input)
            if not errors:
                result, errors = await self._async_apply_credentials(entry, user_input)
                if result:
                    return result
        return self.async_show_form(
            step_id="update_manual",
            data_schema=vol.Schema(_credential_schema(user_input or entry.data)),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    async def _async_apply_credentials(
        self, entry: ConfigEntry, user_input: dict[str, Any]
    ) -> tuple[ConfigFlowResult | None, dict[str, str]]:
        """Test new credentials and save them if they work."""
        data = {
            key: value
            for key, value in entry.data.items()
            if key not in CREDENTIAL_KEYS
        }
        data.update(_normalise_credentials(user_input))
        if errors := await _async_validate_destination(self.hass, data):
            return None, errors
        return self.async_update_reload_and_abort(entry, data=data), {}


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

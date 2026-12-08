"""Create destination clients from config entry data."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from .api.base import BackupDestination
from .const import (
    CONF_ACCOUNT_NAME,
    CONF_CONTAINER_NAME,
    CONF_DESTINATION_TYPE,
    DEST_AZURE_BLOB,
)


async def async_create_destination(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> BackupDestination:
    """Build the destination client described by ``data``.

    Raises InvalidCertificateError for an unusable certificate.
    """
    dest_type = data[CONF_DESTINATION_TYPE]
    if dest_type == DEST_AZURE_BLOB:
        # Imported lazily: the Azure SDK is slow to import.
        from .api.blob import AzureBlobDestination  # noqa: PLC0415
        from .api.entra import build_credential  # noqa: PLC0415

        credential = await hass.async_add_executor_job(build_credential, data)
        return AzureBlobDestination(
            credential, data[CONF_ACCOUNT_NAME], data[CONF_CONTAINER_NAME]
        )
    raise ValueError(f"Unsupported destination type: {dest_type}")

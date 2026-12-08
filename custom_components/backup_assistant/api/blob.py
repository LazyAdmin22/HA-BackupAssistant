"""Azure Blob Storage destination using Entra ID (RBAC) authentication.

Required role: "Storage Blob Data Contributor", ideally scoped to the container.
Backup metadata is stored as blob metadata, matching core's azure_storage agent.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from azure.core.exceptions import (
    ClientAuthenticationError,
    HttpResponseError,
    ResourceNotFoundError,
    ServiceRequestError,
)
from azure.storage.blob.aio import ContainerClient
from homeassistant.components.backup import AgentBackup

from ..const import METADATA_VERSION, PROBE_NAME
from .base import (
    BackupDestination,
    BackupFileNotFoundError,
    DestinationAuthError,
    DestinationError,
    DestinationNotFoundError,
    DestinationPermissionError,
    OpenStream,
    ProgressCallback,
    backup_filename,
)
from .entra import EntraCredential


def account_url(account_name: str) -> str:
    """Return the blob endpoint for a storage account."""
    return f"https://{account_name}.blob.core.windows.net"


@asynccontextmanager
async def _map_errors() -> AsyncIterator[None]:
    """Translate Azure SDK exceptions into destination errors."""
    try:
        yield
    except ClientAuthenticationError as err:
        raise DestinationAuthError(str(err)) from err
    except ResourceNotFoundError as err:
        raise DestinationNotFoundError(str(err)) from err
    except HttpResponseError as err:
        if err.status_code == 403:
            raise DestinationPermissionError(str(err)) from err
        raise DestinationError(str(err)) from err
    except ServiceRequestError as err:
        raise DestinationError(str(err)) from err


class AzureBlobDestination(BackupDestination):
    """Backups stored as block blobs in a single container."""

    def __init__(
        self,
        credential: EntraCredential,
        account_name: str,
        container_name: str,
        client_factory: Callable[..., ContainerClient] = ContainerClient,
    ) -> None:
        """Initialise the destination."""
        self._credential = credential
        self._container = client_factory(
            account_url=account_url(account_name),
            container_name=container_name,
            credential=credential,
        )

    async def async_check_connection(self) -> None:
        """List at most one blob to prove auth and data-plane access."""
        async with _map_errors():
            async for _ in self._container.list_blobs(results_per_page=1):
                break

    async def async_validate(self) -> None:
        """Write, read back and delete a probe blob."""
        async with _map_errors():
            await self._container.upload_blob(PROBE_NAME, b"ok", overwrite=True)
            downloader = await self._container.download_blob(PROBE_NAME)
            if await downloader.readall() != b"ok":
                raise DestinationError("Probe blob content mismatch")
            await self._container.delete_blob(PROBE_NAME)

    async def _find_blob_name(self, backup_id: str) -> str:
        async with _map_errors():
            async for blob in self._container.list_blobs(include="metadata"):
                if (blob.metadata or {}).get("backup_id") == backup_id:
                    return blob.name
        raise BackupFileNotFoundError(backup_id)

    async def async_list_backups(self) -> list[AgentBackup]:
        """List backups from blob metadata."""
        backups: list[AgentBackup] = []
        async with _map_errors():
            async for blob in self._container.list_blobs(include="metadata"):
                metadata = blob.metadata or {}
                if (
                    metadata.get("metadata_version") != METADATA_VERSION
                    or "backup_metadata" not in metadata
                ):
                    continue
                backups.append(
                    AgentBackup.from_dict(json.loads(metadata["backup_metadata"]))
                )
        return backups

    async def async_upload_backup(
        self,
        *,
        open_stream: OpenStream,
        backup: AgentBackup,
        on_progress: ProgressCallback,
    ) -> None:
        """Stream the backup into a block blob."""

        async def _progress(current: int, _total: int | None) -> None:
            on_progress(current)

        metadata = {
            "metadata_version": METADATA_VERSION,
            "backup_id": backup.backup_id,
            "backup_metadata": json.dumps(backup.as_dict()),
        }
        async with _map_errors():
            await self._container.upload_blob(
                name=backup_filename(backup),
                data=await open_stream(),
                length=backup.size,
                metadata=metadata,
                overwrite=True,
                progress_hook=_progress,
            )

    async def async_download_backup(self, backup_id: str) -> AsyncIterator[bytes]:
        """Stream a backup archive."""
        name = await self._find_blob_name(backup_id)
        async with _map_errors():
            downloader = await self._container.download_blob(name)
        return _wrap_iterator(downloader.chunks())

    async def async_delete_backup(self, backup_id: str) -> None:
        """Delete a backup blob."""
        name = await self._find_blob_name(backup_id)
        async with _map_errors():
            await self._container.delete_blob(name)

    async def async_close(self) -> None:
        """Close SDK clients."""
        await self._container.close()
        await self._credential.close()


async def _wrap_iterator(
    iterator: AsyncIterator[bytes],
) -> AsyncIterator[bytes]:
    """Re-raise SDK errors that happen mid-download as destination errors."""
    async with _map_errors():
        async for chunk in iterator:
            yield chunk
